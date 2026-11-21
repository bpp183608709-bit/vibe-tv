"""三道校验关，依次执行：答案自校验 → 难度初筛 → 题干相似度去重。

三个函数都是纯函数，不碰数据库、不看时钟。Worker 负责取比对语料，这里只做判断——这样
"为什么这道题被拒"可以离线重放，写测试也不需要造库。

关于方法 A 的边界（如实记录）：
  * 数学：只有当题干里恰好出现一个可解析的算式时才验算。题干是"一个数的 3/4 是 12，求这个数"
    这种就落到方法 B，硬猜算式比不猜更危险。
  * 英语：只处理"用所给词的适当形式填空"，用词形规则表判定答案是否为该词的一种合法变形。
  * 其余一律方法 B（LLM 二次求解），并记 `llm_only` 标记，供事后比较两类题的实测正确率。
"""

from __future__ import annotations

import re
from fractions import Fraction

#: 3-gram 用：去掉标点与空白，只留实义字符，否则"（ ）"这类符号会稀释相似度。
_PUNCT = re.compile(r"[\s，。、；：？！“”‘’（）()【】《》,.;:?!\"'\-—_]+")

_STEP_MARKERS = ("先", "再", "然后", "最后", "分别", "接着", "第一步", "第二步")
_MULTI = re.compile(r"（\s*1\s*）|\(\s*1\s*\)|分别|各|以下两|下面两")
_DISTRACTOR = re.compile(r"但|注意|不属于|不正确|错误|不一定|例外|除了")
_CONFUSABLE = re.compile(r"区别|相比|最接近|容易混|相近|与.{0,6}不同")
_NUMBER = re.compile(r"\d+(?:\.\d+)?(?:/\d+)?")


# ---------------------------------------------------------------------------
# 文本相似度（V3：确定性）
# ---------------------------------------------------------------------------


def normalise_text(text: str) -> str:
    return _PUNCT.sub("", str(text or "")).lower()


def ngrams(text: str, n: int = 3) -> set[str]:
    clean = normalise_text(text)
    if len(clean) <= n:
        return {clean} if clean else set()
    return {clean[index:index + n] for index in range(len(clean) - n + 1)}


def similarity(left: str, right: str, n: int = 3) -> float:
    """Jaccard：|交集| / |并集|。同一对题干算两次必须得到同一个数。"""
    a, b = ngrams(left, n), ngrams(right, n)
    if not a or not b:
        return 0.0
    union = a | b
    return len(a & b) / len(union)


def find_duplicate(stem: str, corpus: list[tuple[str, str]], *, threshold: float,
                   n: int = 3, ignore_key: str | None = None) -> tuple[str, float] | None:
    """返回 (撞上的键, 相似度)。corpus 是 (key, stem)，key 用来在报错里说清撞了谁。"""
    best: tuple[str, float] | None = None
    for key, other in corpus:
        if ignore_key is not None and key == ignore_key:
            continue
        score = similarity(stem, other, n)
        if score >= threshold and (best is None or score > best[1]):
            best = (key, score)
    return best


# ---------------------------------------------------------------------------
# 第一关：答案自校验
# ---------------------------------------------------------------------------

_EXPR = re.compile(
    r"(\d+(?:\.\d+)?(?:/\d+)?)\s*([+\-×÷*/])\s*(\d+(?:\.\d+)?(?:/\d+)?)"
)
_PAREN = re.compile(r"（\s*([A-Za-z][A-Za-z' ]{1,20})\s*）|\(\s*([A-Za-z][A-Za-z' ]{1,20})\s*\)")

#: 常见不规则变化。只收六年级会出现的那一批；表外的词仍走后缀规则，不会因此误杀。
_IRREGULAR = {
    "go": {"went", "gone", "goes", "going"},
    "have": {"had", "has", "having"},
    "do": {"did", "done", "does", "doing"},
    "be": {"is", "am", "are", "was", "were", "been", "being"},
    "buy": {"bought"}, "bring": {"brought"}, "think": {"thought"}, "teach": {"taught"},
    "catch": {"caught"}, "see": {"saw", "seen"}, "eat": {"ate", "eaten"},
    "take": {"took", "taken"}, "make": {"made"}, "come": {"came"}, "run": {"ran"},
    "swim": {"swam", "swum"}, "write": {"wrote", "written"}, "read": {"read"},
    "good": {"better", "best"}, "bad": {"worse", "worst"}, "many": {"more", "most"},
    "much": {"more", "most"}, "child": {"children"}, "foot": {"feet"}, "tooth": {"teeth"},
    "man": {"men"}, "woman": {"women"}, "mouse": {"mice"},
}


