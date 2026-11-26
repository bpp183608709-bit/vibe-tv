"""生成管道的数据访问层：三张表 + 只读查询，全部在这里。

分成两层的理由：触发器、Worker、监控、会话四条路径都要问"这个学生在这个节点还剩什么题"，
如果各自写一份 SQL，它们迟早会对"可用题"给出不同定义——这正是决策 C 最难查的那类 bug。
所以 SQL 只写一次。

题目 ID 的处理（重要）：预置题的键是 `question.code`（如 `math-6up-d01-q01`），生成题的键是
`generated_question.question_id`（如 `gen-01J...`）。两者拼成一个字符串键空间，才能与"这个学生
已做过哪些题"做集合差；`question.id` 是自增整数，生成题没有，所以不能拿它当键。

所有函数接受"有 query/query_one/execute 的对象"，即 `Database` 或事务里的 `Cursor`，两者通用。
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta

#: 第一次消除需要的题量与难度配比。改这里等于改规则，必须同步 docs/generation-pipeline.md。
NEED_TOTAL = 5
NEED_MEDIUM = 2
NEED_HARD = 1

STATUS_PENDING = "pending"
STATUS_RUNNING = "running"
STATUS_VALIDATING = "validating"
STATUS_DONE = "done"
STATUS_FAILED = "failed"
#: 认为"任务还在进行中"的状态。G1 用它判重，active_key 也只在其中一面非空。
IN_FLIGHT = (STATUS_PENDING, STATUS_RUNNING, STATUS_VALIDATING)
FINAL = (STATUS_DONE, STATUS_FAILED)


def new_id() -> str:
    """ULID；独立运行时（没有 server 包）退回 uuid，两者都是 26 位大写。"""
    try:
        from server.app.ids import new_ulid

        return new_ulid()
    except Exception:  # noqa: BLE001
        import uuid

        return uuid.uuid4().hex.upper()[:26]


def loads(value, default):
    """JSON 列在 MySQL 是 JSON、在 SQLite 是 TEXT，两种都可能已经是 Python 对象。"""
    if value is None or value == "":
        return default
    if isinstance(value, (list, dict)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def week_start(now_iso: str) -> str:
    """自然周的周一 00:00:00。成本上限按这个边界重置。"""
    day = date.fromisoformat(now_iso[:10])
    monday = day - timedelta(days=day.weekday())
    return f"{monday.isoformat()} 00:00:00"


# ---------------------------------------------------------------------------
# 只读：节点、薄弱项、已完成、可用题
# ---------------------------------------------------------------------------


def topic_context(runner, topic_id: int) -> dict | None:
    """一个诊断节点的全部展示信息。`ability_lines` 取题库里实际出现的标签，与设计声明一致。"""
    row = runner.query_one(
        "SELECT t.id, t.code, t.name_zh, t.summary_zh, t.chapter_order,"
        " u.code AS unit_code, u.name_zh AS unit_name, s.name_zh AS subject_name"
        " FROM topic t JOIN unit u ON u.id = t.unit_id"
        " JOIN textbook b ON b.id = u.textbook_id"
        " JOIN subject s ON s.id = b.subject_id"
        " WHERE t.id = ?",
        (topic_id,),
    )
    if row is None:
        return None
    lines = [r["ability_tag"] for r in runner.query(
        "SELECT DISTINCT ability_tag FROM question"
        " WHERE topic_id = ? AND ability_tag IS NOT NULL ORDER BY ability_tag",
        (topic_id,),
    )]
    row = dict(row)
    row["ability_lines"] = lines
    return row


def topic_by_code(runner, code: str) -> dict | None:
    row = runner.query_one("SELECT id FROM topic WHERE code = ?", (code,))
    if row is None:
        return None
    return topic_context(runner, int(row["id"]))


def weakness_for(runner, device_id: str, topic_id: int) -> dict | None:
    return runner.query_one(
        "SELECT * FROM weakness WHERE device_id = ? AND topic_id = ?", (device_id, topic_id)
    )


def done_keys(runner, device_id: str, topic_id: int, node_code: str) -> set[str]:
    """这个学生在这个节点下已经做过的题（预置 + 生成）。两次查询，各走一条索引。"""
    keys = {
        row["code"]
        for row in runner.query(
            "SELECT DISTINCT q.code AS code FROM mastery_event e"
            " JOIN question q ON q.id = e.question_id"
            " WHERE e.device_id = ? AND e.topic_id = ? AND e.question_id IS NOT NULL",
            (device_id, topic_id),
        )
        if row["code"]
    }
    keys |= {
        row["question_id"]
        for row in runner.query(
            "SELECT DISTINCT a.question_id AS question_id FROM generation_attempt a"
            " JOIN generated_question g ON g.question_id = a.question_id"
            " WHERE a.device_id = ? AND g.diagnostic_node_id = ?",
            (device_id, node_code),
        )
    }
    return keys


def _in_clause(values: list[str]) -> tuple[str, list]:
    return "(" + ",".join("?" for _ in values) + ")", list(values)


def preset_pool(runner, topic_id: int, causes: list[str]) -> list[dict]:
    """主因线上的预置题。停用与新题退役的不算。"""
    if not causes:
        return []
    clause, params = _in_clause(causes)
    return [
        dict(row)
        for row in runner.query(
            "SELECT q.code AS `key`, q.ability_tag, q.difficulty, q.stem"
            " FROM question q WHERE q.topic_id = ? AND q.retired_at IS NULL"
            " AND q.verify_status <> 'rejected'"
            f" AND q.ability_tag IN {clause}",
            [topic_id] + params,
        )
    ]


def generated_pool(runner, node_code: str, causes: list[str]) -> list[dict]:
    """全局可用的生成题。G0：不复用它们的触发器会让每个学生都重新生成一遍同一批题。"""
    if not causes:
        return []
    clause, params = _in_clause(causes)
    return [
        dict(row)
        for row in runner.query(
            "SELECT question_id AS `key`, ability_tag, difficulty, stem, options"
            " FROM generated_question WHERE diagnostic_node_id = ? AND status = 'active'"
            f" AND ability_tag IN {clause}",
            [node_code] + params,
        )
    ]


def preset_options(runner, codes: list[str]) -> dict[str, list[str]]:
    """预置题的选项在 question_option 里，会话视图要按 key 把它们拼回去。"""
    if not codes:
        return {}
    clause, params = _in_clause(codes)
    out: dict[str, list[str]] = {}
    for row in runner.query(
        "SELECT q.code AS code, o.text AS text FROM question_option o"
        " JOIN question q ON q.id = o.question_id"
        f" WHERE q.code IN {clause} ORDER BY q.code, o.label",
        params,
    ):
        out.setdefault(row["code"], []).append(row["text"])
    return out


def weekly_generated(runner, student_id: str, now_iso: str) -> int:
    row = runner.query_one(
        "SELECT COUNT(*) AS n FROM generated_question g"
        " JOIN generation_task t ON t.task_id = g.task_id"
        " WHERE t.student_id = ? AND g.created_at >= ?",
        (student_id, week_start(now_iso)),
    )
    return int((row or {}).get("n") or 0)


def active_task(runner, student_id: str, weakness_id: str) -> dict | None:
    """G1 的读侧。写侧靠 generation_task.active_key 上的唯一索引兜底，两边都要。"""
    placeholders = ",".join("?" for _ in IN_FLIGHT)
    return runner.query_one(
        "SELECT * FROM generation_task WHERE student_id = ? AND weakness_id = ?"
        f" AND status IN ({placeholders}) ORDER BY created_at DESC LIMIT 1",
        [student_id, weakness_id] + list(IN_FLIGHT),
    )


def node_in_flight(runner, student_id: str, node_code: str) -> dict | None:
    """这个节点上该学生有没有还在生成的任务。S2 的"题目加载中"就靠它判断要不要等。"""
    placeholders = ",".join("?" for _ in IN_FLIGHT)
    return runner.query_one(
        "SELECT task_id, status FROM generation_task WHERE student_id = ?"
        f" AND diagnostic_node_id = ? AND status IN ({placeholders})"
        " ORDER BY created_at DESC LIMIT 1",
        [student_id, node_code] + list(IN_FLIGHT),
    )


def latest_fallback_task(runner, student_id: str, node_code: str) -> dict | None:
    return runner.query_one(
        "SELECT * FROM generation_task WHERE student_id = ? AND diagnostic_node_id = ?"
        " AND fallback_questions IS NOT NULL ORDER BY created_at DESC LIMIT 1",
        (student_id, node_code),
    )


# ---------------------------------------------------------------------------
# 写：任务
# ---------------------------------------------------------------------------


def create_task(db, *, task_id: str, student_id: str, node_code: str, weakness_id: str,
                causes: list[str], need_count: int, need_medium: int, need_hard: int,
                exclude_ids: list[str], now_iso: str) -> dict:
    """落一条 pending 任务。`active_key` 上的唯一索引是 G1 的最后一道锁。"""
    db.execute(
        "INSERT INTO generation_task (task_id, student_id, diagnostic_node_id, weakness_id,"
        " primary_causes, need_count, need_medium, need_hard, exclude_question_ids, status,"
        " attempt, reclaims, active_key, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?)",
        (task_id, student_id, node_code, weakness_id, dumps(causes), need_count, need_medium,
         need_hard, dumps(exclude_ids), STATUS_PENDING, f"{student_id}|{weakness_id}", now_iso),
    )
    return db.query_one("SELECT * FROM generation_task WHERE task_id = ?", (task_id,))


def claim_task(db, task_id: str, now_iso: str) -> bool:
    """原子认领：只有把 status 从 pending 改成 running 的那一次会返回 1。"""
    changed = db.execute(
        "UPDATE generation_task SET status = ?, started_at = ?, attempt = attempt + 1"
        " WHERE task_id = ? AND status = ?",
        (STATUS_RUNNING, now_iso, task_id, STATUS_PENDING),
    )
    return int(changed) == 1


def next_pending(db) -> dict | None:
    return db.query_one(
        "SELECT * FROM generation_task WHERE status = ? ORDER BY created_at, task_id LIMIT 1",
        (STATUS_PENDING,),
    )


def mark_running_stale(db, *, now_iso: str, stale_seconds: int, max_reclaim: int) -> list[str]:
    """Q：Worker 崩溃后把 running 放回队列，每任务最多一次，防止死循环。"""
    cutoff = (datetime.fromisoformat(now_iso) - timedelta(seconds=stale_seconds)).strftime(
        "%Y-%m-%d %H:%M:%S")
    rows = db.query(
        "SELECT task_id FROM generation_task WHERE status = ? AND started_at IS NOT NULL"
        " AND started_at < ? AND reclaims < ?",
        (STATUS_RUNNING, cutoff, max_reclaim),
    )
    reclaimed = []
    for row in rows:
        changed = db.execute(
            "UPDATE generation_task SET status = ?, reclaims = reclaims + 1, started_at = NULL,"
            " error = ? WHERE task_id = ? AND status = ?",
            (STATUS_PENDING, "reclaimed_after_worker_exit", row["task_id"], STATUS_RUNNING),
        )
        if int(changed) == 1:
            reclaimed.append(row["task_id"])
    return reclaimed


def finish_task(db, *, task_id: str, status: str, now_iso: str, error: str | None = None,
                fallback: list[dict] | None = None) -> None:
    """终态：清空 active_key，G1 的唯一索引随之释放。"""
    if status not in FINAL:
        raise ValueError(f"not a final status: {status}")
    db.execute(
        "UPDATE generation_task SET status = ?, finished_at = ?, error = ?, active_key = NULL,"
        " fallback_questions = COALESCE(?, fallback_questions) WHERE task_id = ?",
        (status, now_iso, error, dumps(fallback) if fallback is not None else None, task_id),
    )


def set_status(db, task_id: str, status: str, now_iso: str) -> None:
    db.execute(
        "UPDATE generation_task SET status = ?, started_at = COALESCE(started_at, ?)"
        " WHERE task_id = ?",
        (status, now_iso, task_id),
    )


# ---------------------------------------------------------------------------
# 写：生成题与作答记录
# ---------------------------------------------------------------------------


def insert_generated(db, *, question_id: str, task_id: str, node_code: str, ability_tag: str,
                     difficulty: int, question_type: str, stem: str, options: list | None,
                     correct_answer: str, explanation: str | None, verify_flags: dict,
                     now_iso: str) -> None:
    db.execute(
        "INSERT INTO generated_question (question_id, task_id, diagnostic_node_id, ability_tag,"
        " difficulty, question_type, stem, options, correct_answer, explanation, source, status,"
        " verify_flags, usage_count, correct_count, correct_rate, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'generated', 'active', ?, 0, 0, NULL, ?)",
        (question_id, task_id, node_code, ability_tag, difficulty, question_type, stem,
         dumps(options) if options is not None else None, correct_answer, explanation,
         dumps(verify_flags), now_iso),
    )


def record_attempt(db, *, attempt_id: str, question_id: str, device_id: str, chosen: str,
                   is_correct: bool, now_iso: str) -> None:
    """作答账本。usage_count 不在这里累加——R4 要求统计异步，交给 monitor.refresh_counters。"""
    db.execute(
        "INSERT INTO generation_attempt (id, question_id, device_id, chosen, is_correct, answered_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (attempt_id, question_id, device_id, chosen, 1 if is_correct else 0, now_iso),
    )


def generated_question(runner, question_id: str) -> dict | None:
    return runner.query_one(
        "SELECT * FROM generated_question WHERE question_id = ?", (question_id,)
    )


def node_corpus(runner, node_code: str) -> list[tuple[str, str]]:
    """V3 的比对对象 3 与 4：该节点下预置题 + 已有生成题的全部题干。

    生成题这边**不筛状态**：`rejected` 的题干也要挡（R2 的后半句——同一道错题不许被再生成
    一次），`suspended` 同理。库里留着的唯一用处就是别再撞上它。
    """
    rows = runner.query(
        "SELECT q.code AS `key`, q.stem AS stem FROM question q JOIN topic t ON t.id = q.topic_id"
        " WHERE t.code = ? AND q.retired_at IS NULL",
        (node_code,),
    )
    rows += runner.query(
        "SELECT question_id AS `key`, stem FROM generated_question"
        " WHERE diagnostic_node_id = ?",
        (node_code,),
    )
    return [(row["key"], row["stem"] or "") for row in rows]


def recent_generated_summaries(runner, node_code: str, ability_tag: str, difficulty: int,
                               limit: int, *, now_iso: str) -> list[str]:
    """G1b：同节点同线同难度、30 天内、仍 active 的生成题摘要，按时间倒序。"""
    cutoff = (datetime.fromisoformat(now_iso) - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
    rows = runner.query(
        "SELECT stem FROM generated_question WHERE diagnostic_node_id = ? AND ability_tag = ?"
        " AND difficulty = ? AND status = 'active' AND created_at >= ?"
        " ORDER BY created_at DESC, question_id DESC LIMIT ?",
        (node_code, ability_tag, difficulty, cutoff, limit),
    )
    return [row["stem"] or "" for row in rows]


def exclude_summaries(runner, device_id: str, keys: list[str], limit: int) -> list[dict]:
    """把"已做过的题"的 id 还原成 prompt 要的摘要，并按**最近做过**排序（P1 的截断依据）。

    预置题与生成题分两条查询，各自带一条索引；合并后按最后作答时间倒序取前 limit 条。
    """
    if not keys:
        return []
    clause, params = _in_clause(keys)
    rows = [
        dict(row) for row in runner.query(
            "SELECT q.code AS `key`, q.stem AS stem, q.difficulty AS difficulty,"
            " q.ability_tag AS ability_tag, MAX(e.created_at) AS last_at"
            " FROM question q LEFT JOIN mastery_event e"
            " ON e.question_id = q.id AND e.device_id = ?"
            f" WHERE q.code IN {clause}"
            " GROUP BY q.code, q.stem, q.difficulty, q.ability_tag",
            [device_id] + params,
        )
    ]
    rows += [
        dict(row) for row in runner.query(
            "SELECT g.question_id AS `key`, g.stem AS stem, g.difficulty AS difficulty,"
            " g.ability_tag AS ability_tag, MAX(a.answered_at) AS last_at"
            " FROM generated_question g LEFT JOIN generation_attempt a"
            " ON a.question_id = g.question_id AND a.device_id = ?"
            f" WHERE g.question_id IN {clause}"
            " GROUP BY g.question_id, g.stem, g.difficulty, g.ability_tag",
            [device_id] + params,
        )
    ]
    rows.sort(key=lambda row: str(row.get("last_at") or ""), reverse=True)
    out = []
    for row in rows[:limit]:
        out.append({"stem": row["stem"], "difficulty": row["difficulty"],
                    "ability_tag": row["ability_tag"]})
    return out


def fallback_pool(runner, device_id: str, topic_id: int, causes: list[str],
                  limit: int) -> list[dict]:
    """兜底：这个学生已经做过的预置题，优先主因线、优先中难。只给当前学生用，不入全局题库。"""
    if not causes:
        return []
    clause, params = _in_clause(causes)
    rows = runner.query(
        "SELECT q.code AS `key`, q.ability_tag, q.difficulty, q.stem, MAX(e.created_at) AS last_at"
        " FROM mastery_event e JOIN question q ON q.id = e.question_id"
        " WHERE e.device_id = ? AND e.topic_id = ? AND q.retired_at IS NULL"
        f" AND q.ability_tag IN {clause}"
        " GROUP BY q.code, q.ability_tag, q.difficulty, q.stem"
        " ORDER BY CASE q.difficulty WHEN 2 THEN 0 WHEN 3 THEN 1 ELSE 2 END, last_at DESC"
        " LIMIT ?",
        [device_id, topic_id] + params + [limit],
    )
    return [dict(row) for row in rows]


def task_questions(runner, task_id: str) -> list[dict]:
    return [dict(row) for row in runner.query(
        "SELECT * FROM generated_question WHERE task_id = ? ORDER BY created_at, question_id",
        (task_id,),
    )]
