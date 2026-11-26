"""T11 / T12 / T13：决策 C 的补偿机制。

决策 C 允许"校验通过即入正式题库、全局可用"，代价就是错的题会先被孩子做到。唯一的兜底是这条
事后监控，所以这三条用例守的不是"功能有没有"，而是三个不能松的口子：

* T11 使用量门槛 —— 做了 3 次全错不算异常，做够了 10 次才算。门槛不生效的话，头两个孩子
  就会把一批正常题误判成坏题；
* T12 幂等 —— 每 6 小时扫一次，同一道题不能每扫一次就往复核队列里塞一条；
* T13 复核不可逆 —— rejected 之后不能再被恢复到 active，否则就成了"复核—恢复—再异常"的循环。

还有一条不是编号内的：`refresh_counters` 必须能从 `generation_attempt` 把计数重算出来。
正确率是事后算的（R4），作答链路只写账本，不碰这两列——重算逻辑错了，上面三条全部失效。
"""

from __future__ import annotations

from conftest import DEVICE, NODE, T0
from scripts.generation import monitor, store, validator

LATER = "2026-11-22 15:00:00"
EVEN_LATER = "2026-11-22 21:00:00"


def _question(db, question_id: str, *, difficulty: int = 2, ability: str = "理解意义") -> str:
    store.insert_generated(
        db, question_id=question_id, task_id="gen-task", node_code=NODE,
        ability_tag=ability, difficulty=difficulty, question_type="choice",
        stem=f"{ability}的第{question_id}题的题干文字", options=["A", "B"],
        correct_answer="A", explanation=None,
        verify_flags={"method": "llm", "llm_only": True}, now_iso=T0,
    )
    return question_id


def _answer(db, question_id: str, *, right: int, wrong: int) -> None:
    for index in range(right):
        store.record_attempt(db, attempt_id=f"att-{question_id}-r{index}", question_id=question_id,
                             device_id=DEVICE, chosen="A", is_correct=True, now_iso=T0)
    for index in range(wrong):
        store.record_attempt(db, attempt_id=f"att-{question_id}-w{index}", question_id=question_id,
                             device_id=DEVICE, chosen="B", is_correct=False, now_iso=T0)


def _status(db, question_id: str) -> dict:
    return db.query_one("SELECT status, suspended_at, reviewed_at, review_result, correct_rate"
                        " FROM generated_question WHERE question_id = ?", (question_id,))


# ---------------------------------------------------------------------------
# T11：使用量门槛与两端异常
# ---------------------------------------------------------------------------


def test_counters_are_recomputed_from_attempts(gen_db):
    """R4：usage / correct / rate 全部由账本重算，不靠作答链路累加。"""
    question_id = _question(gen_db, "gen-counters")
    _answer(gen_db, question_id, right=3, wrong=7)

    assert int(gen_db.scalar("SELECT usage_count FROM generated_question")) == 0  # 写账本时不累加
    monitor.refresh_counters(gen_db)
    row = _status(gen_db, question_id)
    assert int(gen_db.scalar("SELECT usage_count FROM generated_question")) == 10
    assert int(gen_db.scalar("SELECT correct_count FROM generated_question")) == 3
    assert abs(float(row["correct_rate"]) - 0.3) < 1e-9


def test_low_usage_is_never_suspended(gen_db, cfg):
    """T11：9 次全错也不动。数量不够时正确率没有意义。"""
    question_id = _question(gen_db, "gen-few")
    _answer(gen_db, question_id, right=0, wrong=9)
    assert monitor.scan(gen_db, cfg, LATER) == []
    assert _status(gen_db, question_id)["status"] == "active"


def test_always_wrong_is_suspended_after_ten_uses(gen_db, cfg):
    """T11：10 次全错 → suspended，进复核队列。"""
    question_id = _question(gen_db, "gen-broken")
    _answer(gen_db, question_id, right=0, wrong=10)
    suspended = monitor.scan(gen_db, cfg, LATER)

    assert [item["question_id"] for item in suspended] == [question_id]
    assert suspended[0]["usage_count"] == 10
    row = _status(gen_db, question_id)
    assert row["status"] == "suspended" and row["suspended_at"] == LATER
    queue = monitor.pending_review(gen_db)
    assert [item["question_id"] for item in queue] == [question_id]


def test_always_right_is_suspended_too(gen_db, cfg):
    """T11：正确率 > 0.95 同样异常——太易的题占掉消除短窗的名额，一样该下架。"""
    question_id = _question(gen_db, "gen-trivial")
    _answer(gen_db, question_id, right=10, wrong=0)
    suspended = monitor.scan(gen_db, cfg, LATER)
    assert [item["question_id"] for item in suspended] == [question_id]
    assert _status(gen_db, question_id)["status"] == "suspended"


def test_normal_rate_stays_active(gen_db, cfg):
    """T11 的负样本：0.7 的正确率在区间内，一次都不能挂。"""
    question_id = _question(gen_db, "gen-normal")
    _answer(gen_db, question_id, right=7, wrong=3)
    assert monitor.scan(gen_db, cfg, LATER) == []
    assert _status(gen_db, question_id)["status"] == "active"


# ---------------------------------------------------------------------------
# T12：幂等
# ---------------------------------------------------------------------------


