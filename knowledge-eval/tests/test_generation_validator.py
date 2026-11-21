"""T4 / T5 / T6 / T6b：三道校验关各自的判定。

方法 A 的边界在这里被明确钉住：数学只在题干恰好一个算式时验算，英语只认"用所给词的适当形式
填空"。这两种情况之外的题走方法 B（LLM 二次求解），并在 `verify_flags` 里留 `llm_only` 标记。
"""

from __future__ import annotations

from scripts.generation import validator


def _math(stem: str, answer: str) -> dict:
    return {"ability_tag": "执行计算", "difficulty": 2, "question_type": "填空题",
            "stem": stem, "options": None, "correct_answer": answer}


# ---------------------------------------------------------------------------
# 第一关
# ---------------------------------------------------------------------------


def test_t4_wrong_answer_is_rejected_by_rule():
    """T4：题干 3 × 4，答案写 13 —— 规则验算当场抓住，不必花第二次调用。"""
    verdict = validator.check_answer(_math("3 × 4 等于多少？", "13"), subject_name="数学")
    assert verdict["passed"] is False
    assert verdict["method"] == "rule"
    assert verdict["reason"] == "answer_conflict"


def test_rule_check_accepts_equivalent_forms():
    """3/4 与 0.75 是同一个答案——判分口径与 grade.py 一致，用有理数比较。"""
    assert validator.check_answer(_math("3 ÷ 4 等于多少？", "0.75"),
                                  subject_name="数学")["passed"] is True
    assert validator.check_answer(_math("3 ÷ 4 等于多少？", "3/4"),
                                  subject_name="数学")["passed"] is True


def test_llm_only_path_is_flagged():
    """题干里没有可解析算式时走方法 B；通过时要打 llm_only，供事后比较两类题的实测正确率。"""
    item = _math("一盒糖吃掉三分之一后还剩八颗，原来有多少颗？", "12")
    verdict = validator.check_answer(item, subject_name="数学",
                                     llm_solve=lambda payload: "12")
    assert verdict["passed"] is True
    assert verdict["method"] == "llm" and verdict["llm_only"] is True


def test_llm_second_opinion_disagreement_blocks():
    item = _math("一盒糖吃掉三分之一后还剩八颗，原来有多少颗？", "12")
    verdict = validator.check_answer(item, subject_name="数学",
                                     llm_solve=lambda payload: "9")
    assert verdict["passed"] is False
    assert verdict["reason"] == "answer_conflict"


def test_english_word_form_rule():
    """英语方法 A：答案必须是括号里那个词的合法变形，"goed" 这种当场拦下。"""
    stem = "用所给词的适当形式填空：He ___（go）to school by bus yesterday."
    good = {"ability_tag": "语言运用", "difficulty": 2, "question_type": "填空题",
            "stem": stem, "options": None, "correct_answer": "went"}
    bad = dict(good, correct_answer="goed")
    assert validator.check_answer(good, subject_name="英语")["passed"] is True
    assert validator.check_answer(bad, subject_name="英语")["passed"] is False


def test_unverifiable_answer_without_llm_is_not_released():
    """没有方法 A 也没有方法 B 时不能放行：宁可不发题，也不发一道没人验过的题。"""
    verdict = validator.check_answer(_math("想一想，答案是多少？", "7"), subject_name="数学")
    assert verdict["passed"] is False
    assert verdict["reason"] == "answer_unverified"


# ---------------------------------------------------------------------------
# 第二关
# ---------------------------------------------------------------------------


def test_t5_medium_claim_with_short_single_step_stem_is_rejected(cfg):
    """T5：声称"中"但题干 30 字、单步可解 —— 难度标注错误，不通过。"""
    item = {"ability_tag": "理解意义", "difficulty": "中", "question_type": "填空题",
            "stem": "请算一算下面这个数的结果。", "options": None, "correct_answer": "3"}
    verdict = validator.difficulty_verdict(item, cfg)
    assert verdict["passed"] is False
    assert verdict["reason"] == "difficulty_mismatch"
    assert verdict["hits"] < 2


def test_difficulty_rules_accept_well_formed_items(cfg):
    """三个难度档都要有能通过的样本，否则阈值就成了"一律拒绝"。"""
    easy = {"difficulty": "易", "stem": "3 加 4 等于多少？"}
    medium = {"difficulty": "中",
              "stem": "小明先数出盒子里一共有十二支铅笔，再按每盒三支分给同组的四个同学，"
                      "问这样安排是否合理，请说明你的理由和依据。"}
    hard = {"difficulty": "难",
            "stem": "先读材料：某班要在长十二米、宽八米的教室里布置展板，第一步量出墙面的长度，"
                    "第二步按每块展板一米二计算，第三步比较两种排法哪种更省材料。注意两种排法的"
                    "展板数量相同但边角余料不同，请判断哪一种更合适，并说明两种做法的区别。"
                    "材料一与材料二的不同在于墙面是否留门，需要综合判断。"}
    for item in (easy, medium, hard):
        assert validator.difficulty_verdict(item, cfg)["passed"] is True, item["difficulty"]


def test_invalid_difficulty_label_is_blocked(cfg):
    """负样本：难度不在 {易,中,难} —— 校验层拦截，而不是猜一个。"""
    verdict = validator.difficulty_verdict({"difficulty": "中等", "stem": "题干"}, cfg)
    assert verdict["passed"] is False and verdict["reason"] == "difficulty_invalid"


# ---------------------------------------------------------------------------
# 第三关
# ---------------------------------------------------------------------------


def test_t6_similar_questions_are_caught():
    """T6：换一个主语、其余照抄，3-gram 相似度远超 0.7。"""
    first = "小明先数出盒子里一共有十二支铅笔，再按每盒三支分给同组的四个同学，问这样安排是否合理。"
    second = "小红先数出盒子里一共有十二支铅笔，再按每盒三支分给同组的四个同学，问这样安排是否合理。"
    score = validator.similarity(first, second)
    assert score >= 0.7
    hit = validator.find_duplicate(second, [("q1", first)], threshold=0.7)
    assert hit is not None and hit[0] == "q1"


def test_different_questions_are_not_caught():
    """反方向也要成立：不相干的题不能被误判为重复，否则生成永远过不了第三关。"""
    first = "小明先数出盒子里一共有十二支铅笔，再按每盒三支分给同组的四个同学。"
    second = "奶奶包饺子时先拌好肉馅并尝咸淡，再捏出均匀的褶皱，最后摆满盖帘。"
    assert validator.similarity(first, second) < 0.2
    assert validator.find_duplicate(second, [("q1", first)], threshold=0.7) is None


def test_similarity_is_deterministic():
    """V3：同一对题干两次计算必须相同。"""
    a, b = "小红折纸鹤先裁成方块", "小红折纸鹤先折成三角"
    assert validator.similarity(a, b) == validator.similarity(a, b)
    assert 0.0 <= validator.similarity(a, b) <= 1.0


def test_parse_items_tolerates_code_fences():
    raw = '```json\n[{"stem": "题一"}]\n```'
    items, problems = validator.parse_items(raw)
    assert items == [{"stem": "题一"}] and problems == []


def test_parse_items_reports_broken_output_without_crashing():
    items, problems = validator.parse_items("抱歉，我无法完成")
    assert items == [] and problems == ["output_not_json"]
