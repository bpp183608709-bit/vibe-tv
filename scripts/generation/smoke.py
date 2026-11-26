"""真人看一眼模型产出。上线前唯一不能靠 mock 的一步。

它只做四件事，不写库、不建任务、不碰生产：

1. 用 `prompt_builder` 组装一份真实长度的 prompt（样例节点：分数乘整数，主因线两条）；
2. 真调一次 API，打印耗时、`usage`、`finish_reason`；
3. 按 `validator.parse_items` 解析，打印难度分布与逐题答案；
4. 把同一批题两两比一遍 3-gram 相似度（第三关在同一批内部应有的效果）。

用法：

    export DEEPSEEK_API_KEY=sk-...
    python -m scripts.generation.smoke              # 默认 5 道
    python -m scripts.generation.smoke --count 2 --show

没有密钥时以退出码 2 结束并说明原因，不抛栈——运维一眼能看出是"没配 key"而不是程序坏了。
"""

from __future__ import annotations

import argparse
import sys
import time

from scripts.generation import config as config_mod
from scripts.generation import deepseek, prompt_builder, validator
from scripts.generation.credentials import load_api_key

#: 样例节点取自 `math-6up-d01`（分数乘整数）。刻意不用库：冒烟脚本要在任何机器上都能跑。
SAMPLE = {
    "node_name": "分数乘整数",
    "subject_name": "数学",
    "description": "理解分数乘整数的意义，会计算分数乘整数，能解决简单的实际问题",
    "causes": ["理解意义", "执行计算"],
    "need_medium": 2,
    "need_hard": 1,
    "need_easy": 2,
}


def _say(text: str = "") -> None:
    print(text, flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成管道冒烟：真调一次 DeepSeek，只看不写")
    parser.add_argument("--count", type=int, default=0, help="题目总数，默认按样例配比（5）")
    parser.add_argument("--show", action="store_true", help="打印模型原始输出")
    parser.add_argument("--verify", action="store_true",
                        help="逐题跑第一关（答案自校验，会再花 5 次短请求）")
    parser.add_argument("--config", default="", help="配置文件路径，默认 config/generation.yaml")
    args = parser.parse_args(argv)

    cfg = config_mod.load(args.config or None)
    # 与 Worker 同一条路径：没有密钥就以 78 退出，而不是跑到一半才报错。
    load_api_key(str(cfg.get("api.api_key_env")))
    client = deepseek.DeepSeekClient(cfg)

    total = args.count or (SAMPLE["need_medium"] + SAMPLE["need_hard"] + SAMPLE["need_easy"])
    medium = SAMPLE["need_medium"] if not args.count else max(1, total * 2 // 5)
    hard = SAMPLE["need_hard"] if not args.count else max(1, total // 5)
    easy = max(0, total - medium - hard)

    prompt = prompt_builder.build(
        node_name=SAMPLE["node_name"],
        subject_name=SAMPLE["subject_name"],
        description=SAMPLE["description"],
        causes=list(SAMPLE["causes"]),
        need_medium=medium, need_hard=hard, need_easy=easy,
        exclude=[],
        existing=[],
        token_limit=int(cfg.get("api.prompt_token_limit")),
    )

    _say(f"model      : {client.model}")
    _say(f"超时       : {client.timeout:.0f}s / thinking off / 重试由 llm.client 控制")
    _say(f"prompt     : {len(prompt)} 字符 / 约 {prompt_builder.estimate_tokens(prompt)} token")
    _say(f"要题       : 中 {medium} / 难 {hard} / 易 {easy}")
    _say("")

    started = time.monotonic()
    try:
        raw, data = client.complete(prompt, with_meta=True)
    except deepseek.ApiError as exc:
        _say(f"调用失败：{exc.code} {exc.detail}")
        return 1
    elapsed = time.monotonic() - started

    usage = data.get("usage") or {}
    choice = (data.get("choices") or [{}])[0]
    _say(f"耗时       : {elapsed:.1f}s")
    _say(f"finish     : {choice.get('finish_reason')}")
    _say(f"usage      : prompt={usage.get('prompt_tokens')} "
         f"completion={usage.get('completion_tokens')} total={usage.get('total_tokens')}")
    reasoning = (choice.get("message") or {}).get("reasoning_content")
    if reasoning:
        _say(f"注意       : 返回里带 reasoning_content（{len(reasoning)} 字符），思考模式吃着输出预算")
    _say("")

    if args.show:
        _say("----- 原始输出 -----")
        _say(raw)
        _say("----- 结束 -----")
        _say("")

    items, problems = validator.parse_items(raw)
    _say(f"解析       : {len(items)} 道" + (f"，问题 {problems}" if problems else ""))
    if not items:
        _say("一道都没解出来 —— 先修 prompt 或模型名，别的都别做。")
        return 1

    counts: dict[str, int] = {}
    for item in items:
        label = str(item.get("difficulty"))
        counts[label] = counts.get(label, 0) + 1
    _say(f"难度分布   : {counts}（要的是 中{medium} 难{hard} 易{easy}）")
    if len(items) != total:
        _say(f"数量不对   : 要 {total} 道，给 {len(items)} 道")
    _say("")

    conflicts = 0
    for index, item in enumerate(items, start=1):
        options = item.get("options") or []
        _say(f"[{index}] {item.get('difficulty')} / {item.get('ability_tag')} / {item.get('question_type')}")
        _say(f"    题干：{item.get('stem')}")
        if options:
            _say(f"    选项：{' | '.join(str(option) for option in options)}")
        _say(f"    答案：{item.get('correct_answer')}")
        if item.get("explanation"):
            _say(f"    解析：{item.get('explanation')}")
        if args.verify:
            verdict = validator.check_answer(
                item, subject_name=SAMPLE["subject_name"],
                llm_solve=lambda it: client.solve(it, subject_name=SAMPLE["subject_name"]))
            if verdict["passed"]:
                _say(f"    自校验：通过（{verdict['method']}"
                     f"{'，仅靠二次求解' if verdict['llm_only'] else ''}）")
            else:
                conflicts += 1
                expected = verdict.get("expected")
                _say(f"    自校验：**不通过**（{verdict['method']} / {verdict['reason']}）"
                     + (f"，模型算出 {expected}" if expected else ""))
    _say("")

    stems = [str(item.get("stem") or "") for item in items]
    worst = 0.0
    worst_pair = ("", "")
    for i in range(len(stems)):
        for j in range(i + 1, len(stems)):
            score = validator.similarity(stems[i], stems[j])
            if score > worst:
                worst, worst_pair = score, (stems[i][:30], stems[j][:30])
    threshold = float(cfg.get("validation.similarity_threshold"))
    _say(f"批内最高相似度: {worst:.2f}（阈值 {threshold:.2f}，仅作观察，入库时会逐题拦）")
    if worst >= threshold:
        _say(f"  撞车：{worst_pair[0]} … / {worst_pair[1]} …")

    _say("")
    if args.verify:
        _say(f"自校验结论：{len(items) - conflicts}/{len(items)} 道通过"
              + ("，其余会被第一关拦下并重试" if conflicts else ""))
    _say("下一步：把上面 5 道的答案自己算一遍。答案错一道，这条管道就不该上线。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
