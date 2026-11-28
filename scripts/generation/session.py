"""消除会话的学生端视图（S1 / S2）。

这个文件唯一不可让步的事情是**不泄露**：`source`、`generated`、`review`、`suspended`、`candidate`
这些词一个都不许出现在返回里，连字段名都不许。学生答的是一道题，不是一条生产记录。

第二件事是"等"要等得没有痕迹（S2）：先给已经有的题，页面显示通用加载；一道都还没有时给一句
通用提示。两种情况下，前端都看不出后面有个模型在工作。

会话不落表：每次调用都从"预置题 + 全局可用生成题 + 本次兜底复习题"重新推演一遍。好处是生成
一旦落库，下一次调用自动带上新题，不需要"补齐"这一步；代价是"本次会话"的边界只有
(学生, 节点)，同一节点隔几天再来仍是这批题。对 5 道题的消除短窗来说这个近似是够的。
"""

from __future__ import annotations

import re

from . import store, trigger, validator

#: S1 的黑名单。命中即视为泄露——宁可误伤一道题干里带 "source" 的英语阅读题，
#: 也不要让学生在题目列表里看到 "generated"。
FORBIDDEN = ("source", "generated", "candidate", "review", "suspended")

PREPARING_MESSAGE = "该知识点练习准备中，请稍后再试"

#: 取题顺序：中 → 难 → 易。消除短窗要 2 中 1 难 2 易/中，按这个顺序取，前三道就是硬需求。
RANK = {2: 0, 3: 1, 1: 2}


def _causes(weakness: dict | None, topic: dict) -> list[str]:
    if weakness is None:
        return list(topic.get("ability_lines") or [])
    return trigger.primary_causes(weakness, topic)


def _fallback_rows(db, device_id: str, node_code: str) -> list[dict]:
    task = store.latest_fallback_task(db, device_id, node_code)
    if task is None:
        return []
    return [
        {"key": item.get("key"), "ability_tag": item.get("ability_tag"),
         "difficulty": int(item.get("difficulty") or 2), "stem": item.get("stem"), "options": None}
        for item in store.loads(task.get("fallback_questions"), [])
    ]


def _view(row: dict, options: list[str] | None) -> dict:
    item = {"key": str(row["key"]), "stem": row["stem"]}
    if options:
        item["type"] = "choice"
        item["options"] = list(options)
    else:
        item["type"] = "fill"
    return item


def build(db, *, device_id: str, topic_id: int, now_iso: str, config=None) -> dict:
    """组装一次消除会话。`status` 只有三种：ready / partial / preparing。"""
    topic = store.topic_context(db, int(topic_id))
    if topic is None:
        raise KeyError(f"unknown topic: {topic_id}")
    node_code = str(topic["code"])
    weakness = store.weakness_for(db, device_id, int(topic_id))
    causes = _causes(weakness, topic)

    done = store.done_keys(db, device_id, int(topic_id), node_code)
    pool = store.preset_pool(db, int(topic_id), causes)
    pool += store.generated_pool(db, node_code, causes)
    pool += _fallback_rows(db, device_id, node_code)

    seen: set[str] = set()
    picked = []
    for row in pool:
        key = str(row["key"])
        if key in done or key in seen:
            continue
        seen.add(key)
        picked.append(row)
    picked.sort(key=lambda row: (RANK.get(int(row["difficulty"]), 3), str(row["key"])))
    picked = picked[:store.NEED_TOTAL]

    preset_codes = [str(row["key"]) for row in picked if not str(row["key"]).startswith("gen-")]
    preset_options = store.preset_options(db, preset_codes)
    questions = []
    for row in picked:
        key = str(row["key"])
        if key.startswith("gen-"):
            options = store.loads(row.get("options"), None)
        else:
            options = preset_options.get(key)
        questions.append(_view(row, options))

    if len(questions) >= store.NEED_TOTAL:
        return {"status": "ready", "questions": questions}
    if questions:
        # S2：先把已有的给出去；页面显示通用加载，并会在下一次调用时拿到补齐的题。
        return {"status": "partial", "questions": questions}
    return {"status": "preparing", "message": PREPARING_MESSAGE, "questions": []}


def _grade_generated(row: dict, chosen: str) -> bool:
    answer = str(row["correct_answer"] or "").strip()
    options = store.loads(row.get("options"), None)
    candidate = str(chosen or "").strip()
    if options and re.fullmatch(r"[A-Ha-h]", answer):
        labels = "ABCDEFGH"
        index = labels.index(answer.upper())
        if candidate.upper() == answer.upper():
            return True
        if 0 <= index < len(options):
            return validator.normalise_answer(candidate) == validator.normalise_answer(options[index])
        return False
    # 兜底比对容忍 `√ / 对 / 正确` 这类同义写法：判断题存的是"正确"，孩子端按钮也是"正确"，
    # 但模型偶尔把答案写成 `√`，那就必须在判分这一侧对齐，否则一道对题会被判错。
    return validator.answer_matches(answer, candidate, options)


def _grade_preset(db, question: dict, chosen: str) -> bool:
    """预置题的判分，口径与 `server/app/grade.py::_accepted_answers` 一致。

    选择题的正确答案在 `question_option`（`is_correct=1` 的那个）里，不在 `question_answer`，
    而且 `answer_norm` 对选择题常年是 NULL。少了这一段，电视端送来的字母 `B` 永远比不上一个
    空集合——真机抽查时表现为「每一道选择题都判错」。
    """
    candidate = validator.normalise_answer(chosen)
    accepted = [question.get("answer_norm") or ""]
    accepted += [
        row["text_raw"] for row in db.query(
            "SELECT text_raw FROM question_answer WHERE question_id = ? ORDER BY ordinal",
            (question["id"],),
        )
    ]
    # 字母与选项原文都认：遥控器给字母，H5 可能直接给文本。
    for row in db.query(
        "SELECT label, text FROM question_option WHERE question_id = ? AND is_correct = 1",
        (question["id"],),
    ):
        accepted += [row["label"], row["text"]]
    return any(candidate == validator.normalise_answer(item) for item in accepted if item)


def answer(db, *, device_id: str, topic_id: int, key: str, chosen: str, now_iso: str) -> dict:
    """作答并判分。生成题会写一行 `generation_attempt`（统计由 monitor 异步汇总，R4）。"""
    topic = store.topic_context(db, int(topic_id))
    if topic is None:
        raise KeyError(f"unknown topic: {topic_id}")
    key = str(key or "")

    generated = store.generated_question(db, key) if key.startswith("gen-") else None
    if generated is not None:
        if generated["diagnostic_node_id"] != topic["code"] or generated["status"] != "active":
            raise KeyError(key)
        correct = _grade_generated(generated, chosen)
        store.record_attempt(db, attempt_id=store.new_id(), question_id=key,
                             device_id=device_id, chosen=str(chosen), is_correct=correct,
                             now_iso=now_iso)
        return {"correct": correct}

    preset = db.query_one(
        "SELECT q.* FROM question q JOIN topic t ON t.id = q.topic_id"
        " WHERE q.code = ? AND t.code = ?",
        (key, topic["code"]),
    )
    if preset is None:
        raise KeyError(key)
    return {"correct": _grade_preset(db, preset, chosen)}