def _to_fraction(text: str) -> Fraction | None:
    raw = str(text or "").strip().replace(" ", "")
    if not raw:
        return None
    try:
        if raw.endswith("%"):
            return Fraction(raw[:-1]) / 100
        return Fraction(raw)
    except (ValueError, ZeroDivisionError):
        return None


def _evaluate(left: str, operator: str, right: str) -> Fraction | None:
    a, b = _to_fraction(left), _to_fraction(right)
    if a is None or b is None:
        return None
    try:
        if operator == "+":
            return a + b
        if operator == "-":
            return a - b
        if operator in ("×", "*"):
            return a * b
        if b == 0:
            return None
        return a / b
    except ZeroDivisionError:
        return None


def check_math(stem: str, answer: str) -> dict | None:
    """题干里恰好一个算式时验算；否则返回 None 表示"方法 A 不适用"（转方法 B）。"""
    matches = _EXPR.findall(str(stem or ""))
    if len(matches) != 1:
        return None
    left, operator, right = matches[0]
    expected = _evaluate(left, operator, right)
    actual = _to_fraction(answer)
    if expected is None or actual is None:
        return None
    if operator == "÷" and "/" in right:
        return None            # 连分数层的除法，算式解析不可靠，交给方法 B
    return {"passed": expected == actual, "expected": str(expected), "method": "rule",
            "reason": None if expected == actual else "answer_conflict"}


def _english_forms(base: str) -> set[str]:
    word = base.lower()
    if word in _IRREGULAR:
        # 不规则词只认表里的形式：否则 "goed" 会因为"加 ed"这条规则被放行，
        # 而那正是英语方法 A 最该抓住的一类错误。
        return {word, word + "s", word + "ing"} | set(_IRREGULAR[word])
    forms = {word, word + "s", word + "es", word + "ed", word + "ing", word + "er", word + "est"}
    if word.endswith("e"):
        forms |= {word + "d", word[:-1] + "ing"}
    if word.endswith("y") and len(word) > 2:
        forms |= {word[:-1] + "ies", word[:-1] + "ied", word[:-1] + "ier", word[:-1] + "iest"}
    if len(word) > 2 and word[-1] not in "aeiou" and word[-2] in "aeiou" and word[-3] not in "aeiou":
        forms |= {word + word[-1] + "ed", word + word[-1] + "ing",
                  word + word[-1] + "er", word + word[-1] + "est"}
    return forms


def check_english(stem: str, answer: str) -> dict | None:
    """只认"用所给词的适当形式填空"：答案必须是括号里那个词的一种合法变形。"""
    match = _PAREN.search(str(stem or ""))
    if match is None:
        return None
    base = (match.group(1) or match.group(2) or "").strip().lower()
    if not base:
        return None
    candidate = str(answer or "").strip().lower()
    if not candidate or not re.fullmatch(r"[a-z' ]+", candidate):
        return None
    forms = _english_forms(base)
    return {"passed": candidate in forms, "expected": f"one of {sorted(forms)[:6]}…",
            "method": "rule", "reason": None if candidate in forms else "answer_conflict"}


def normalise_answer(text: str) -> str:
    return re.sub(r"[\s，。、；：？！,.?:;!\"'（）()]+", "", str(text or "")).lower()


def check_answer(item: dict, *, subject_name: str, llm_solve=None) -> dict:
    """V1：至少通过方法 A 或 B。A 通过直接放行；仅 B 通过要打 `llm_only`。"""
    stem = item.get("stem") or ""
    answer = str(item.get("correct_answer") or "")
    rule = None
    if subject_name == "数学":
        rule = check_math(stem, answer)
    elif subject_name == "英语":
        rule = check_english(stem, answer)
    if rule is not None:
        return {"passed": rule["passed"], "method": "rule",
                "reason": None if rule["passed"] else "answer_conflict",
                "expected": rule.get("expected"), "llm_only": False}

    if llm_solve is None:
        return {"passed": False, "method": "none", "reason": "answer_unverified",
                "expected": None, "llm_only": False}
    try:
        solved = llm_solve(item)
    except Exception as exc:  # noqa: BLE001 - 二次求解失败等同于校验未通过
        return {"passed": False, "method": "llm", "reason": f"api_error:{type(exc).__name__}",
                "expected": None, "llm_only": False}
    if solved is None:
        return {"passed": False, "method": "llm", "reason": "answer_unverified",
                "expected": None, "llm_only": False}
    same = normalise_answer(solved) == normalise_answer(answer)
    return {"passed": same, "method": "llm",
            "reason": None if same else "answer_conflict", "expected": str(solved)[:80],
            "llm_only": same}


