"""T7 / T9 / T10 与六个集成场景：Worker 的编排能力。

不碰网络：`FakeClient` 按顺序吐出预设的模型输出，异常也是"预设"的一种。第八节要求 CI 里
没有 `DEEPSEEK_API_KEY` 时跳过而不是失败——这里根本不构造真客户端，所以连跳过都不需要。

集成场景用**真实阈值**（相似度 0.7、难度初筛 2 条），造题模板故意让五道题的题干互不相似，
否则"全部通过"会被第三关拦掉，测试就变成在测去重而不是在测编排。
"""

from __future__ import annotations

import json
from datetime import datetime

from conftest import DEVICE, NODE, OTHER_DEVICE, T0, make_batch, make_item
from scripts.generation import prompt_builder, store, trigger
from scripts.generation import worker as worker_mod
from scripts.generation.deepseek import ApiError
from scripts.generation.worker import Worker

CLOCK = lambda: datetime(2026, 11, 22, 9, 0, 0)  # noqa: E731


class RecordingLogger:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def info(self, fmt, *args) -> None:
        self.lines.append(fmt % args)

    def warning(self, fmt, *args) -> None:
        self.lines.append(fmt % args)

    def exception(self, fmt, *args) -> None:
        self.lines.append(fmt % args)


def _make_task(gen_db, cfg, add_weakness, causes=("理解意义",)) -> str:
    add_weakness(causes=causes)
    outcome = trigger.check(gen_db, device_id=DEVICE, topic_id=1, now_iso=T0, config=cfg)
    assert outcome["action"] == "created", outcome
    return outcome["task_id"]


def _run(gen_db, cfg, client, *, logger=None, task_id=None) -> dict:
    worker = Worker(gen_db, cfg, client=client, clock=CLOCK, logger=logger or RecordingLogger())
    assert worker.run_once() is True
    if task_id is not None:
        return _task(gen_db, task_id)
    return gen_db.query_one(
        "SELECT * FROM generation_task ORDER BY created_at DESC LIMIT 1")


def _generated_count(db, task_id: str) -> int:
    return int(db.scalar("SELECT COUNT(*) FROM generated_question WHERE task_id = ?", (task_id,)))


def _task(db, task_id: str) -> dict:
    return db.query_one("SELECT * FROM generation_task WHERE task_id = ?", (task_id,))


def _wrong(item: dict) -> dict:
    """把一道题的正确答案改错，用来制造方法 B 的冲突。

    只改答案不够：`FakeClient` 默认"二次求解"会把题目自带的答案原样念回来，正好与错误答案
    一致，冲突就消失了。所以凡是用 `_wrong` 的用例都要显式给 `solved="A"`——那才是真实的
    "模型自己也算出 A，跟出题时的 Z 对不上"。
    """
    bad = dict(item)
    bad["correct_answer"] = "Z"
    return bad


# ---------------------------------------------------------------------------
# T9 / T10
# ---------------------------------------------------------------------------


def test_t9_state_machine_walks_pending_running_validating_done(gen_db, cfg, add_weakness,
                                                                fake_client):
    """T9：pending → running → validating → done，每一步都要留日志。"""
    task_id = _make_task(gen_db, cfg, add_weakness)
    logger = RecordingLogger()
    client = fake_client([make_batch(0)])
    _run(gen_db, cfg, client, logger=logger)
    states = [line.split("status=")[1].split()[0] for line in logger.lines if "task_state" in line]
    assert states == ["running", "validating", "done"]
    task = gen_db.query_one("SELECT * FROM generation_task WHERE task_id = ?", (task_id,))
    assert task["status"] == store.STATUS_DONE
    assert task["active_key"] is None            # 终态释放 G1 的唯一键


