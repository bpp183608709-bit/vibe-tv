"""异步 Worker：认领 → 组装 Prompt → 调 DeepSeek → 三道校验 → 入库 / 重试 / 兜底。

队列就是 `generation_task` 表，没有第二个中间件：这台机器上没有 Redis，装一个只为放十几条任务
不值当。轮询 5 秒，单 Worker 串行（同时调 API 只会触发限流），认领靠一条带条件的 UPDATE。

任务成功的判据不是"生成了 5 道"，而是**"这个节点现在的可用题池够不够一次消除"**。两者在多数
情况下等价，但模型给 5 道易题时就不等价了——那时孩子点消除仍然凑不出 2 中 1 难，任务却显示 done。
所以每轮结束都重新数一遍池子，不够就带着新的缺口再要一轮。

失败路径只有一条：三次调用后仍不够 → `failed` + 兜底（该学生做过的预置题，仅本次会话可见）。
"""

from __future__ import annotations

import logging
import time
from datetime import datetime

from . import prompt_builder, store, trigger, validator
from .deepseek import ApiError, DeepSeekClient

log = logging.getLogger("generation.worker")

TYPE_MAP = {"选择题": "choice", "填空题": "fill", "判断题": "judge",
            "choice": "choice", "fill": "fill", "judge": "judge"}
DIFFICULTY_MAP = {"易": 1, "中": 2, "难": 3, 1: 1, 2: 2, 3: 3, "1": 1, "2": 2, "3": 3}


def _clip(text: str, limit: int) -> str:
    """摘要截断。题干的完整长度对"别撞车"没帮助，注入 150 字只会挤掉主因线。"""
    cleaned = " ".join(str(text or "").split())
    return cleaned if len(cleaned) <= limit else cleaned[:limit] + "…"


def _summary(row: dict, limit: int) -> dict:
    return {"stem": _clip(row.get("stem") or "", limit),
            "difficulty": row.get("difficulty"), "ability_tag": row.get("ability_tag")}


def _difficulty_fail_ratio(items: list[dict], rejected: list[dict]) -> float:
    """这一轮的题里，有多少比例是因为"难度标注与题干不符"被拒的。"""
    if not items:
        return 0.0
    fails = sum(1 for item in rejected if item.get("reason") == "difficulty_mismatch")
    return fails / len(items)


def _quota(gap: dict, need_total: int, batch_max: int, *, surplus: bool = False) -> tuple[int, int, int]:
    """按缺口要题。返回 (中, 难, 易) 三档各要几道。

    缺口是**按档**算的，不是按总数：池子里有 7 道但一道「难」都没有，总数早就超过 5，可它仍然
    不够——2026-11-26 演练里就撞上过这个：按总数算剩余量得 0，prompt 写成「生成 0 道题」，
    模型老老实实回了 {"questions": []}，三次重试全是空。
    """
    medium_gap = max(0, store.NEED_MEDIUM - int(gap["medium"]))
    hard_gap = max(0, store.NEED_HARD - int(gap["hard"]))
    # 5 个位置里，2 个必须是中档、1 个必须是难档，剩下 2 个易/中皆可。所以"易档缺口"是
    # 位置缺口减去中难两档的缺口，不是 need_total - gap.total（那样会把已补的中档重复算一遍）。
    slots_gap = max(0, need_total - int(gap["total"]))
    easy_gap = max(0, slots_gap - medium_gap - hard_gap)
    base = medium_gap + hard_gap + easy_gap
    if base == 0:
        return 0, 0, 0
    if not surplus:
        return medium_gap, hard_gap, easy_gap
    # 首次多要一倍作余量：校验会打回一部分（真调里约 1/5 坏在答案坐标系、LaTeX、两空题上）。
    # 余量 2:2:1 分给难/中/易——难档最难凑，中档单价低且是硬缺口，剩下的给易档。
    requested = min(batch_max, base * 2)
    extra = requested - base
    hard_extra = extra * 2 // 5
    medium_extra = extra * 2 // 5
    easy_extra = extra - hard_extra - medium_extra
    return medium_gap + medium_extra, hard_gap + hard_extra, easy_gap + easy_extra