# ---------------------------------------------------------------------------
# 第二关：难度初筛（V2：阈值来自 config）
# ---------------------------------------------------------------------------


def _metrics(stem: str) -> dict:
    text = str(stem or "")
    numbers = _NUMBER.findall(text)
    return {
        "length": len(text),
        "steps": sum(1 for marker in _STEP_MARKERS if marker in text),
        "multi": bool(_MULTI.search(text)),
        "distractor": bool(_DISTRACTOR.search(text)),
        "confusable": bool(_CONFUSABLE.search(text)),
        "numbers": len(numbers),
        "simple_numbers": all(
            len(part) <= 3 and "." not in part and "/" not in part for part in numbers
        ),
    }


def difficulty_verdict(item: dict, cfg) -> dict:
    """声称的难度与题干特征是否匹配。满足任意 N 条（默认 2）即通过。"""
    raw = item.get("difficulty")
    claimed = {"易": 1, "中": 2, "难": 3}.get(str(raw), raw)
    try:
        claimed = int(claimed)
    except (TypeError, ValueError):
        return {"passed": False, "reason": "difficulty_invalid", "metrics": {}, "hits": 0}
    if claimed not in (1, 2, 3):
        return {"passed": False, "reason": "difficulty_invalid", "metrics": {}, "hits": 0}

    metrics = _metrics(item.get("stem") or "")
    easy_max = int(cfg.get("validation.difficulty.easy_max_stem"))
    med_min = int(cfg.get("validation.difficulty.medium_min_stem"))
    med_max = int(cfg.get("validation.difficulty.medium_max_stem"))
    hard_min = int(cfg.get("validation.difficulty.hard_min_stem"))

    if claimed == 1:
        checks = [
            metrics["length"] <= easy_max,
            metrics["steps"] <= 1 and not metrics["multi"],
            not metrics["distractor"],
            metrics["simple_numbers"],
        ]
    elif claimed == 2:
        checks = [
            med_min <= metrics["length"] <= med_max,
            2 <= metrics["steps"] <= 3 or (metrics["steps"] >= 1 and metrics["multi"]),
            metrics["distractor"] or metrics["confusable"],
            not metrics["simple_numbers"],
        ]
    else:
        checks = [
            metrics["length"] >= hard_min or metrics["multi"],
            metrics["steps"] >= 3 or (metrics["steps"] >= 2 and metrics["multi"]),
            metrics["confusable"] or metrics["distractor"],
            metrics["numbers"] >= 2 and not metrics["simple_numbers"],
        ]

    hits = sum(1 for passed in checks if passed)
    needed = int(cfg.get("validation.min_rules_passed"))
    return {
        "passed": hits >= needed,
        "reason": None if hits >= needed else "difficulty_mismatch",
        "metrics": metrics,
        "hits": hits,
    }


# ---------------------------------------------------------------------------
# 合批
# ---------------------------------------------------------------------------


def parse_items(raw: str) -> tuple[list[dict], list[str]]:
    """把模型输出解析成题目列表。接受 ```json 包裹；坏条目单独记，不让整批作废。"""
    import json

    text = str(raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"```\s*$", "", text).strip()
    try:
        payload = json.loads(text)
    except ValueError:
        return [], ["output_not_json"]
    if isinstance(payload, dict):
        payload = payload.get("questions") or payload.get("items") or []
    if not isinstance(payload, list):
        return [], ["output_not_array"]
    items, problems = [], []
    for index, item in enumerate(payload):
        if not isinstance(item, dict):
            problems.append(f"item[{index}]:not_object")
            continue
        items.append(item)
    return items, problems