def test_t10_stale_running_is_requeued_once(gen_db, cfg):
    """T10：running 超过 5 分钟 → 回退 pending；第二次不再回退，避免死循环。"""
    store.create_task(gen_db, task_id="gen-stale", student_id=DEVICE, node_code=NODE,
                      weakness_id="01WEAKSTALE00000000000001", causes=["理解意义"],
                      need_count=5, need_medium=2, need_hard=1, exclude_ids=[], now_iso=T0)
    assert store.claim_task(gen_db, "gen-stale", "2026-11-22 09:00:00") is True
    reclaimed = store.mark_running_stale(gen_db, now_iso="2026-11-22 09:10:00",
                                         stale_seconds=300, max_reclaim=1)
    assert reclaimed == ["gen-stale"]
    row = gen_db.query_one("SELECT status, reclaims FROM generation_task WHERE task_id = 'gen-stale'")
    assert row["status"] == store.STATUS_PENDING and int(row["reclaims"]) == 1

    assert store.claim_task(gen_db, "gen-stale", "2026-11-22 09:11:00") is True
    again = store.mark_running_stale(gen_db, now_iso="2026-11-22 09:25:00",
                                     stale_seconds=300, max_reclaim=1)
    assert again == []                            # 只回退一次


# ---------------------------------------------------------------------------
# 集成 1–6
# ---------------------------------------------------------------------------


def test_integration_first_batch_all_pass(gen_db, cfg, add_weakness, fake_client):
    """场景 1：首批 5 道全过 → 立刻入库、status=active、任务 done。"""
    task_id = _make_task(gen_db, cfg, add_weakness)
    client = fake_client([make_batch(0)])
    task = _run(gen_db, cfg, client)
    assert task["status"] == store.STATUS_DONE
    assert _generated_count(gen_db, task_id) == 5
    rows = gen_db.query("SELECT status, source, verify_flags FROM generated_question")
    assert {row["status"] for row in rows} == {"active"}
    assert {row["source"] for row in rows} == {"generated"}
    flags = json.loads(rows[0]["verify_flags"])
    assert "method" in flags and "llm_only" in flags
    assert client.calls == 1


def test_integration_partial_then_retry(gen_db, cfg, add_weakness, fake_client):
    """场景 2：首批 3 过 2 错 → 3 道立即入库；重试 2 道全过 → 共 5 道。"""
    task_id = _make_task(gen_db, cfg, add_weakness)
    first = make_batch(0)                       # 2 中 1 难 2 易
    batch1 = first[:3] + [_wrong(item) for item in first[3:]]
    batch2 = make_batch(5, medium=2, hard=0, easy=0)
    client = fake_client([batch1, batch2], solved="A")
    task = _run(gen_db, cfg, client)
    assert task["status"] == store.STATUS_DONE
    assert _generated_count(gen_db, task_id) == 5
    assert client.calls == 2
    assert "answer_conflict" in str(task["error"])


def test_integration_three_bad_attempts_fall_back_to_review(gen_db, cfg, add_weakness,
                                                            add_questions, fake_client):
    """场景 3 / T7：三次都只过 2 道 → failed，降级用已做过的题，且只给当前学生。"""
    codes = add_questions([("理解意义", 2), ("理解意义", 3), ("理解意义", 1)])
    for index, code in enumerate(codes):
        question = gen_db.query_one("SELECT id FROM question WHERE code = ?", (code,))
        gen_db.execute(
            "INSERT INTO mastery_event (id, device_id, topic_id, question_id, ability_tag, kind,"
            " delta, score_after, is_correct, difficulty, weight_x10, counted, seq, ref_id, created_at)"
            " VALUES (?, ?, 1, ?, '理解意义', 'tv_wrong', 0, 0, 0, 2, 15, 1, ?, ?, ?)",
            (f"ev-fallback-{index}", DEVICE, question["id"], index + 1, f"S{index}", T0))

    task_id = _make_task(gen_db, cfg, add_weakness)
    first = make_batch(0)[:2]
    repeated = first + [_wrong(item) for item in make_batch(0)[2:]]
    client = fake_client([repeated, repeated, repeated], solved="A")
    task = _run(gen_db, cfg, client)

    assert task["status"] == store.STATUS_FAILED
    assert client.calls == 3                     # V5：三次封顶
    assert _generated_count(gen_db, task_id) == 2
    fallback = json.loads(task["fallback_questions"])
    assert fallback and all(item["source"] == "review" for item in fallback)
    assert all(not str(item["key"]).startswith("gen-") for item in fallback)
    # review 题不进全局题库：表里只有那 2 道通过的生成题
    assert int(gen_db.scalar("SELECT COUNT(*) FROM generated_question")) == 2


