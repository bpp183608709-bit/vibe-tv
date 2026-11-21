"""T1 / T1b / T2 与 G1：触发器什么时候该建任务、什么时候不该。

这一组只测"要不要生成"，不测怎么生成。判断题的分量比看起来重：多建一条任务是白烧钱，
少建一条是孩子点消除时凑不出题——两个方向都不允许。
"""

from __future__ import annotations

import json

from conftest import DEVICE, NODE, OTHER_DEVICE, T0
from scripts.generation import store, trigger


def _task_count(db) -> int:
    return int(db.scalar("SELECT COUNT(*) FROM generation_task"))


def test_t1_sufficient_pool_creates_nothing(gen_db, add_questions, add_weakness, cfg):
    """T1 前半：2 中 + 1 难 + 2 易 已经够一次消除，不建任务。"""
    add_questions([("理解意义", 2), ("理解意义", 2), ("理解意义", 3),
                   ("理解意义", 1), ("理解意义", 1)])
    add_weakness()
    outcome = trigger.check(gen_db, device_id=DEVICE, topic_id=1, now_iso=T0, config=cfg)
    assert outcome["action"] == "sufficient"
    assert outcome["gap"]["enough"] is True
    assert _task_count(gen_db) == 0


def test_t1_gap_creates_task_with_need_five(gen_db, add_questions, add_weakness, cfg):
    """T1 后半：只有 2 道时差 3 道，任务按 5 的倍数取 5。"""
    add_questions([("理解意义", 2), ("理解意义", 1)])
    weakness_id = add_weakness()
    outcome = trigger.check(gen_db, device_id=DEVICE, topic_id=1, now_iso=T0, config=cfg)
    assert outcome["action"] == "created"
    assert outcome["need_count"] == 5
    task = gen_db.query_one("SELECT * FROM generation_task")
    assert task["status"] == store.STATUS_PENDING
    assert task["weakness_id"] == weakness_id
    assert task["diagnostic_node_id"] == NODE
    assert int(task["need_count"]) == 5
    # 已有 1 道中、1 道易：缺口是 1 中 + 1 难 + 3 易，加起来仍是 5。
    assert int(task["need_medium"]) == 1
    assert int(task["need_hard"]) == 1
    assert int(task["need_medium"]) + int(task["need_hard"]) <= int(task["need_count"])
    assert json.loads(task["primary_causes"]) == ["理解意义"]


def test_t1b_generated_questions_count_as_available(gen_db, add_questions, add_weakness, cfg):
    """G0：预置 2 道 + 已生成的 3 道 = 够用，不再生成。决策 C 的"生成一次全局复用"。"""
    add_questions([("理解意义", 2), ("理解意义", 2)])
    add_weakness()
    task = store.create_task(gen_db, task_id="gen-seed", student_id=OTHER_DEVICE, node_code=NODE,
                             weakness_id="01WEAKNESSOTHER0000000001", causes=["理解意义"],
                             need_count=5, need_medium=2, need_hard=1, exclude_ids=[], now_iso=T0)
    for index, difficulty in enumerate((1, 3, 1)):
        store.insert_generated(
            gen_db, question_id=f"gen-seed{index}", task_id=task["task_id"], node_code=NODE,
            ability_tag="理解意义", difficulty=difficulty, question_type="fill",
            stem=f"其他学生生成的第{index}题", options=None, correct_answer="1",
            explanation=None, verify_flags={}, now_iso=T0)
    outcome = trigger.check(gen_db, device_id=DEVICE, topic_id=1, now_iso=T0, config=cfg)
    assert outcome["action"] == "sufficient"
    assert _task_count(gen_db) == 1          # 只有那条种子的任务


def test_t2_weekly_budget_blocks_generation(gen_db, add_questions, add_weakness, cfg):
    """T2：本周已生成 200 题 → 不建任务，返回降级，并留下 cost_limit_exceeded 日志。"""
    add_questions([("理解意义", 2)])
    add_weakness()
    seed = store.create_task(gen_db, task_id="gen-week", student_id=DEVICE, node_code=NODE,
                             weakness_id="01WEAKSEED00000000000001", causes=["理解意义"],
                             need_count=5, need_medium=2, need_hard=1, exclude_ids=[], now_iso=T0)
    for index in range(200):
        store.insert_generated(
            gen_db, question_id=f"gen-week{index:03d}", task_id=seed["task_id"], node_code=NODE,
            ability_tag="理解意义", difficulty=2, question_type="fill",
            stem=f"本周已生成的第{index}题", options=None, correct_answer="1",
            explanation=None, verify_flags={}, now_iso=T0)
    outcome = trigger.check(gen_db, device_id=DEVICE, topic_id=1, now_iso=T0, config=cfg)
    assert outcome["action"] == "budget_exceeded"
    assert outcome["used"] == 200 and outcome["limit"] == 200
    assert _task_count(gen_db) == 1          # 没有再建


def test_g1_same_weakness_reuses_one_task(gen_db, add_questions, add_weakness, cfg):
    """G1：同一学生同一薄弱项重复触发三次，只有一个在飞任务。"""
    add_questions([("理解意义", 2)])
    add_weakness()
    outcomes = [trigger.check(gen_db, device_id=DEVICE, topic_id=1, now_iso=T0, config=cfg)
                for _ in range(3)]
    assert [item["action"] for item in outcomes] == ["created", "reuse_task", "reuse_task"]
    assert _task_count(gen_db) == 1
    assert outcomes[1]["task_id"] == outcomes[0]["task_id"]


def test_resolved_weakness_triggers_nothing(gen_db, add_questions, add_weakness, cfg):
    """已消除的薄弱项不该再要题——它已经不是薄弱项了。"""
    add_questions([("理解意义", 2)])
    add_weakness(resolved=1)
    outcome = trigger.check(gen_db, device_id=DEVICE, topic_id=1, now_iso=T0, config=cfg)
    assert outcome["action"] == "no_active_weakness"
    assert _task_count(gen_db) == 0


def test_insufficient_cause_falls_back_to_declared_lines(gen_db, add_questions, add_weakness, cfg):
    """主因线点名失败时退回节点声明的线，而不是干脆不生成。"""
    add_questions([("理解意义", 2), ("执行计算", 2)])
    add_weakness(causes=(), status="insufficient_sample")
    outcome = trigger.check(gen_db, device_id=DEVICE, topic_id=1, now_iso=T0, config=cfg)
    assert outcome["action"] == "created"
    task = gen_db.query_one("SELECT primary_causes FROM generation_task")
    assert set(json.loads(task["primary_causes"])) == {"理解意义", "执行计算"}
