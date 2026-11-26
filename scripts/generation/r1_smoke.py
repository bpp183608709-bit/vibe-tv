"""R1 演练：在真实 MySQL 上把 触发 -> Worker -> 监控 -> 复核 -> 会话 走一遍。

只在 `quiz_acceptance` 上跑（--dsn 显式给），不碰生产 `quiz`。会真调一次 DeepSeek：
一次 batch=10，成本约一两分钱，这是唯一能在 MySQL 上验证「JSON 列 + CHECK 约束 + `?` 占位符」
的办法——SQLite 上的绿不能当通行证。

    runuser -u wrongquiz -- env QUIZ_DSN=... tvault-run.sh wrong-quiz python r1_smoke.py
"""

from __future__ import annotations

import argparse
import json
import sys

from scripts.generation import config as config_mod
from scripts.generation import monitor, session, store, trigger
from scripts.generation.worker import Worker
from server.app.db import Database

DEVICE = "01R1SMOKEDEVICE0000000001"
NODE = "math-6up-d01"


def step(name: str) -> None:
    print(f"\n=== {name}")


def q(db, sql: str, params: tuple = ()) -> None:
    print(f"    {sql.strip().splitlines()[0][:70]} -> {db.execute(sql, params)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dsn", required=True)
    parser.add_argument("--keep", action="store_true", help="跑完不清数据")
    args = parser.parse_args(argv)

    db = Database(args.dsn)
    db.connect()
    cfg = config_mod.load()
    print(f"dsn={args.dsn.split('@')[-1]}  model={cfg.get('api.model')}"
          f"  max_tokens={cfg.get('api.max_tokens')}  batch={cfg.get('queue.batch_max_questions')}")

    step("0. 清掉上一轮痕迹")
    for sql in ("DELETE FROM generation_attempt", "DELETE FROM generated_question",
                "DELETE FROM generation_task", "DELETE FROM weakness WHERE device_id IN (?, ?)",
                "DELETE FROM device WHERE id IN (?, ?)"):
        db.execute(sql, (DEVICE, DEVICE[:-1] + "2") if "?" in sql else ())

    step("1. 造一个学生 + 一个已立案的薄弱项")
    db.insert("INSERT INTO device (id, name) VALUES (?, ?)", (DEVICE, "R1 演练"))
    topic = store.topic_context(db, store.topic_by_code(db, NODE)["id"])
    print(f"    topic={topic['code']} {topic['name_zh']} subject={topic['subject_name']}")
    # 每个节点满格 27 道（3 条能力线 × 3 易 3 中 3 难），本来就够一次消除，触发不会生题。
    # 要练的是"不够时怎么办"，所以把该节点的预置题临时停用——只在 quiz_acceptance 上做。
    db.execute("UPDATE question SET retired_at = NULL WHERE topic_id = ?", (topic["id"],))
    retired = db.execute("UPDATE question SET retired_at = ? WHERE topic_id = ? AND retired_at IS NULL",
                         ("2026-11-26 20:00:00", topic["id"]))
    print(f"    临时停用 {retired} 道预置题，制造库存缺口（演练库，非生产）")
    db.execute(
        "INSERT INTO weakness (weakness_id, device_id, topic_id, diagnostic_node_id, mastery_level,"
        " weighted_accuracy, sample_count, evidence_question_ids, parent_aggregate_node_id,"
        " parent_aggregate_name, resolved, opened_at, cause_tags, cause_status, initial_level)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("01R1SMOKEWEAKNESS00000001", DEVICE, topic["id"], NODE, 0, 500, 5,
         json.dumps(["x1", "x2", "x3"]), "math-6up-u01", "分数乘法", 0,
         "2026-11-26 20:00:00", json.dumps([{"tag": "理解意义"}], ensure_ascii=False), "ok", 0),
    )
    row = db.query_one("SELECT weakness_id, cause_tags, JSON_LENGTH(cause_tags) AS n"
                       " FROM weakness WHERE device_id = ?", (DEVICE,))
    print(f"    weakness={row['weakness_id']} JSON_LENGTH(cause_tags)={row['n']}")

    step("2. 触发（G1/G2/G0 全在 MySQL 上跑）")
    now = "2026-11-26 21:00:00"
    out = trigger.check(db, device_id=DEVICE, topic_id=topic["id"], now_iso=now, config=cfg)
    print(f"    action={out['action']} task={out.get('task_id')} gap={out.get('gap')}")
    assert out["action"] == "created", out
    task_id = out["task_id"]

    step("3. Worker 真调 DeepSeek，写入 generated_question")
    worker = Worker(db, cfg)
    assert worker.run_once() is True
    task = db.query_one("SELECT * FROM generation_task WHERE task_id = ?", (task_id,))
    print(f"    task={task['status']} attempt={task['attempt']} error={task['error']}")
    assert task["status"] == "done", task["error"]
    rows = db.query("SELECT question_id, ability_tag, difficulty, question_type, stem, options,"
                    " correct_answer, verify_flags, status FROM generated_question"
                    " WHERE task_id = ? ORDER BY difficulty", (task_id,))
    print(f"    入库 {len(rows)} 道")
    for row in rows:
        # MySQL 的 JSON 列回来是字符串、SQLite 是 TEXT，两边都得过 store.loads——这正是要验的。
        options = store.loads(row["options"], None)
        flags = store.loads(row["verify_flags"], None)
        print(f"      [{row['difficulty']}] {row['question_type']} {row['stem'][:46]}")
        print(f"           options={len(options) if options else 0} answer={row['correct_answer']}"
              f" flags={str(flags)[:60]}")
    assert rows, "一道都没入库"
    assert all(isinstance(store.loads(row["options"], None), list) or row["options"] is None
               for row in rows)
    assert all(store.loads(row["verify_flags"], None) for row in rows)

    step("4. 库约束：兜底题写不进 generated_question")
    try:
        db.execute(
            "INSERT INTO generated_question (question_id, task_id, diagnostic_node_id, ability_tag,"
            " difficulty, question_type, stem, correct_answer, source, status, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("gen-r1-review", task_id, NODE, "理解意义", 1, "fill", "不该写进来的题", "1",
             "review", "active", now),
        )
    except Exception as exc:  # noqa: BLE001
        print(f"    被拒：{type(exc).__name__} {str(exc)[:70]}")
    else:
        raise AssertionError("CHECK (source='generated') 没生效")
    assert int(db.scalar("SELECT COUNT(*) FROM generated_question WHERE question_id = ?",
                         ("gen-r1-review",))) == 0

    step("5. G0：另一个学生同节点同主因线，不该再生成")
    db.execute("INSERT INTO device (id, name) VALUES (?, ?)", (DEVICE[:-1] + "2", "R1 演练 B"))
    db.execute(
        "INSERT INTO weakness (weakness_id, device_id, topic_id, diagnostic_node_id, mastery_level,"
        " weighted_accuracy, sample_count, evidence_question_ids, parent_aggregate_node_id,"
        " parent_aggregate_name, resolved, opened_at, cause_tags, cause_status)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("01R1SMOKEWEAKNESS00000002", DEVICE[:-1] + "2", topic["id"], NODE, 0, 500, 5,
         "[]", "math-6up-u01", "分数乘法", 0, now,
         json.dumps([{"tag": "理解意义"}], ensure_ascii=False), "ok"),
    )
    pool_b = trigger.available_questions(db, topic=topic, device_id=DEVICE[:-1] + "2",
                                         causes=trigger.primary_causes(
                                             store.weakness_for(db, DEVICE[:-1] + "2", topic["id"]),
                                             topic))
    generated_b = [row for row in pool_b if str(row["key"]).startswith("gen-")]
    print(f"    第二个学生看得到 {len(generated_b)} 道生成题（G0：全局可用）")
    assert generated_b, "另一个学生看不到已生成题"
    other = trigger.check(db, device_id=DEVICE[:-1] + "2", topic_id=topic["id"], now_iso=now,
                          config=cfg)
    print(f"    第二个学生的触发 -> {other['action']} {other.get('gap')}")

    step("6. 会话视图（S1：不出现 source/generated/suspended 这些词）")
    view = session.build(db, device_id=DEVICE, topic_id=topic["id"], now_iso=now, config=cfg)
    blob = json.dumps(view, ensure_ascii=False)
    leaked = [word for word in session.FORBIDDEN if word in blob]
    print(f"    status={view['status']} 题数={len(view.get('questions') or [])} 泄漏={leaked}")
    print(f"    首题键：{sorted((view.get('questions') or [{}])[0].keys())}")
    assert not leaked

    step("7. 监控：usage 11 / 全错 -> suspended -> 复核 passed -> active")
    picked = rows[0]["question_id"]
    for index in range(11):
        store.record_attempt(db, attempt_id=f"01R1ATTEMPTA{index:013d}", question_id=picked,
                             device_id=DEVICE, chosen="错", is_correct=False, now_iso=now)
    suspended = monitor.scan(db, cfg, now)
    print(f"    挂起 {[item['question_id'] for item in suspended]}")
    status = db.query_one("SELECT usage_count, correct_count, correct_rate, status, suspended_at"
                          " FROM generated_question WHERE question_id = ?", (picked,))
    print(f"    {dict(status)}")
    assert status["status"] == "suspended" and int(status["usage_count"]) == 11

    queue = monitor.pending_review(db)
    print(f"    复核队列 {len(queue)} 条，首条 {queue[0]['question_id'] if queue else None}")
    print(f"    scan 幂等：再扫一次 {len(monitor.scan(db, cfg, now))} 条")
    monitor.review(db, picked, "passed", now)
    print(f"    复核通过后 status={db.scalar('SELECT status FROM generated_question WHERE question_id = ?', (picked,))}")
    assert db.scalar("SELECT status FROM generated_question WHERE question_id = ?",
                     (picked,)) == "active"

    step("8. 监控：usage 11 / 全对 -> suspended -> rejected 不可逆")
    second = rows[-1]["question_id"]
    for index in range(11):
        store.record_attempt(db, attempt_id=f"01R1ATTEMPTB{index:013d}", question_id=second,
                             device_id=DEVICE, chosen="对", is_correct=True, now_iso=now)
    monitor.scan(db, cfg, now)
    print(f"    高正确率挂起 -> {db.scalar('SELECT status FROM generated_question WHERE question_id = ?', (second,))}")
    monitor.review(db, second, "rejected", now)
    try:
        monitor.review(db, second, "passed", now)
    except ValueError as exc:
        print(f"    再想恢复被拒：{exc}")
    else:
        raise AssertionError("rejected 之后还能恢复")
    print(f"    永久下架 status={db.scalar('SELECT status FROM generated_question WHERE question_id = ?', (second,))}")

    step("9. 复核 CLI 能看到队列")
    from scripts.generation import review_cli
    print("    " + review_cli.render_list(monitor.pending_review(db)).replace("\n", "\n    ")[:300])

    step("10. 周预算计数（按 generation_attempt 回算）")
    print(f"    weekly_generated={store.weekly_generated(db, DEVICE, now)}"
          f"  limit={cfg.get('budget.weekly_question_limit')}")

    if not args.keep:
        step("清理演练数据（库留着，行删掉）")
        for sql in ("DELETE FROM generation_attempt", "DELETE FROM generated_question",
                    "DELETE FROM generation_task", "DELETE FROM weakness WHERE device_id IN (?, ?)",
                    "DELETE FROM device WHERE id IN (?, ?)"):
            params = (DEVICE, DEVICE[:-1] + "2") if "?" in sql else ()
            db.execute(sql, params)
        db.execute("UPDATE question SET retired_at = NULL WHERE topic_id = ?", (topic["id"],))

    print("\nR1 演练：全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