def test_integration_api_timeout_falls_back(gen_db, cfg, add_weakness, fake_client):
    """场景 4：API 超时 → 不重试，直接 failed + 兜底。"""
    task_id = _make_task(gen_db, cfg, add_weakness)
    client = fake_client([ApiError("api_timeout", "read timed out", retryable=False)])
    task = _run(gen_db, cfg, client)
    assert task["status"] == store.STATUS_FAILED
    assert "api_timeout" in str(task["error"])
    assert client.calls == 1


def test_integration_duplicate_forces_retry(gen_db, cfg, add_weakness, add_questions,
                                            fake_client):
    """场景 5：生成题与预置题相似度 ≥ 0.7 → 判重复，重试后通过。

    预置题直接借第一批的题干：它既过得了解析、也过得下难度初筛（题干就是同一段文字），
    必然在第三关被拦下。两道的难度设成"易"，这样它们虽然算可用题，却填不上中档缺口，
    任务必须重试一轮——如果设成中档，池子会被预置题凑满，用例就测不到重试了。
    """
    first = make_batch(0)
    codes = add_questions([("理解意义", 1), ("理解意义", 1)])
    for code, item in zip(codes, first[:2]):
        gen_db.execute("UPDATE question SET stem = ? WHERE code = ?", (item["stem"], code))

    _make_task(gen_db, cfg, add_weakness)
    client = fake_client([first, make_batch(5)], solved="A")
    task = _run(gen_db, cfg, client)
    assert task["status"] == store.STATUS_DONE
    assert "duplicate" in str(task["error"])
    assert client.calls == 2


def test_integration_second_student_reuses_generated_pool(gen_db, cfg, add_weakness,
                                                          fake_client):
    """场景 6 / G0：学生 A 生成 5 道后，学生 B 同节点同主因线不再生成。"""
    _make_task(gen_db, cfg, add_weakness)
    _run(gen_db, cfg, fake_client([make_batch(0)]))

    add_weakness(device=OTHER_DEVICE)
    outcome = trigger.check(gen_db, device_id=OTHER_DEVICE, topic_id=1, now_iso=T0, config=cfg)
    assert outcome["action"] == "sufficient"
    assert int(gen_db.scalar("SELECT COUNT(*) FROM generation_task")) == 1


def test_t6b_duplicate_check_spans_students(gen_db, cfg, add_weakness, fake_client):
    """T6b：去重语料是全局的，不是"每个学生一份"。

    A 生成过、后来被监控挂起的题，B 不能再生成一遍——挂起不等于删除，题干还留在库里的
    意义就是别再有人造同一道。这里把 A 的 5 道挂起，B 才会被允许建任务（G0 不拦），
    于是正好测到"跨学生比对"。
    """
    _make_task(gen_db, cfg, add_weakness)
    first = make_batch(0)
    _run(gen_db, cfg, fake_client([first]))
    gen_db.execute("UPDATE generated_question SET status = 'suspended'")

    add_weakness(device=OTHER_DEVICE)
    outcome = trigger.check(gen_db, device_id=OTHER_DEVICE, topic_id=1, now_iso=T0, config=cfg)
    assert outcome["action"] == "created", outcome
    second_id = outcome["task_id"]

    task = _run(gen_db, cfg, fake_client([first, make_batch(5)], solved="A"), task_id=second_id)
    assert task["status"] == store.STATUS_DONE
    assert "duplicate" in str(task["error"])
    # 前 5 道仍在库里（suspended），第二批才补上 5 道可用的
    assert int(gen_db.scalar(
        "SELECT COUNT(*) FROM generated_question WHERE task_id = ?", (second_id,))) == 5


