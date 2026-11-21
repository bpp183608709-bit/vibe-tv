"""人工复核 CLI：看被挂起的生成题，判"题目有误"还是"学生群体特殊"。

只做两件事——列出来、改状态。判定理由不写库（`review_result` 只有 passed / rejected 两值），
因为复核是低频人工操作，写一段自由文本的收益抵不过一个没人读的字段。

    python -m scripts.generation.review_cli --list
    python -m scripts.generation.review_cli --show gen-01J...
    python -m scripts.generation.review_cli --pass gen-01J...
    python -m scripts.generation.review_cli --reject gen-01J...

`--pass` / `--reject` 都是幂等的：已经恢复或已下架的题再执行会报错而不是静默成功。
"""

from __future__ import annotations

import argparse
import sys


def _line(char: str = "-", width: int = 72) -> str:
    return char * width


def render_list(rows: list[dict]) -> str:
    if not rows:
        return "复核队列为空。"
    out = [_line("="), f"待复核 {len(rows)} 道", _line("=")]
    for row in rows:
        rate = row.get("correct_rate")
        rate_text = f"{float(rate) * 100:.1f}%" if rate is not None else "—"
        out.append(
            f"{row['question_id']}  [{row['diagnostic_node_id']} / {row['ability_tag']}"
            f" / 难度{row['difficulty']}]  用了 {row['usage_count']} 次，正确率 {rate_text}"
        )
    return "\n".join(out)


def render_detail(row: dict, attempts: list[dict]) -> str:
    out = [
        _line("="),
        f"题目 {row['question_id']}",
        f"节点 {row['diagnostic_node_id']}　能力线 {row['ability_tag']}　难度 {row['difficulty']}",
        f"使用 {row['usage_count']} 次，答对 {row['correct_count']} 次，"
        f"正确率 {row['correct_rate']}",
        f"挂起时间 {row['suspended_at']}",
        _line("-"),
        str(row["stem"]),
        _line("-"),
        f"正确答案：{row['correct_answer']}",
    ]
    options = row.get("options")
    if options:
        import json

        try:
            parsed = json.loads(options) if isinstance(options, str) else options
            labels = "ABCDEFGH"
            for index, text in enumerate(parsed):
                out.append(f"  {labels[index]}. {text}")
        except (TypeError, ValueError):
            out.append(f"  选项：{options}")
    out.append(_line("-"))
    out.append("最近作答：")
    if not attempts:
        out.append("  （还没有作答记录）")
    for attempt in attempts:
        mark = "√" if int(attempt["is_correct"]) else "×"
        out.append(f"  {attempt['answered_at']}  {attempt['device_id'][:8]}  "
                   f"{mark} {attempt['chosen']}")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    import time

    from server.app.db import default_db

    from . import monitor

    parser = argparse.ArgumentParser(description="生成题人工复核")
    parser.add_argument("--list", action="store_true", help="列出待复核题")
    parser.add_argument("--show", metavar="QUESTION_ID", help="看一道题的全文与最近作答")
    parser.add_argument("--pass", dest="passed", metavar="QUESTION_ID", help="确认无误，恢复可用")
    parser.add_argument("--reject", metavar="QUESTION_ID", help="确认有误，永久下架")
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--dsn", default=None)
    args = parser.parse_args(argv)

    db = default_db(dsn=args.dsn) if args.dsn else default_db()
    db.connect()
    try:
        if args.list:
            print(render_list(monitor.pending_review(db, limit=args.limit)))
            return 0
        if args.show:
            row = db.query_one("SELECT * FROM generated_question WHERE question_id = ?",
                               (args.show,))
            if row is None:
                print(f"没有这道题：{args.show}", file=sys.stderr)
                return 2
            print(render_detail(row, monitor.recent_attempts(db, args.show)))
            return 0
        if args.passed or args.reject:
            question_id = args.passed or args.reject
            result = "passed" if args.passed else "rejected"
            try:
                outcome = monitor.review(db, question_id, result,
                                         time.strftime("%Y-%m-%d %H:%M:%S"))
            except (KeyError, ValueError) as exc:
                print(f"复核失败：{exc}", file=sys.stderr)
                return 2
            print(f"{outcome['question_id']} -> {outcome['status']}")
            return 0
        parser.print_help()
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