class Worker:
    def __init__(self, db, config, *, client=None, clock=None, logger=None) -> None:
        self.db = db
        self.config = config
        self.client = client or DeepSeekClient(config)
        self.clock = clock or datetime.now
        self.log = logger or log
        self._stop = False

    # -- 生命周期 -----------------------------------------------------------

    def request_stop(self) -> None:
        """Q1：置位即可，当前任务会跑完；不打断在途的 API 调用。"""
        self._stop = True

    def run_forever(self) -> None:
        interval = float(self.config.get("queue.poll_seconds"))
        while not self._stop:
            did_work = self.run_once()
            if did_work:
                continue
            # 用可中断的短睡，避免停止信号等满一个轮询周期。
            slept = 0.0
            while slept < interval and not self._stop:
                time.sleep(min(0.2, interval - slept))
                slept += 0.2

    def run_once(self) -> bool:
        """跑一轮。返回是否处理了任务（测试与主循环都靠它判断要不要继续）。"""
        now = self.now_iso()
        reclaimed = store.mark_running_stale(
            self.db, now_iso=now,
            stale_seconds=int(self.config.get("queue.running_stale_seconds")),
            max_reclaim=int(self.config.get("queue.max_reclaim")),
        )
        for task_id in reclaimed:
            self.log.warning("task_reclaimed task=%s at=%s", task_id, now)

        task = store.next_pending(self.db)
        if task is None:
            return False
        if not store.claim_task(self.db, task["task_id"], now):
            return False
        task = self.db.query_one("SELECT * FROM generation_task WHERE task_id = ?",
                                 (task["task_id"],))
        self._transition(task["task_id"], store.STATUS_RUNNING, started=now)
        self.process(task)
        return True

    # -- 主流程 -------------------------------------------------------------

    def process(self, task: dict) -> str:
        task_id = task["task_id"]
        started = self.clock()
        topic = store.topic_by_code(self.db, task["diagnostic_node_id"])
        if topic is None:
            self._fail(task, ["unknown_node"], started, fallback=None)
            return store.STATUS_FAILED

        causes = [str(item) for item in store.loads(task["primary_causes"], [])]
        need_total = int(task["need_count"])
        max_attempts = int(self.config.get("queue.max_attempts"))
        task_timeout = float(self.config.get("queue.task_timeout_seconds"))
        errors: list[str] = []
        attempt = 0
        anchor_fix = False

        while attempt < max_attempts:
            if (self.clock() - started).total_seconds() > task_timeout:
                errors.append("timeout")
                break
            gap = trigger.gap_of(trigger.available_questions(
                self.db, topic=topic, device_id=task["student_id"], causes=causes))
            if gap["enough"]:
                break

            try:
                prompt = self._prompt(task, topic, causes, gap, need_total,
                                      anchor_fix=anchor_fix, surplus=attempt == 0)
            except prompt_builder.PromptTooLong as exc:
                # 再要一轮也是同一个 prompt，重试没有意义：直接记原因并降级。
                errors.append("prompt_too_long")
                self.log.warning("prompt_too_long task=%s detail=%s", task_id, exc)
                break
            try:
                raw = self.client.complete(prompt)
            except ApiError as exc:
                errors.append(exc.code)
                self.log.warning("api_error task=%s code=%s retryable=%s", task_id, exc.code,
                                 exc.retryable)
                attempt += 1
                if not exc.retryable:
                    break
                continue
            except Exception as exc:  # noqa: BLE001 - 未知异常按可重试处理，仍受 3 次上限约束
                errors.append(f"api_error:{type(exc).__name__}")
                attempt += 1
                continue

            store.set_status(self.db, task_id, store.STATUS_VALIDATING, self.now_iso())
            self._transition(task_id, store.STATUS_VALIDATING)
            items, problems = validator.parse_items(raw)
            errors.extend(problems)
            accepted, rejected = self._validate_and_store(task, topic, causes, items)
            for item in rejected:
                errors.append(item["reason"])
            self.log.info("attempt_done task=%s attempt=%s accepted=%s rejected=%s",
                          task_id, attempt + 1, len(accepted), len(rejected))
            anchor_fix = _difficulty_fail_ratio(items, rejected) > float(
                self.config.get("validation.difficulty_fail_retry_ratio"))
            attempt += 1

        gap = trigger.gap_of(trigger.available_questions(
            self.db, topic=topic, device_id=task["student_id"], causes=causes))
        if gap["enough"]:
            store.finish_task(self.db, task_id=task_id, status=store.STATUS_DONE,
                              now_iso=self.now_iso(),
                              error=";".join(errors) if errors else None)
            self._transition(task_id, store.STATUS_DONE, elapsed=(self.clock() - started).total_seconds())
            return store.STATUS_DONE

        fallback = self._fallback(task, topic, causes, gap)
        self._fail(task, errors or ["insufficient_questions"], started, fallback=fallback)
        return store.STATUS_FAILED

    # -- 组装 ---------------------------------------------------------------

    def _prompt(self, task: dict, topic: dict, causes: list[str], gap: dict,
                need_total: int, *, anchor_fix: bool = False, surplus: bool = True) -> str:
        """重试时按"当前还缺什么"重新要，而不是把同一份 prompt 再发一遍。"""
        need_medium, need_hard, need_easy = _quota(
            gap, need_total, int(self.config.get("queue.batch_max_questions")), surplus=surplus)
        chars = int(self.config.get("prompt.stem_summary_chars"))
        exclude_limit = int(self.config.get("prompt.max_exclude_summaries"))
        existing_limit = int(self.config.get("prompt.max_existing_summaries"))
        exclude = [_summary(row, chars) for row in store.exclude_summaries(
            self.db, task["student_id"],
            [str(key) for key in store.loads(task["exclude_question_ids"], [])], exclude_limit)]
        existing: list[dict] = []
        for cause in causes:
            for difficulty in (2, 3, 1):
                for stem in store.recent_generated_summaries(
                        self.db, task["diagnostic_node_id"], cause, difficulty,
                        existing_limit, now_iso=self.now_iso()):
                    existing.append({"stem": _clip(stem, chars), "difficulty": difficulty,
                                     "ability_tag": cause})
                    if len(existing) >= existing_limit:
                        break
                if len(existing) >= existing_limit:
                    break
            if len(existing) >= existing_limit:
                break
        return prompt_builder.build(
            node_name=str(topic["name_zh"]),
            subject_name=str(topic["subject_name"]),
            description=str(topic.get("summary_zh") or topic["name_zh"]),
            causes=causes,
            need_medium=need_medium, need_hard=need_hard, need_easy=need_easy,
            exclude=exclude, existing=existing,
            token_limit=int(self.config.get("api.prompt_token_limit")),
            anchor_fix=anchor_fix,
            stem_suggest_chars=int(self.config.get("prompt.stem_suggest_chars")),
            stem_max_chars=int(self.config.get("prompt.stem_max_chars")),
            limits={
                "easy_max": int(self.config.get("validation.difficulty.easy_max_stem")),
                "medium_min": int(self.config.get("validation.difficulty.medium_min_stem")),
                "medium_max": int(self.config.get("validation.difficulty.medium_max_stem")),
                "hard_min": int(self.config.get("validation.difficulty.hard_min_stem")),
            },
        )

    # -- 校验与入库 ---------------------------------------------------------

    def _validate_and_store(self, task: dict, topic: dict, causes: list[str],
                            items: list[dict]) -> tuple[list[dict], list[dict]]:
        threshold = float(self.config.get("validation.similarity_threshold"))
        n = int(self.config.get("validation.ngram"))
        node_code = str(topic["code"])
        corpus = store.node_corpus(self.db, node_code)
        accepted: list[dict] = []
        rejected: list[dict] = []
        now = self.now_iso()

        for item in items:
            cleaned, reason = self._clean(item, causes)
            if reason:
                rejected.append({"reason": reason, "stem": str(item.get("stem") or "")[:40]})
                continue
            answer = validator.check_answer(
                cleaned, subject_name=str(topic["subject_name"]),
                llm_solve=lambda payload: self.client.solve(
                    payload, subject_name=str(topic["subject_name"])),
            )
            if not answer["passed"]:
                rejected.append({"reason": answer["reason"] or "answer_conflict",
                                 "stem": cleaned["stem"][:40]})
                continue
            difficulty = validator.difficulty_verdict(cleaned, self.config)
            if not difficulty["passed"]:
                rejected.append({"reason": difficulty["reason"], "stem": cleaned["stem"][:40]})
                continue
            duplicate = validator.find_duplicate(cleaned["stem"], corpus, threshold=threshold, n=n)
            if duplicate is not None:
                rejected.append({"reason": "duplicate", "stem": cleaned["stem"][:40]})
                continue

            question_id = "gen-" + store.new_id()
            store.insert_generated(
                self.db, question_id=question_id, task_id=task["task_id"], node_code=node_code,
                ability_tag=cleaned["ability_tag"], difficulty=cleaned["difficulty"],
                question_type=cleaned["question_type"], stem=cleaned["stem"],
                options=cleaned["options"], correct_answer=cleaned["correct_answer"],
                explanation=cleaned.get("explanation"), now_iso=now,
                verify_flags={"method": answer["method"], "llm_only": answer["llm_only"],
                              "difficulty_hits": difficulty["hits"]},
            )
            corpus.append((question_id, cleaned["stem"]))
            accepted.append({"question_id": question_id, **cleaned, "verify": answer})
        return accepted, rejected

    def _clean(self, item: dict, causes: list[str]) -> tuple[dict, str | None]:
        """把模型输出规整成入库形状；规整不了就给出拒绝理由。"""
        stem = validator.plain_math(str(item.get("stem") or "").strip())
        if not stem:
            return {}, "empty_stem"
        if validator.has_latex(stem):
            return {}, "latex_residue"
        # 电视端 15.5px 字号、960×540dp：超过上限就要挤占选项区。提示词管不住这个（模型会为了
        # 凑"难"而堆情境），所以在入库前按配置硬拦。
        if len(stem) > int(self.config.get("prompt.stem_max_chars")):
            return {}, "stem_too_long"
        ability = str(item.get("ability_tag") or "").strip()
        if ability not in causes:
            return {}, "ability_mismatch"
        difficulty = DIFFICULTY_MAP.get(item.get("difficulty"))
        if difficulty is None:
            return {}, "difficulty_invalid"
        question_type = TYPE_MAP.get(str(item.get("question_type") or "").strip())
        if question_type is None:
            return {}, "unsupported_type"
        answer = validator.plain_math(str(item.get("correct_answer") or "").strip())
        if not answer:
            return {}, "empty_answer"
        if validator.has_latex(answer):
            return {}, "latex_residue"
        # 一次只留一个作答位置：两空三问的题，答案是一串分号分隔的片段，孩子端只有一个输入框，
        # 二次求解也会把"正确吗"和"计算"答在一起（真调里就是 `正确；20/7；大` vs `20/7；大`）。
        if "；" in answer or ";" in answer or len(validator.BLANK.findall(stem)) > 1:
            return {}, "multi_blank_answer"
        options = item.get("options")
        if question_type == "judge":
            # 判断题存 `正确/错误` 两个词，不存 `√/×`：电视端点的是"正确"，别的写法一律判错。
            answer = validator.canonical_answer(answer)
            if answer not in ("正确", "错误"):
                return {}, "bad_judge_answer"
        if question_type == "choice":
            if not isinstance(options, list) or not 2 <= len(options) <= 6:
                return {}, "bad_options"
            options = [validator.plain_math(str(option)) for option in options]
            if any(validator.has_latex(option) for option in options):
                return {}, "latex_residue"
        else:
            options = None
        return {
            "ability_tag": ability,
            "difficulty": difficulty,
            "question_type": question_type,
            "stem": stem,
            "options": options,
            "correct_answer": answer,
            "explanation": validator.plain_math(str(item.get("explanation") or ""))[:120] or None,
        }, None

    # -- 兜底 ---------------------------------------------------------------

    def _fallback(self, task: dict, topic: dict, causes: list[str], gap: dict) -> list[dict]:
        """降级：这个学生做过的预置题，主因线优先、中难优先。只进本次会话，不进全局题库。"""
        remaining = max(0, store.NEED_TOTAL - gap["total"])
        rows = store.fallback_pool(self.db, task["student_id"], int(topic["id"]), causes,
                                   limit=max(remaining, 2))
        return [{"key": row["key"], "ability_tag": row["ability_tag"],
                 "difficulty": row["difficulty"], "stem": row["stem"], "source": "review"}
                for row in rows]

    def _fail(self, task: dict, errors: list[str], started: datetime,
              fallback: list[dict] | None) -> None:
        store.finish_task(self.db, task_id=task["task_id"], status=store.STATUS_FAILED,
                          now_iso=self.now_iso(), error=";".join(dict.fromkeys(errors)),
                          fallback=fallback)
        self._transition(task["task_id"], store.STATUS_FAILED,
                         elapsed=(self.clock() - started).total_seconds(),
                         error=";".join(dict.fromkeys(errors)))

    # -- 日志 ---------------------------------------------------------------

    def _transition(self, task_id: str, status: str, *, started: str | None = None,
                    elapsed: float | None = None, error: str | None = None) -> None:
        """Q2：每次状态变更一行，字段固定，方便 grep 和事后对时间线。"""
        self.log.info("task_state task=%s status=%s at=%s elapsed=%.1f error=%s",
                      task_id, status, self.now_iso(), elapsed or 0.0, error or "-")

    def now_iso(self) -> str:
        return self.clock().strftime("%Y-%m-%d %H:%M:%S")