def test_q1_stop_finishes_current_task_then_exits(gen_db, cfg, add_weakness, fake_client):
    """Q1：收到停止信号后，把手上的任务跑完，不再认领下一条，也不打断在途调用。

    两个学生的任务都在队列里；第一条开始处理后立刻请求停止。期望：第一条落到 done，
    第二条仍是 pending，且只调了一次模型。
    """
    _make_task(gen_db, cfg, add_weakness)
    add_weakness(device=OTHER_DEVICE)
    other = trigger.check(gen_db, device_id=OTHER_DEVICE, topic_id=1, now_iso=T0, config=cfg)
    assert other["action"] == "created", other
    assert int(gen_db.scalar("SELECT COUNT(*) FROM generation_task")) == 2

    client = fake_client([make_batch(0)])
    worker = Worker(gen_db, cfg, client=client, clock=CLOCK, logger=RecordingLogger())
    inner = client.complete

    def complete(prompt):
        worker.request_stop()          # 模拟 systemd 在调用途中发 SIGTERM
        return inner(prompt)

    client.complete = complete
    worker.run_forever()               # 没有第二个任务被认领，所以不会卡在轮询里

    assert client.calls == 1
    rows = gen_db.query("SELECT status FROM generation_task ORDER BY task_id")
    assert sorted(row["status"] for row in rows) == [store.STATUS_DONE, store.STATUS_PENDING]


# ---------------------------------------------------------------------------
# 负样本
# ---------------------------------------------------------------------------


def test_prompt_caps_exclude_summaries_at_fifteen(gen_db, cfg, add_weakness, add_questions,
                                                  fake_client):
    """负样本：已做过的题超过 15 道时，prompt 只注入最近 15 条。"""
    add_questions([("理解意义", 2) for _ in range(20)])
    codes = [row["code"] for row in gen_db.query("SELECT code FROM question ORDER BY code")]
    for index, code in enumerate(codes):
        question = gen_db.query_one("SELECT id FROM question WHERE code = ?", (code,))
        gen_db.execute(
            "INSERT INTO mastery_event (id, device_id, topic_id, question_id, ability_tag, kind,"
            " delta, score_after, is_correct, difficulty, weight_x10, counted, seq, ref_id, created_at)"
            " VALUES (?, ?, 1, ?, '理解意义', 'tv_right', 0, 0, 1, 2, 15, 1, ?, ?, ?)",
            (f"ev-many-{index}", DEVICE, question["id"], index + 1, f"S{index}", T0))

    task_id = _make_task(gen_db, cfg, add_weakness)
    worker = Worker(gen_db, cfg, client=fake_client([]), clock=CLOCK, logger=RecordingLogger())
    task = gen_db.query_one("SELECT * FROM generation_task WHERE task_id = ?", (task_id,))
    topic = store.topic_context(gen_db, 1)
    gap = trigger.gap_of([])
    prompt = worker._prompt(task, topic, ["理解意义"], gap, 5)
    excluded = [line for line in prompt.splitlines() if line.startswith("- 第") or "题的题干" in line]
    assert len(excluded) <= 15
    assert prompt.count("（中/理解意义）") <= 15