def test_second_scan_does_not_duplicate(gen_db, cfg):
    """T12：连扫两次，第二次空手而归，复核队列里始终只有一条。"""
    question_id = _question(gen_db, "gen-idempotent")
    _answer(gen_db, question_id, right=0, wrong=10)

    assert len(monitor.scan(gen_db, cfg, LATER)) == 1
    assert monitor.scan(gen_db, cfg, EVEN_LATER) == []
    assert len(monitor.pending_review(gen_db)) == 1
    assert _status(gen_db, question_id)["suspended_at"] == LATER   # 时间没被第二次覆盖


# ---------------------------------------------------------------------------
# T13：复核
# ---------------------------------------------------------------------------


def test_pass_restores_active(gen_db, cfg):
    """T13：复核通过 → 回到 active，退出队列，恢复全局可用。"""
    question_id = _question(gen_db, "gen-pass")
    _answer(gen_db, question_id, right=0, wrong=10)
    monitor.scan(gen_db, cfg, LATER)

    outcome = monitor.review(gen_db, question_id, "passed", EVEN_LATER)
    assert outcome["status"] == "active"
    row = _status(gen_db, question_id)
    assert row["status"] == "active"
    assert row["suspended_at"] is None and row["reviewed_at"] == EVEN_LATER
    assert row["review_result"] == "passed"
    assert monitor.pending_review(gen_db) == []
    assert question_id in {item["key"] for item in store.generated_pool(
        gen_db, NODE, ["理解意义"])}


def test_reject_is_permanent(gen_db, cfg):
    """T13：判 rejected 之后永久下架，再想"恢复"直接报错，也不再出现在池子里。"""
    question_id = _question(gen_db, "gen-reject")
    _answer(gen_db, question_id, right=0, wrong=10)
    monitor.scan(gen_db, cfg, LATER)

    assert monitor.review(gen_db, question_id, "rejected", EVEN_LATER)["status"] == "rejected"
    row = _status(gen_db, question_id)
    assert row["status"] == "rejected" and row["review_result"] == "rejected"

    try:
        monitor.review(gen_db, question_id, "passed", EVEN_LATER)
    except ValueError as exc:
        assert "permanent" in str(exc)
    else:                                          # pragma: no cover - 走到这里就是回归
        raise AssertionError("rejected question was restored")

    assert _status(gen_db, question_id)["status"] == "rejected"
    assert question_id not in {item["key"] for item in store.generated_pool(
        gen_db, NODE, ["理解意义"])}


def test_only_suspended_can_be_reviewed(gen_db, cfg):
    """复核入口不认未挂起的题：否则正常题会被一次误操作打进 rejected。"""
    question_id = _question(gen_db, "gen-active")
    try:
        monitor.review(gen_db, question_id, "rejected", LATER)
    except ValueError as exc:
        assert "suspended" in str(exc)
    else:                                          # pragma: no cover
        raise AssertionError("active question was reviewed")
    assert _status(gen_db, question_id)["status"] == "active"


def test_rejected_stem_still_blocks_regeneration(gen_db, cfg):
    """R2 的后半句：rejected 的题干仍留在去重语料里——同一道错题不许被再生成一次。

    "永久下架"只解决"别再被做到"，不解决"别再被造出来"。后者靠第三关，所以 rejected 也必须
    参与比对。
    """
    question_id = _question(gen_db, "gen-bad")
    stem = str(gen_db.scalar(
        "SELECT stem FROM generated_question WHERE question_id = ?", (question_id,)))
    _answer(gen_db, question_id, right=0, wrong=10)
    monitor.scan(gen_db, cfg, LATER)
    monitor.review(gen_db, question_id, "rejected", EVEN_LATER)

    corpus = store.node_corpus(gen_db, NODE)
    assert question_id in {key for key, _ in corpus}
    hit = validator.find_duplicate(stem, corpus, threshold=0.7, n=3)
    assert hit is not None and hit[0] == question_id


def test_passed_question_does_not_bounce_back_on_the_next_scan(gen_db, cfg):
    """复核通过之后，下一次扫描不能因为"它还是 0% 正确率"再把它挂起。

    2026-11-26 的 MySQL 演练里出现过这个死循环：人工刚放行，6 小时后的扫描又挂起，
    复核队列里永远是同一道题。时间从 reviewed_at 重新起算才对。
    """
    question_id = _question(gen_db, "gen-bounce")
    for index in range(11):
        store.record_attempt(gen_db, attempt_id=f"01ATTEMPTB{index:015d}", question_id=question_id,
                             device_id=DEVICE, chosen="错", is_correct=False, now_iso=T0)
    assert [row["question_id"] for row in monitor.scan(gen_db, cfg, T0)] == [question_id]

    monitor.review(gen_db, question_id, "passed", LATER)
    assert monitor.scan(gen_db, cfg, LATER) == []                  # 不反弹
    assert int(gen_db.scalar("SELECT usage_count FROM generated_question WHERE question_id = ?",
                             (question_id,))) == 0                 # 统计时钟重置

    # 新证据仍然算数：放行之后再做错 10 次，还会被挂起——复核不是一次性豁免。
    for index in range(11):
        store.record_attempt(gen_db, attempt_id=f"01ATTEMPTN{index:015d}", question_id=question_id,
                             device_id=DEVICE, chosen="错", is_correct=False, now_iso="2026-11-24 10:00:00")
    assert [row["question_id"] for row in monitor.scan(gen_db, cfg, "2026-11-24 10:01:00")] == [
        question_id]