def main(argv: list[str] | None = None) -> int:
    import argparse
    import signal

    parser = argparse.ArgumentParser(description="消除阶段生成 Worker")
    parser.add_argument("--once", action="store_true", help="只跑一轮，便于调试")
    parser.add_argument("--dsn", default=None)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")

    # 启动即校验：密钥缺失 -> exit(78)。放在 argparse 之后，`--help` 不该要求密钥。
    from .config import ConfigError, load
    from .credentials import load_api_key

    load_api_key()
    try:
        cfg = load()
    except ConfigError as exc:
        log.error("FATAL: 生成配置无效：%s", exc)
        return 78

    from server.app.db import default_db

    try:
        db = default_db(dsn=args.dsn) if args.dsn else default_db()
        db.connect()
    except Exception as exc:  # noqa: BLE001 - 连接失败要一句话，不要栈
        log.error("FATAL: 数据库连接失败（%s），检查 QUIZ_DSN", type(exc).__name__)
        return 75

    worker = Worker(db, cfg)

    if args.once:
        worker.run_once()
        return 0

    def _stop(signum, frame):  # noqa: ARG001
        log.info("stop_signal signum=%s finishing_current_task", signum)
        worker.request_stop()

    for name in ("SIGTERM", "SIGINT"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), _stop)
    try:
        worker.run_forever()
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
