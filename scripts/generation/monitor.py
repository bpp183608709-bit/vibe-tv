"""事后质量监控：决策 C 的唯一质量闸门。

决策 C 是"校验通过即入正式题库、全局可用、不设人工抽检前置"。代价是错的题也会先被孩子做到，
补偿手段只有这一条：等它被用够了，再从数据里把异常的挑出来。

所以这里的顺序是刻意反过来的——
  * 不阻塞：扫描只改 `status`，不参与作答链路；
  * 只认使用量：`usage_count < 10` 的题，正确率再怪也不动（一道题被两个人做对不能说明什么）；
  * 幂等：第二次扫到同一道异常题，什么都不做，复核队列里不会出现两条；
  * 不可逆：判 rejected 之后不再恢复，防止"复核—恢复—再异常"的循环。

正确率不是实时累加的：`refresh_counters` 在每次扫描前从 `generation_attempt` 重算一遍（R4 的
"异步、不阻塞作答"），作答请求只写一行 attempt，不碰这两列。
"""

from __future__ import annotations

import logging

log = logging.getLogger("generation.monitor")

SUSPENDED = "suspended"
ACTIVE = "active"
REJECTED = "rejected"


def refresh_counters(db) -> int:
    """从作答账本重算 usage_count / correct_count / correct_rate。返回受影响行数。

    `reviewed_at` 之后才计数：人工判过 passed 的题，统计时钟从那一刻重新开始。否则会出现
    "复核通过 → 下一次 6 小时扫描又因为它还是 0% 正确率而挂起" 的死循环——2026-11-26 的
    MySQL 演练里就撞上过：刚放行的题立刻又回到复核队列。旧证据留在 `generation_attempt`
    账本里，不会丢；只是不再参与"是否异常"的判断。
    """
    cutoff = (" AND (generated_question.reviewed_at IS NULL"
              " OR a.answered_at > generated_question.reviewed_at)")
    changed = db.execute(
        "UPDATE generated_question SET usage_count = ("
        "  SELECT COUNT(*) FROM generation_attempt a"
        "  WHERE a.question_id = generated_question.question_id" + cutoff + ")"
    )
    db.execute(
        "UPDATE generated_question SET correct_count = ("
        "  SELECT COUNT(*) FROM generation_attempt a"
        "  WHERE a.question_id = generated_question.question_id AND a.is_correct = 1" + cutoff + ")"
    )
    db.execute(
        "UPDATE generated_question SET correct_rate = CASE"
        "  WHEN usage_count > 0 THEN ROUND(correct_count * 1.0 / usage_count, 4)"
        "  ELSE NULL END"
    )
    return int(changed)


def anomalous(row: dict, config) -> bool:
    """达到使用量门槛且正确率跑出区间。区间两端都是异常：太难与太易同样说明题有问题。"""
    usage = int(row.get("usage_count") or 0)
    if usage < int(config.get("monitor.min_usage")):
        return False
    rate = row.get("correct_rate")
    if rate is None:
        return False
    rate = float(rate)
    return rate < float(config.get("monitor.low_correct_rate")) or \
        rate > float(config.get("monitor.high_correct_rate"))


def scan(db, config, now_iso: str) -> list[dict]:
    """每 6 小时一次。返回本次新挂起的题；重复扫描同一道题返回空。"""
    refresh_counters(db)
    rows = db.query(
        "SELECT question_id, diagnostic_node_id, usage_count, correct_count, correct_rate"
        " FROM generated_question WHERE status = ? AND usage_count >= ?"
        " AND suspended_at IS NULL",
        (ACTIVE, int(config.get("monitor.min_usage"))),
    )
    suspended = []
    for row in rows:
        if not anomalous(row, config):
            continue
        # 条件里带 status='active' 是幂等的关键：并发的两次扫描只有一次能改到。
        changed = db.execute(
            "UPDATE generated_question SET status = ?, suspended_at = ?"
            " WHERE question_id = ? AND status = ? AND suspended_at IS NULL",
            (SUSPENDED, now_iso, row["question_id"], ACTIVE),
        )
        if int(changed) == 1:
            suspended.append({"question_id": row["question_id"],
                              "diagnostic_node_id": row["diagnostic_node_id"],
                              "usage_count": int(row["usage_count"]),
                              "correct_rate": float(row["correct_rate"])})
            log.warning("question_suspended id=%s node=%s usage=%s rate=%s",
                        row["question_id"], row["diagnostic_node_id"],
                        row["usage_count"], row["correct_rate"])
    return suspended


def pending_review(db, *, limit: int = 50) -> list[dict]:
    return [
        dict(row) for row in db.query(
            "SELECT question_id, diagnostic_node_id, ability_tag, difficulty, stem,"
            " correct_answer, usage_count, correct_count, correct_rate, suspended_at"
            " FROM generated_question WHERE status = ? AND suspended_at IS NOT NULL"
            " ORDER BY suspended_at, question_id LIMIT ?",
            (SUSPENDED, limit),
        )
    ]


def recent_attempts(db, question_id: str, *, limit: int = 10) -> list[dict]:
    return [
        dict(row) for row in db.query(
            "SELECT device_id, chosen, is_correct, answered_at FROM generation_attempt"
            " WHERE question_id = ? ORDER BY answered_at DESC LIMIT ?",
            (question_id, limit),
        )
    ]


def review(db, question_id: str, result: str, now_iso: str) -> dict:
    """人工复核：passed → 恢复 active；rejected → 永久下架。

    R2：rejected 不可逆。直接在这里拒绝，而不是靠调用方自觉——CLI 和将来的后台都会走这里。
    """
    if result not in ("passed", "rejected"):
        raise ValueError(f"unknown review result: {result}")
    row = db.query_one("SELECT status, review_result FROM generated_question WHERE question_id = ?",
                       (question_id,))
    if row is None:
        raise KeyError(question_id)
    if row["status"] == REJECTED:
        raise ValueError("rejected questions are permanent and cannot be restored")
    if row["status"] != SUSPENDED:
        raise ValueError(f"only suspended questions can be reviewed, got {row['status']}")

    status = ACTIVE if result == "passed" else REJECTED
    db.execute(
        "UPDATE generated_question SET status = ?, reviewed_at = ?, review_result = ?,"
        " suspended_at = CASE WHEN ? = ? THEN NULL ELSE suspended_at END"
        " WHERE question_id = ?",
        (status, now_iso, result, status, ACTIVE, question_id),
    )
    log.info("question_reviewed id=%s result=%s status=%s", question_id, result, status)
    return {"question_id": question_id, "status": status, "review_result": result}


def main(argv: list[str] | None = None) -> int:
    import argparse
    import time

    from server.app.db import default_db

    from .config import load

    parser = argparse.ArgumentParser(description="生成题事后质量监控")
    parser.add_argument("--once", action="store_true", help="扫描一次后退出（默认）")
    parser.add_argument("--loop", action="store_true", help="常驻，按 interval_hours 循环")
    parser.add_argument("--dsn", default=None)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    config = load()
    db = default_db(dsn=args.dsn) if args.dsn else default_db()
    db.connect()
    interval = float(config.get("monitor.interval_hours")) * 3600
    try:
        while True:
            now_iso = time.strftime("%Y-%m-%d %H:%M:%S")
            suspended = scan(db, config, now_iso)
            print(f"scanned at {now_iso}: {len(suspended)} newly suspended"
                  f" -> {[item['question_id'] for item in suspended]}")
            if not args.loop:
                return 0
            time.sleep(interval)
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
