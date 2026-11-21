"""生成触发器：立案之后判断"第一次消除够不够"，不够就落一条任务。

触发点在**事务提交之后**（grade.py / h5.py 各一处），不在事务里：生成任务是异步的，落库失败
不该把孩子的这次判分一起回滚。判断本身只读三条索引（预置题、生成题、本周用量），毫秒级，
所以没有再套一层队列——真正贵的那一步（调 API）已经在队列表里了。

两条硬约束落在这里：
  * G0：可用题 = 预置题 ∪ `generated_question.status='active'`，生成一次全局复用；
  * G2：本周已达上限 → 不建任务，记 `cost_limit_exceeded`，返回降级。
"""

from __future__ import annotations

import logging

from . import store

log = logging.getLogger("generation.trigger")


def _cfg(config):
    if config is not None:
        return config
    from .config import load

    return load()


def primary_causes(weakness_row: dict, topic: dict) -> list[str]:
    """立案时冻结的主因线（≤2 条）。

    如果立案时样本不足以点名主因线（`cause_status = insufficient_sample`），退回该节点声明的
    能力线：宁可多覆盖一条线，也不要因为"没点名"而根本不生成——那会让最薄弱的节点永远补不上题。
    """
    raw = store.loads(weakness_row.get("cause_tags"), [])
    tags: list[str] = []
    for item in raw:
        tag = item.get("tag") if isinstance(item, dict) else item
        if tag and str(tag) not in tags:
            tags.append(str(tag))
    if not tags:
        tags = list(topic.get("ability_lines") or [])
    return tags[:2]


def available_questions(runner, *, topic: dict, device_id: str, causes: list[str]) -> list[dict]:
    """G0 的唯一实现。预置题与生成题在这里合并，并扣掉这个学生已经做过的。"""
    done = store.done_keys(runner, device_id, int(topic["id"]), str(topic["code"]))
    pool = store.preset_pool(runner, int(topic["id"]), causes)
    pool += store.generated_pool(runner, str(topic["code"]), causes)
    return [row for row in pool if row["key"] not in done]


def gap_of(available: list[dict]) -> dict:
    """按难度数一遍，判断够不够 2 中 + 1 难 + 2 易/中。"""
    medium = sum(1 for row in available if int(row["difficulty"]) == 2)
    hard = sum(1 for row in available if int(row["difficulty"]) == 3)
    easy = sum(1 for row in available if int(row["difficulty"]) == 1)
    enough = (medium >= store.NEED_MEDIUM and hard >= store.NEED_HARD
              and len(available) >= store.NEED_TOTAL)
    return {"total": len(available), "medium": medium, "hard": hard, "easy": easy,
            "enough": enough}


def check(db, *, device_id: str, topic_id: int, now_iso: str, config=None) -> dict:
    """一个 (学生, 节点) 的一次触发检查。返回值只用于日志与测试，学生端看不到。"""
    config = _cfg(config)
    topic = store.topic_context(db, int(topic_id))
    if topic is None:
        return {"action": "unknown_topic"}
    weakness = store.weakness_for(db, device_id, int(topic_id))
    if weakness is None or int(weakness["resolved"]) != 0:
        return {"action": "no_active_weakness"}

    causes = primary_causes(weakness, topic)
    available = available_questions(db, topic=topic, device_id=device_id, causes=causes)
    gap = gap_of(available)
    if gap["enough"]:
        return {"action": "sufficient", "gap": gap}

    # G1：已有在飞任务就复用，不新建。
    existing = store.active_task(db, device_id, str(weakness["weakness_id"]))
    if existing is not None:
        return {"action": "reuse_task", "task_id": existing["task_id"], "gap": gap}

    # G2：成本上限。到了就降级，不自动放宽。
    generated_this_week = store.weekly_generated(db, device_id, now_iso)
    limit = int(config.get("budget.weekly_question_limit"))
    if generated_this_week >= limit:
        log.warning("cost_limit_exceeded student=%s node=%s used=%s limit=%s",
                    device_id, topic["code"], generated_this_week, limit)
        return {"action": "budget_exceeded", "used": generated_this_week, "limit": limit,
                "gap": gap}

    need_count = max(store.NEED_TOTAL, store.NEED_TOTAL - gap["total"])
    need_count = -(-need_count // store.NEED_TOTAL) * store.NEED_TOTAL   # 向上取整到 5 的倍数
    need_medium = max(0, store.NEED_MEDIUM - gap["medium"])
    need_hard = max(0, store.NEED_HARD - gap["hard"])
    need_easy = max(0, need_count - need_medium - need_hard)

    task_id = _next_task_id(db, now_iso, device_id, str(topic["code"]))
    try:
        task = store.create_task(
            db, task_id=task_id, student_id=device_id, node_code=str(topic["code"]),
            weakness_id=str(weakness["weakness_id"]), causes=causes, need_count=need_count,
            need_medium=need_medium, need_hard=need_hard,
            exclude_ids=sorted(store.done_keys(db, device_id, int(topic_id), str(topic["code"]))),
            now_iso=now_iso,
        )
    except Exception as exc:  # noqa: BLE001 - active_key 唯一索引：并发下另一路已经建了
        existing = store.active_task(db, device_id, str(weakness["weakness_id"]))
        if existing is None:
            log.warning("create_task_failed student=%s node=%s err=%r", device_id,
                        topic["code"], exc)
            return {"action": "error", "error": type(exc).__name__}
        return {"action": "reuse_task", "task_id": existing["task_id"], "gap": gap}
    log.info("task_created task=%s student=%s node=%s need=%s gap=%s", task_id, device_id,
             topic["code"], need_count, gap)
    return {"action": "created", "task_id": task["task_id"], "gap": gap,
            "need_count": need_count}


def _next_task_id(db, now_iso: str, device_id: str, node_code: str) -> str:
    """`gen_20261122_<device8>_<node>_001`。同一天同节点递增，便于人读日志。"""
    prefix = f"gen_{now_iso[:10].replace('-', '')}_{device_id[:8]}_{node_code}"
    row = db.query_one("SELECT COUNT(*) AS n FROM generation_task WHERE task_id LIKE ?",
                       (prefix + "%",))
    return f"{prefix}_{int((row or {}).get('n') or 0) + 1:03d}"


def after_answers(db, *, device_id: str, topic_ids, now_iso: str, config=None) -> list[dict]:
    """判分/录错题提交之后调用。任何异常都吞掉并记日志：生成管道坏了不能影响孩子答题。"""
    outcomes = []
    for topic_id in sorted({int(value) for value in topic_ids}):
        try:
            outcomes.append(check(db, device_id=device_id, topic_id=topic_id, now_iso=now_iso,
                                  config=config))
        except Exception:  # noqa: BLE001
            log.exception("trigger_failed student=%s topic=%s", device_id, topic_id)
            outcomes.append({"action": "error"})
    return outcomes