def test_prompt_caps_existing_summaries_at_fifteen(gen_db, cfg, add_weakness, fake_client):
    """负样本：题库里已有 20 道同线同难度的生成题时，prompt 只注入 15 条摘要。

    注入太多会挤掉主因线描述，而主因线才是"这道题该考什么"的唯一来源。
    """
    for index in range(20):
        store.insert_generated(
            gen_db, question_id=f"gen-crowd-{index:02d}", task_id="gen-old", node_code=NODE,
            ability_tag="理解意义", difficulty=2, question_type="choice",
            stem=f"已有生成题第{index}道：把一盒铅笔平均分给同学以后再数一遍余数",
            options=["甲", "乙"], correct_answer="A", explanation=None,
            verify_flags={"method": "llm"}, now_iso=T0,
        )

    task_id = _make_task(gen_db, cfg, add_weakness)
    worker = Worker(gen_db, cfg, client=fake_client([]), clock=CLOCK, logger=RecordingLogger())
    topic = store.topic_context(gen_db, 1)
    prompt = worker._prompt(_task(gen_db, task_id), topic, ["理解意义"], trigger.gap_of([]), 5)
    assert prompt.count("（中/理解意义）") == 15
    assert "把一盒铅笔平均分给同学" in prompt


def test_retry_prompt_carries_the_difficulty_anchor(gen_db, cfg, add_weakness, fake_client):
    """难度标注不通过率过半 → 第二次的 prompt 追加锚点校正，第一次不加。"""
    task_id = _make_task(gen_db, cfg, add_weakness)
    # 声称"中"却只有十几个字、单步：五道全被难度初筛拦下
    bad = [dict(make_item(0), stem=f"第{index}题：算一算等于多少。", difficulty="中")
           for index in range(5)]
    client = fake_client([bad, make_batch(0)], solved="A")
    task = _run(gen_db, cfg, client, task_id=task_id)

    assert task["status"] == store.STATUS_DONE
    assert client.calls == 2
    assert prompt_builder.ANCHOR_FIX not in client.prompts[0]
    assert prompt_builder.ANCHOR_FIX in client.prompts[1]


def test_prompt_too_long_degrades_instead_of_crashing(gen_db, cfg, add_weakness, fake_client):
    """P2 的另一面：8000 token 也装不下时，任务降级，Worker 不能把整个循环抛崩。"""
    cfg.data["api"]["prompt_token_limit"] = 600
    task_id = _make_task(gen_db, cfg, add_weakness)
    task = _run(gen_db, cfg, fake_client([]))
    assert task["task_id"] == task_id
    assert task["status"] == store.STATUS_FAILED
    assert "prompt_too_long" in str(task["error"])


def test_exclude_stems_are_clipped_to_the_configured_length(gen_db, cfg, add_weakness,
                                                           add_questions, fake_client):
    """注入 prompt 的题干按 `prompt.stem_summary_chars` 截断，不把 200 字的原题塞进去。"""
    long_stem = "小明把一盒糖分成若干份，先数出每份的颗数，再算总颗数，" * 4
    code = add_questions([("理解意义", 2)])[0]
    gen_db.execute("UPDATE question SET stem = ? WHERE code = ?", (long_stem, code))
    question = gen_db.query_one("SELECT id FROM question WHERE code = ?", (code,))
    gen_db.execute(
        "INSERT INTO mastery_event (id, device_id, topic_id, question_id, ability_tag, kind,"
        " delta, score_after, is_correct, difficulty, weight_x10, counted, seq, ref_id, created_at)"
        " VALUES ('ev-long', ?, 1, ?, '理解意义', 'tv_wrong', 0, 0, 0, 2, 15, 1, 1, 'S1', ?)",
        (DEVICE, question["id"], T0))

    task_id = _make_task(gen_db, cfg, add_weakness)
    worker = Worker(gen_db, cfg, client=fake_client([]), clock=CLOCK, logger=RecordingLogger())
    topic = store.topic_context(gen_db, 1)
    prompt = worker._prompt(_task(gen_db, task_id), topic, ["理解意义"], trigger.gap_of([]), 5)

    limit = int(cfg.get("prompt.stem_summary_chars"))
    clipped = long_stem[:limit] + "…"
    assert clipped in prompt
    assert long_stem not in prompt
    assert len(clipped) == limit + 1


