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


def test_latex_is_rewritten_into_the_bank_style():
    """真调发现的：模型会给 `\\frac{3}{8}`，而题库 1917 道题全写 `3/8`，电视端也没有渲染器。"""
    assert validator.plain_math(r"\frac{3}{8} × 4 表示 4 个 \frac{3}{8} 相加") == "3/8 × 4 表示 4 个 3/8 相加"
    assert validator.plain_math(r"计算：\dfrac{5}{12} \times 3") == "计算：5/12 × 3"
    assert validator.plain_math(r"$\frac{15}{12}$ 约分") == "15/12 约分"
    assert validator.plain_math(r"\frac{a+1}{b}") == "(a+1)/b"


def test_plain_text_stays_untouched():
    """题库写法本来就没有反斜杠，别把正常题干改坏。"""
    normal = "3/8 × 4 表示 4 个 3/8 相加，结果是（  ）。"
    assert validator.plain_math(normal) == normal
    assert validator.plain_math("") == ""


def test_untranslatable_latex_command_is_flagged():
    """`\\alpha` 这类翻不掉的命令留着就是给孩子看反斜杠，宁可判不合格。"""
    assert validator.has_latex(r"角 \alpha 的度数") is True
    assert validator.has_latex("角 A 的度数") is False
    assert validator.has_latex(validator.plain_math(r"\frac{3}{8}")) is False


def test_letter_and_option_text_are_recognised_as_the_same_answer():
    """真调发现的坑：题目答案写选项原文，方法 B 只回一个 `A`，五道题四道被误判冲突。"""
    item = {"stem": "下面哪个说法是正确的？", "correct_answer": "先算分子再约分",
            "options": ["先算分子再约分", "先算分母", "两者都行"]}
    verdict = validator.check_answer(item, subject_name="数学", llm_solve=lambda _: "A")
    assert verdict["passed"] is True
    assert verdict["method"] == "llm" and verdict["llm_only"] is True


def test_option_text_on_the_other_side_also_matches():
    """反向同样要成立：题目答案存字母，二次求解回原文。"""
    item = {"stem": "这句话对不对？", "correct_answer": "A", "options": ["正确", "错误"]}
    assert validator.check_answer(item, subject_name="数学",
                                  llm_solve=lambda _: "正确")["passed"] is True


def test_a_real_conflict_survives_the_alignment():
    """归一化不能变成"怎么都算对"：答错仍然要判冲突。"""
    item = {"stem": "这句话对不对？", "correct_answer": "正确", "options": ["正确", "错误"]}
    verdict = validator.check_answer(item, subject_name="数学", llm_solve=lambda _: "B")
    assert verdict["passed"] is False and verdict["reason"] == "answer_conflict"
    assert validator.align_answer("B", ["正确", "错误"]) == "错误"


def test_judgement_words_and_ticks_are_the_same_answer():
    """判断题：题目存 `正确`，方法 B 回 `√`——这仍然是同一句话。"""
    item = {"stem": "这句话对不对？", "correct_answer": "正确", "options": ["正确", "错误"]}
    assert validator.check_answer(item, subject_name="数学",
                                  llm_solve=lambda _: "√")["passed"] is True
    assert validator.canonical_answer("对") == "正确"
    assert validator.canonical_answer("×") == "错误"
    assert validator.canonical_answer("13/3") == "13/3"


def test_a_fraction_literal_is_not_read_as_division():
    """`3/8` 是分数。真调里"边长 3/8 米的周长"被当成 3÷8，把正确答案 3/2 判成了冲突。"""
    assert validator.check_math("一个正方形的边长是 3/8 米，它的周长是多少米？", "3/2") is None
    verdict = validator.check_math("计算 3/8 × 4", "3/2")
    assert verdict is not None and verdict["passed"] is True
    wrong = validator.check_math("计算 3/8 × 4", "3/8")
    assert wrong is not None and wrong["passed"] is False


def test_equivalent_values_are_the_same_answer():
    """真调里题目写 8/3、二次求解答 24/9。数学上相等，字符串不等。"""
    assert validator.answer_matches("8/3", "24/9") is True
    assert validator.answer_matches("3/2", "1.5") is True
    assert validator.answer_matches("3/2", "3/8") is False
    assert validator.answer_matches("4 个 3/7 相加", "4个3/7相加") is True


def test_parse_items_accepts_the_object_shape_we_now_ask_for():
    """接口开着 json_object，prompt 却要"裸数组"——真调里模型就吐出 {"type":"json_object","content":[]}，
    一道题都解析不出来。现在统一要 {"questions": [...]}，三种形状都得认。"""
    assert validator.parse_items('{"questions": [{"stem": "题一"}]}') == ([{"stem": "题一"}], [])
    assert validator.parse_items('{"items": [{"stem": "题二"}]}')[0] == [{"stem": "题二"}]
    # 键名不对但只有一个列表值时也认——别因为包装层不对就把整批扔掉
    assert validator.parse_items('{"type": "json_object", "content": [{"stem": "题三"}]}')[0] == [
        {"stem": "题三"}]


def test_empty_batch_is_reported_not_silently_swallowed():
    """一道都没给时说清楚：否则任务只剩一句 "failed"，运维看不出是模型没给还是全被校验打回。"""
    assert validator.parse_items('{"questions": []}') == ([], ["empty_batch"])
    assert validator.parse_items("[]") == ([], ["empty_batch"])
