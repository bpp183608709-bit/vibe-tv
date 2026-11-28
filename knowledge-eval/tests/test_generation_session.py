"""T8 / S1 / S2：学生在消除阶段看到的到底是什么。

三条要求，一条比一条细：

* T8  —— 生成题入库后，同一个节点的下一次会话里就要出现，不需要"补齐"这一步；
* S1  —— 返回里不许出现 `source` / `generated` / `candidate` / `review` / `suspended`，
         连字段名都不许。孩子答的是一道题，不是一条生产记录；
* S2  —— 生成还没跑完时，先给已有的题（partial），一道都没有时给一句通用提示（preparing）。
         两种情况下都不能出现"正在生成""请等待模型"这类痕迹。

另外守一条容易走歪的边界：兜底的复习题只属于这一次会话，绝不能因为"会话要用它"就写进
全局题库——那等于让降级路径把预置题灌成生成题。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime

import pytest

from conftest import DEVICE, NODE, T0, make_batch
from scripts.generation import session, store, trigger
from scripts.generation.worker import Worker

CLOCK = lambda: datetime(2026, 11, 22, 9, 0, 0)  # noqa: E731


def _generated(db, question_id: str, *, difficulty: int = 2, ability: str = "理解意义",
               status: str = "active", stem: str | None = None) -> str:
    store.insert_generated(
        db, question_id=question_id, task_id="gen-task", node_code=NODE, ability_tag=ability,
        difficulty=difficulty, question_type="choice",
        stem=stem or f"{ability}的第{question_id}道题的题干", options=["错的说法", "对的说法"],
        correct_answer="B", explanation=None, verify_flags={"method": "llm"}, now_iso=T0,
    )
    if status != "active":
        db.execute("UPDATE generated_question SET status = ? WHERE question_id = ?",
                   (status, question_id))
    return question_id


def _build(db, *, device_id: str = DEVICE) -> dict:
    return session.build(db, device_id=device_id, topic_id=1, now_iso=T0)


def _leaks(payload: dict) -> list[str]:
    text = json.dumps(payload, ensure_ascii=False).lower()
    return [word for word in session.FORBIDDEN if word in text]


# ---------------------------------------------------------------------------
# T8：生成题必须被看见
# ---------------------------------------------------------------------------


def test_t8_generated_questions_reach_the_session(gen_db, cfg, add_weakness, fake_client):
    """T8：走完一次真实的生成流程，会话里就该有 5 道题，且一个字段都不泄露。"""
    add_weakness()
    created = trigger.check(gen_db, device_id=DEVICE, topic_id=1, now_iso=T0, config=cfg)
    assert created["action"] == "created"
    worker = Worker(gen_db, cfg, client=fake_client([make_batch(0)]), clock=CLOCK)
    assert worker.run_once() is True

    view = _build(gen_db)
    assert view["status"] == "ready"
    assert len(view["questions"]) == 5
    assert all(str(item["key"]).startswith("gen-") for item in view["questions"])
    assert all(item["type"] == "choice" and item["options"] for item in view["questions"])
    assert _leaks(view) == []


def test_answered_questions_do_not_come_back(gen_db, add_weakness):
    """同一节点再来一次时，已经答过的题不再重复出现（否则"消除"就没完没了）。"""
    add_weakness()
    for index in range(6):
        _generated(gen_db, f"gen-{index:02d}")
    first = _build(gen_db)
    assert len(first["questions"]) == 5
    for item in first["questions"]:
        session.answer(gen_db, device_id=DEVICE, topic_id=1, key=item["key"],
                       chosen="B", now_iso=T0)
    again = _build(gen_db)
    assert again["status"] == "preparing" or all(
        item["key"] not in {row["key"] for row in first["questions"]}
        for item in again["questions"])


def test_suspended_question_is_not_offered(gen_db, add_weakness):
    """被监控挂起的题立刻从会话里消失（复核前不可用）。"""
    add_weakness()
    _generated(gen_db, "gen-hidden", status="suspended")
    _generated(gen_db, "gen-visible")
    keys = {item["key"] for item in _build(gen_db)["questions"]}
    assert keys == {"gen-visible"}


# ---------------------------------------------------------------------------
# S1：不泄露
# ---------------------------------------------------------------------------


def test_s1_responses_never_contain_production_words(gen_db, add_weakness):
    """S1：ready / partial / preparing 三种返回都要过黑名单。"""
    add_weakness()
    _generated(gen_db, "gen-a")
    partial = _build(gen_db)
    assert _leaks(partial) == []
    assert partial["status"] == "partial"

    for index in range(4):
        _generated(gen_db, f"gen-more-{index}")
    ready = _build(gen_db)
    assert ready["status"] == "ready"
    assert _leaks(ready) == []

    empty = session.build(gen_db, device_id="01DEVICENOBODY00000000000", topic_id=1, now_iso=T0)
    assert empty["status"] == "preparing"
    assert _leaks(empty) == []
    assert "生成" not in json.dumps(empty, ensure_ascii=False)
    assert "模型" not in json.dumps(empty, ensure_ascii=False)


# ---------------------------------------------------------------------------
# S2：等待的两个形态
# ---------------------------------------------------------------------------


def test_s2_partial_returns_what_exists(gen_db, add_weakness):
    """S2：只有 2 道就先给 2 道，标 partial，让页面自己显示通用加载。"""
    add_weakness()
    _generated(gen_db, "gen-p1", difficulty=2)
    _generated(gen_db, "gen-p2", difficulty=3)
    view = _build(gen_db)
    assert view["status"] == "partial"
    assert len(view["questions"]) == 2
    assert "message" not in view                 # partial 不带话术，页面显示加载即可


def test_s2_preparing_gives_one_generic_message(gen_db, add_weakness):
    """S2：一道题都没有 → preparing + 固定话术。"""
    add_weakness()
    view = _build(gen_db)
    assert view == {"status": "preparing", "message": session.PREPARING_MESSAGE, "questions": []}


def test_questions_are_ordered_medium_hard_easy(gen_db, add_weakness):
    """取题顺序：中 → 难 → 易。消除短窗前三道就是硬需求，顺序错了孩子会先做到简单题。"""
    add_weakness()
    _generated(gen_db, "gen-easy", difficulty=1)
    _generated(gen_db, "gen-medium", difficulty=2)
    _generated(gen_db, "gen-hard", difficulty=3)
    keys = [item["key"] for item in _build(gen_db)["questions"]]
    assert keys == ["gen-medium", "gen-hard", "gen-easy"]


# ---------------------------------------------------------------------------
# 作答
# ---------------------------------------------------------------------------


def test_generated_answer_writes_the_ledger_only(gen_db, add_weakness):
    """R4：作答只写一笔账，usage / correct_rate 留给监控异步汇总。

    选项字母与选项原文都认：电视端遥控器给的是字母，H5 可能直接提交文本。
    """
    add_weakness()
    _generated(gen_db, "gen-answer")
    assert session.answer(gen_db, device_id=DEVICE, topic_id=1, key="gen-answer",
                          chosen="B", now_iso=T0) == {"correct": True}
    assert session.answer(gen_db, device_id=DEVICE, topic_id=1, key="gen-answer",
                          chosen="对的说法", now_iso=T0) == {"correct": True}
    assert session.answer(gen_db, device_id=DEVICE, topic_id=1, key="gen-answer",
                          chosen="错的说法", now_iso=T0) == {"correct": False}
    assert int(gen_db.scalar("SELECT COUNT(*) FROM generation_attempt")) == 3
    assert int(gen_db.scalar("SELECT usage_count FROM generated_question")) == 0


def test_answer_rejects_unknown_and_suspended(gen_db, add_weakness):
    """答一道不存在或已挂起的题 = KeyError，不能让统计里出现幽灵作答。"""
    add_weakness()
    _generated(gen_db, "gen-off", status="suspended")
    for key in ("gen-missing", "gen-off"):
        try:
            session.answer(gen_db, device_id=DEVICE, topic_id=1, key=key, chosen="B", now_iso=T0)
        except KeyError:
            continue
        raise AssertionError(f"{key} was answered")   # pragma: no cover
    assert int(gen_db.scalar("SELECT COUNT(*) FROM generation_attempt")) == 0


def test_preset_answer_is_graded_from_question_answer(gen_db, add_questions, add_weakness):
    """预置题仍走原来的答案表，不因为混进了消除会话就换一套判分。"""
    add_weakness()
    code = add_questions([("理解意义", 2)])[0]
    assert session.answer(gen_db, device_id=DEVICE, topic_id=1, key=code, chosen="A",
                          now_iso=T0) == {"correct": True}
    assert session.answer(gen_db, device_id=DEVICE, topic_id=1, key=code, chosen="B",
                          now_iso=T0) == {"correct": False}


def test_preset_choice_is_graded_by_its_option_label(gen_db, add_questions, add_weakness):
    """预置选择题的正确答案在 `question_option`，不在 `answer_norm`。

    生产库里选择题的 `answer_norm` 是 NULL（`id=127` 那道「灯塔在轮船北偏东 35°」就是），
    正确答案只在 `question_option.is_correct=1` 那一行。抽查时电视端送来的是字母，
    少了这一段映射，每一道选择题都会判错——真机上就是这么发现的第一条。
    """
    add_weakness()
    code = "math-6up-d05-q02"
    gen_db.execute(
        "INSERT INTO question (id, textbook_id, topic_id, code, angle, ability_tag, difficulty,"
        " qtype, stem, stem_len, answer_norm, verify_status, template_key, param_hash)"
        " VALUES (1200, 1, 1, ?, 'recall', '理解意义', 2, 'choice', '灯塔在北偏东 35°…', 20,"
        " NULL, 'manual_ok', 't900', 'h900')",
        (code,),
    )
    for label, text, correct in (
        ("A", "灯塔的正北方向", 0),
        ("B", "正北方向向东转过的角", 1),
        ("C", "正东方向向北转过的角", 0),
    ):
        gen_db.execute(
            "INSERT INTO question_option (question_id, label, text, is_correct) VALUES (1200, ?, ?, ?)",
            (label, text, correct),
        )

    def ask(chosen: str) -> bool:
        return session.answer(gen_db, device_id=DEVICE, topic_id=1, key=code, chosen=chosen,
                              now_iso=T0)["correct"]

    assert ask("B") is True
    assert ask("正北方向向东转过的角") is True
    assert ask("A") is False
    assert ask("正东方向向北转过的角") is False


# ---------------------------------------------------------------------------
# 负样本：兜底题不许进题库
# ---------------------------------------------------------------------------


def test_fallback_questions_are_session_only(gen_db, add_weakness, add_questions):
    """兜底（source=review）只能出现在会话里，`generated_question` 一行都不许加。"""
    add_weakness()
    codes = add_questions([("理解意义", 2), ("理解意义", 3)])
    store.create_task(gen_db, task_id="gen-task-fallback", student_id=DEVICE, node_code=NODE,
                      weakness_id="01WEAKNESSGENERATION000001", causes=["理解意义"],
                      need_count=5, need_medium=2, need_hard=1, exclude_ids=[], now_iso=T0)
    store.finish_task(
        gen_db, task_id="gen-task-fallback", status=store.STATUS_FAILED, now_iso=T0,
        error="api_timeout",
        fallback=[{"key": code, "ability_tag": "理解意义", "difficulty": 2,
                   "stem": f"{code} 的题干", "source": "review"} for code in codes],
    )

    view = _build(gen_db)
    assert view["status"] == "partial"
    assert {item["key"] for item in view["questions"]} == set(codes)
    assert _leaks(view) == []
    assert int(gen_db.scalar("SELECT COUNT(*) FROM generated_question")) == 0


def test_review_question_cannot_be_inserted_at_all(gen_db):
    """负样本：就算有人绕过会话层直接写库，`source='review'` 也必须被库自己挡住。

    "代码里目前不这么写"不算防护——降级路径最容易被后来的人顺手改成"分支写库"。约束在
    `generated_question.source` 上，代价是一次迁移，换来的是这条边界不靠自觉。
    """
    with pytest.raises(sqlite3.IntegrityError):
        gen_db.execute(
            "INSERT INTO generated_question (question_id, task_id, diagnostic_node_id,"
            " ability_tag, difficulty, question_type, stem, options, correct_answer, source,"
            " status, created_at)"
            " VALUES ('gen-review', 'gen-task', ?, '理解意义', 2, 'choice', '复习题的题干',"
            " NULL, 'A', 'review', 'active', ?)",
            (NODE, T0),
        )
    assert int(gen_db.scalar("SELECT COUNT(*) FROM generated_question")) == 0