def test_v4_duplicate_lookup_uses_the_node_status_index(gen_db):
    """V4：去重要比对"该节点下所有 active/suspended 的生成题"，这条查询必须走索引。

    题量涨到几千条之后全表扫描会把每次作答后的触发变成一次慢查询，所以这里直接看查询计划，
    而不是"代码里写了 WHERE"就算数。
    """
    plan = gen_db.query(
        "EXPLAIN QUERY PLAN SELECT question_id, stem FROM generated_question"
        " WHERE diagnostic_node_id = ?", (NODE,))
    detail = " ".join(str(row["detail"]) for row in plan)
    assert "idx_generated_node_status" in detail, detail


def test_invalid_difficulty_label_never_reaches_the_bank(gen_db, cfg, add_weakness, fake_client):
    """负样本：难度写成"中等"的题必须被拦下，不能靠猜入库。"""
    task_id = _make_task(gen_db, cfg, add_weakness)
    bad = [dict(item, difficulty="中等") for item in make_batch(0)]
    client = fake_client([bad, bad, bad])
    task = _run(gen_db, cfg, client)
    assert task["status"] == store.STATUS_FAILED
    assert "difficulty_invalid" in str(task["error"])
    assert _generated_count(gen_db, task_id) == 0


def test_unknown_ability_line_is_rejected(gen_db, cfg, add_weakness, fake_client):
    """生成题宣称的能力线不在主因线里 → 拒收，否则它会以错误的标签进池子。"""
    task_id = _make_task(gen_db, cfg, add_weakness)
    wrong_tag = [dict(item, ability_tag="综合表达") for item in make_batch(0)]
    client = fake_client([wrong_tag, wrong_tag, wrong_tag])
    task = _run(gen_db, cfg, client)
    assert task["status"] == store.STATUS_FAILED
    assert "ability_mismatch" in str(task["error"])
    assert _generated_count(gen_db, task_id) == 0


def test_latex_from_the_model_is_stored_as_plain_text(gen_db, cfg, add_weakness, fake_client):
    """2026-11-26 真调第一次看到 `\\frac{3}{8}`：题库 1917 道题全写 `3/8`，电视端不渲染公式。

    不指望 prompt 就能管住（同一天第二次真调又换了写法），所以在入库前做确定性替换。
    """
    _make_task(gen_db, cfg, add_weakness)
    batch = make_batch(0)
    batch[0] = dict(batch[0], stem=batch[0]["stem"] + r"，写成 \frac{3}{8} \times 4")
    task = _run(gen_db, cfg, fake_client([batch]))
    stems = [row["stem"] for row in gen_db.query(
        "SELECT stem FROM generated_question WHERE task_id = ?", (task["task_id"],))]
    assert stems, "一道都没入库"
    assert all("\\" not in stem for stem in stems)
    assert any("3/8 × 4" in stem for stem in stems)


def test_untranslatable_latex_command_does_not_reach_the_bank(gen_db, cfg, add_weakness,
                                                            fake_client):
    """`\\alpha` 这种翻不掉的命令留着就是给孩子看反斜杠，判不合格并重试。"""
    _make_task(gen_db, cfg, add_weakness)
    batch = make_batch(0)
    batch[0] = dict(batch[0], stem=batch[0]["stem"] + r"，求 \alpha 的度数")
    task = _run(gen_db, cfg, fake_client([batch, make_batch(5)]))
    assert "latex_residue" in str(task["error"])
    stored = [row["stem"] for row in gen_db.query("SELECT stem FROM generated_question")]
    assert all("\\alpha" not in stem for stem in stored)


