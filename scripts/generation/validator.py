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


#: `\frac{3}{8}` / `\dfrac` / `\tfrac`，分子分母取最内层花括号内容（不处理深层嵌套，够用）。
_LATEX_FRAC = re.compile(r"\\(?:d|t)?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}")
_LATEX_CMD = re.compile(r"\\[A-Za-z]+")
_LATEX_SYMBOL = {
    "\\times": "×", "\\div": "÷", "\\cdot": "·", "\\pm": "±",
    "\\leq": "≤", "\\le": "≤", "\\geq": "≥", "\\ge": "≥", "\\neq": "≠", "\\ne": "≠",
    "\\pi": "π", "\\angle": "∠", "\\triangle": "△", "\\%": "%",
}


def _frac(numerator: str, denominator: str) -> str:
    def wrap(part: str) -> str:
        part = part.strip()
        return f"({part})" if any(sign in part[1:] for sign in "+-") else part

    return f"{wrap(numerator)}/{wrap(denominator)}"


def plain_math(text: str) -> str:
    """把模型爱写的 LaTeX 变成题库的写法：`\\frac{3}{8}` → `3/8`。

    预置题库 1917 道题里没有一个 `\\frac`（全部写作 `3/8`），电视端也没有公式渲染器。模型一旦
    写 LaTeX，孩子看到的就是反斜杠原文——所以这里在入库前做一次确定性替换，而不是指望 prompt。
    """
    raw = str(text or "")
    if not raw or ("\\" not in raw and "$" not in raw):
        return raw
    out = raw
    for _ in range(3):                      # 允许 `\frac{\frac{1}{2}}{3}` 这种浅嵌套
        replaced = _LATEX_FRAC.sub(lambda match: _frac(match.group(1), match.group(2)), out)
        if replaced == out:
            break
        out = replaced
    for command, symbol in _LATEX_SYMBOL.items():
        out = out.replace(command, symbol)
    out = re.sub(r"\\[()\[\]]", "", out)    # \( \) \[ \]
    out = re.sub(r"\\[,;:! ]", " ", out)    # 排版用的细空格
    out = out.replace("\\\\", " ")
    out = out.replace("$", "")
    return out.strip()


def has_latex(text: str) -> bool:
    """还剩下 `\\alpha` 这类没被翻掉的命令，说明模型写了我们翻不动的东西。"""
    return bool(_LATEX_CMD.search(str(text or "")))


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
#: 填空题的作答位：连续三个以上下划线。
BLANK = re.compile(r"_{3,}")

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


def _expressions(stem: str) -> list[tuple[str, str, str]]:
    """题干里真正的算式。

    `3/8` 是分数，不是"3 除以 8"。正则会在找不到运算符时退化成把 `/` 当除号（真调里一道
    "边长 3/8 米的周长"就被当成 3÷8 验算，算出 3/8，把正确答案 3/2 判成冲突）。所以
    「除号两侧紧贴数字」的那种匹配一律不算算式。
    """
    found: list[tuple[str, str, str]] = []
    for match in _EXPR.finditer(str(stem or "")):
        left, operator, right = match.group(1), match.group(2), match.group(3)
        if operator == "/" and match.group(0) == f"{left}/{right}":
            continue
        found.append((left, operator, right))
    return found


def check_math(stem: str, answer: str) -> dict | None:
    """题干里恰好一个算式时验算；否则返回 None 表示"方法 A 不适用"（转方法 B）。"""
    matches = _expressions(stem)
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


_LETTER_ANSWER = re.compile(r"^(?:选项)?\s*([A-Ha-h])\s*(?:[.、:：)）].*)?$")
_LABELS = "ABCDEFGH"


def align_answer(value: str, options: list | None) -> str:
    """把 `A` 和选项原文摆到同一个坐标系里。

    2026-11-26 真调发现的坑：模型出选择题时 `correct_answer` 写选项原文，而方法 B 二次求解只
    回一个 `A`。两边都对，字符串却不相等——五道题里四道被判 `answer_conflict`，一次消除都凑不齐。
    """
    text = str(value or "").strip()
    match = _LETTER_ANSWER.match(text)
    if match and options:
        index = _LABELS.index(match.group(1).upper())
        if 0 <= index < len(options):
            return str(options[index])
    return text


#: 判断题的同一个答案有很多写法。真调里模型回 `√`，题目存 `正确`，字符串一比就"冲突"。
_JUDGE = {
    "正确": "正确", "对": "正确", "是": "正确", "√": "正确", "✓": "正确",
    "t": "正确", "true": "正确", "yes": "正确",
    "错误": "错误", "错": "错误", "否": "错误", "×": "错误", "✗": "错误",
    "f": "错误", "false": "错误", "no": "错误",
}


def canonical_answer(value: str) -> str:
    """把 `√ / 对 / T` 统一成 `正确`，`× / 错 / F` 统一成 `错误`；别的原样返回。"""
    text = normalise_answer(value)
    return _JUDGE.get(text, str(value or "").strip())


def answer_matches(left: str, right: str, options: list | None = None) -> bool:
    """两个答案是不是同一个：字母与选项原文等价，`正确` 与 `√` 等价，`8/3` 与 `24/9` 等价。"""
    raw_left = align_answer(canonical_answer(left), options)
    raw_right = align_answer(canonical_answer(right), options)
    if normalise_answer(raw_left) == normalise_answer(raw_right):
        return True
    # 数值等价：真调里题目写 8/3、二次求解答 24/9，字符串一比就"冲突"，可它们是同一个数。
    # 注意用未归一化的原文——normalise 会删掉小数点，1.5 会变成 15。
    left_value, right_value = _to_fraction(raw_left), _to_fraction(raw_right)
    return left_value is not None and right_value is not None and left_value == right_value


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
    options = item.get("options")
    same = answer_matches(answer, solved, options)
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
        body = payload.get("questions") or payload.get("items")
        if body is None:
            # 模型偶尔把 response_format 自己吐回来（真调里见过 {"type":"json_object","content":[]}）。
            # 只有一个列表值时就认它，别因为键名不对就整批作废。
            lists = [value for value in payload.values() if isinstance(value, list)]
            body = lists[0] if len(lists) == 1 else []
        payload = body
    if not isinstance(payload, list):
        return [], ["output_not_array"]
    if not payload:
        return [], ["empty_batch"]
    items, problems = [], []
    for index, item in enumerate(payload):
        if not isinstance(item, dict):
            problems.append(f"item[{index}]:not_object")
            continue
        items.append(item)
    return items, problems