def test_two_blank_question_is_rejected(gen_db, cfg, add_weakness, fake_client):
    """真调里出现过"先算再说明"的两空题：答案 `20/7；大`，二次求解答 `正确；20/7；大`。

    孩子端只有一个输入框，这种题判不了，所以按形状直接拦下，而不是指望二次求解对得上。
    """
    _make_task(gen_db, cfg, add_weakness)
    batch = make_batch(0)
    batch[0] = dict(batch[0], stem="请先算 4/7 × 5 = ____，再说明结果比 4/7 大还是小：____",
                    correct_answer="20/7；大")
    task = _run(gen_db, cfg, fake_client([batch, make_batch(5)]))
    assert "multi_blank_answer" in str(task["error"])


def test_one_call_asks_for_more_than_the_immediate_gap(gen_db, cfg, add_weakness, fake_client):
    """一次消除只要 5 道，但一次调用要 10 道：校验会打回一部分，多要的是余量。

    比"坏一道再调一次 API"便宜，也更少触碰周预算（200 道/周）。
    """
    _make_task(gen_db, cfg, add_weakness)
    client = fake_client([make_batch(0)])
    _run(gen_db, cfg, client)
    prompt = client.prompts[0]
    assert "生成 10 道题" in prompt
    # 缺口 2 中 1 难 2 易，多要一倍作余量，按 4:4:2 分给难/中/易 → 4 中 3 难 3 易
    assert "中难度 4 道" in prompt and "难难度 3 道" in prompt and "易难度 3 道" in prompt


def test_second_round_asks_less_because_the_gap_shrank(gen_db, cfg, add_weakness, fake_client):
    """第一批补上了一半，第二轮就不该再要 10 道——否则每周 200 道的预算几天就烧完。"""
    _make_task(gen_db, cfg, add_weakness)
    only_easy = make_batch(0, medium=0, hard=0, easy=2)   # 只补上两个易档位，还差 2 中 1 难
    client = fake_client([only_easy, make_batch(5)])
    _run(gen_db, cfg, client)
    assert "生成 10 道题" in client.prompts[0]
    # 第二轮只要缺口：2 中 1 难，位置缺口已经被这 3 道填满 → 3 道。余量只在第一轮给。
    assert "生成 3 道题" in client.prompts[1]


def test_stem_over_the_tv_limit_never_reaches_the_bank(gen_db, cfg, add_weakness, fake_client):
    """提示词管不住长度：模型为了凑"难"会堆情境。入库前按配置硬拦，150 字是电视屏的上限。"""
    _make_task(gen_db, cfg, add_weakness)
    batch = make_batch(0)
    batch[0] = dict(batch[0], stem=batch[0]["stem"] + "，" + "补充说明" * 40)
    task = _run(gen_db, cfg, fake_client([batch, make_batch(5)]))
    assert "stem_too_long" in str(task["error"])
    stored = [row["stem"] for row in gen_db.query("SELECT stem FROM generated_question")]
    assert all(len(stem) <= int(cfg.get("prompt.stem_max_chars")) for stem in stored)


def test_quota_counts_the_shortage_per_difficulty_not_in_total():
    """池子里 7 道却没有「难」：总数早就超过 5，但按总数算剩余量得 0。

    2026-11-26 的 MySQL 演练里就是这么连撞三次的——prompt 写「生成 0 道题」，模型老老实实回
    {"questions": []}，任务三次重试全空后 failed。缺口按档算才对。
    """
    gap = {"total": 7, "medium": 3, "hard": 0, "easy": 4}
    assert worker_mod._quota(gap, 5, 10, surplus=False) == (0, 1, 0)
    assert sum(worker_mod._quota(gap, 5, 10, surplus=True)) == 2


def test_first_batch_splits_the_headroom_by_difficulty():
    """全新节点：2 中 1 难 2 易 → 多要一倍，难/中/易 4:3:3，难档给最多——它最难凑。"""
    assert worker_mod._quota({"total": 0, "medium": 0, "hard": 0, "easy": 0}, 5, 10,
                             surplus=True) == (4, 3, 3)
