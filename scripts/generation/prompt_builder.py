"""Prompt 组装：纯函数，给定相同输入产出逐字节相同的 prompt（硬断言 P1）。

纯的意义不只是好测：Worker 重试时要把上一次已通过的题加进"已有题"摘要，如果这一步顺手读了
`datetime.now()` 或者数据库，两次重试的 prompt 就不再可比，事后想复现"为什么这批题被拒"会很难。

Token 预算（P2）：这里没有 DeepSeek 的分词器，也不引第三方 tokenizer，所以用一个**上界估算**：
CJK 每字 1.5 token（实际约 1.0–1.5），其余每 4 字符 1 token。估算偏保守——宁可提前截断，
也不要让请求真的超限被 API 拒绝。超出时按规格顺序截断：已做题摘要 → 已有题摘要 → 主因线描述。
"""

from __future__ import annotations

import math

#: 每条能力线的一句话说明。教研侧暂时没有单独的"能力线描述"字段，这里给的是口径说明，
#: 不是编造的具体知识点；未知标签回退成"围绕该节点的 X 类任务"，绝不静默留空。
LINE_HINTS = {
    "理解意义": "读懂概念、规则的含义与适用条件，能用自己的话说清为什么",
    "执行计算": "按法则准确完成运算或式子变形，步骤可验算",
    "情境应用": "把实际情境转成算式、判断或表达，识别题目给的条件",
    "辨析变式": "区分易混点，处理变式表述与非标准问法",
    "语言运用": "字词、句式、语法在具体语境中的正确使用",
    "阅读理解": "提取信息、概括内容、理解写法与情感",
    "辨析判断": "辨别正误、比较差异、判断表达效果",
    "综合表达": "组织语言完成书面或口头表达，条理清楚",
}

#: §3.2 学科差异化要求。
SUBJECT_RULES = {
    "数学": "数学题的数字要合理（分母不超过 20，小数不超过 2 位），计算步骤必须能验算。",
    "语文": "不得引用教材课文原文超过 20 字；阅读材料优先用公版短文或原创。",
    "英语": "词汇不超出该年级该版本的词汇表范围，语法点不超出该单元覆盖范围。",
}

OUTPUT_SPEC = """【输出格式】
输出一个 JSON 对象，只有一个键 questions，值是题目数组（不是裸数组——接口开了 json_object，
裸数组会被拒）：
{"questions": [{"ability_tag": "能力线名称", "difficulty": "易|中|难",
  "question_type": "选择题|填空题|判断题", "stem": "题干",
  "options": ["选项A", "选项B", "选项C", "选项D"] 或 null,
  "correct_answer": "正确答案", "explanation": "简短解析（50字以内）"}]}
questions 里放满要求的题量；一道都写不出来时也要返回 {"questions": []}，不要返回别的东西。"""

HARD_RULES = """【硬性要求】
1. 每题必须能自动判分（选择题、填空题、判断题），不出开放题
2. 答案必须唯一且可从题干或给定材料直接推出
3. 不得出现与"已做过的题"或"题库中已有题"中任一题相同或高度相似的情境、数字、表述
4. 语文/英语的阅读理解题，材料必须原创或来自公版文本，不得引用受版权保护的课文原文
5. 数学公式一律纯文本：分数写 3/8，乘号写 ×，除号写 ÷。禁止 LaTeX（\\frac、$ 定界符、
   \\times 之类）——题库 1917 道题没有一个用 LaTeX，电视端也不渲染公式，孩子只会看到反斜杠
6. 每题只留一个作答位置：填空题只有一个 ____，判断题只答"正确/错误"，不要"先算再说明"
   这类两空三问的题——孩子端只有一个输入框"""

DIFFICULTY_RULES = {
    "中": "需要 2—3 步推理或转换，含 1 个典型干扰，情境有轻度变式",
    "难": "多步综合，需要辨析易混淆点或逆向思考，情境新颖或信息需筛选",
    "易": "单步直接调用法则/事实，无干扰信息",
}

#: 上一轮难度标注与题干特征对不上的比例过半时追加。规格要求"触发重试并调整难度锚点"，
#: 这就是那句调整——把规则从"建议"改成"先定难度再写题干"的顺序要求。
ANCHOR_FIX = ("- 上一轮有超过一半的题，难度标注与题干特征不符。这一轮请先按下面的特征定难度，"
              "再动笔写题干：易 = 50 字以内、单步、无干扰；中 = 50—150 字、2—3 步、"
              "含 1 处干扰或变式；难 = 100 字以上或多小问、3 步以上、含易混淆点。")


class PromptTooLong(RuntimeError):
    """截断到极限仍超预算。宁可失败，也不发一个必然被 API 拒绝的请求。"""


def estimate_tokens(text: str) -> int:
    """上界估算：CJK 1.5 token/字，其余 0.25 token/字符。确定性，无分词器依赖。"""
    cjk = sum(1 for char in text if "\u4e00" <= char <= "\u9fff")
    other = len(text) - cjk
    return int(math.ceil(cjk * 1.5 + other / 4))


def _difficulty_word(code) -> str:
    return {1: "易", 2: "中", 3: "难"}.get(int(code or 2), "中")


def _cause_block(causes: list[str], node_name: str, *, with_hint: bool) -> str:
    lines = []
    for tag in causes:
        if with_hint:
            hint = LINE_HINTS.get(tag, f"围绕「{node_name}」的{tag}类任务")
            lines.append(f"- {tag}：{hint}")
        else:
            lines.append(f"- {tag}")
    return "\n".join(lines)


#: 难度初筛的默认字数档界（与 config/generation.yaml 的 validation.difficulty 同义）。
#: 写在 prompt 里的原因：只给"多步推理"这种形容，模型仍会把「难」题写成 90 字，然后被
#: `hard_min_stem=100` 打回——2026-11-26 演练里三次重试就是这么凑不出 1 道难档的。
DEFAULT_LIMITS = {"easy_max": 50, "medium_min": 50, "medium_max": 150, "hard_min": 100}


def _render(*, node_name: str, subject_name: str, description: str, causes: list[str],
            need_medium: int, need_hard: int, need_easy: int, exclude_lines: list[str],
            existing_lines: list[str], with_cause_hint: bool, anchor_fix: bool = False,
            stem_suggest_chars: int = 120, stem_max_chars: int = 150,
            limits: dict | None = None) -> str:
    limits = dict(DEFAULT_LIMITS if limits is None else limits)
    total = need_medium + need_hard + need_easy
    difficulty_block = [
        "【难度配比】（题干的字数范围是硬要求，超出会被判不合格）",
        f"- 中难度 {need_medium} 道：{DIFFICULTY_RULES['中']}；题干 "
        f"{limits['medium_min']}—{limits['medium_max']} 字",
        f"- 难难度 {need_hard} 道：{DIFFICULTY_RULES['难']}；题干 "
        f"{limits['hard_min']}—{stem_max_chars} 字",
        f"- 易难度 {need_easy} 道：{DIFFICULTY_RULES['易']}；题干 {limits['easy_max']} 字以内",
    ]
    if anchor_fix:
        difficulty_block.append(ANCHOR_FIX)
    parts = [
        f"你是小学{subject_name}命题老师。请为以下诊断节点生成 {total} 道题。",
        "",
        "【诊断节点】",
        f"名称：{node_name}",
        f"学科：{subject_name}",
        f"要求掌握的能力：{description}",
        "",
        "【主因线】（学生薄弱的能力线，题目必须覆盖）",
        _cause_block(causes, node_name, with_hint=with_cause_hint),
        "",
        *difficulty_block,
        "",
        "【题干长度】",
        f"题干一般控制在 {stem_suggest_chars} 字以内（含标点），最多不超过 {stem_max_chars} 字。",
        "题目在电视上显示，字号大、可读距离远：超过上限会被系统判不合格，不要为了凑难度而堆情境。",
        "",
        "【已做过的题】（不得与以下题目雷同，包括题干、情境、数字）",
        "\n".join(exclude_lines) if exclude_lines else "（无）",
        "",
        "【题库中已有题】（避免重复生成相似题）",
        "\n".join(existing_lines) if existing_lines else "（无）",
        "",
        OUTPUT_SPEC,
        "",
        HARD_RULES,
        "",
        SUBJECT_RULES.get(subject_name, ""),
    ]
    text = "\n".join(parts)
    return text.rstrip() + "\n"


def build(*, node_name: str, subject_name: str, description: str, causes: list[str],
          need_medium: int, need_hard: int, need_easy: int,
          exclude: list[dict], existing: list[dict],
          token_limit: int, anchor_fix: bool = False,
          stem_suggest_chars: int = 120, stem_max_chars: int = 150,
          limits: dict | None = None) -> str:
    """组装 prompt，必要时按规格顺序截断。

    `exclude` / `existing` 是 [{stem, difficulty, ability_tag}]；难度既收 1/2/3 也收 易/中/难。
    截断顺序固定：已做题 → 已有题 → 主因线描述。这个顺序不是随手排的：已做题摘要最容易再取，
    主因线是"这道题为什么生成"的根，最后才动。
    """
    exclude_lines = [
        f"- {item['stem']}（{item.get('difficulty_word') or _difficulty_word(item.get('difficulty'))}"
        f"/{item.get('ability_tag') or ''}）"
        for item in exclude
    ]
    existing_lines = [
        f"- {item['stem']}（{item.get('difficulty_word') or _difficulty_word(item.get('difficulty'))}"
        f"/{item.get('ability_tag') or ''}）"
        for item in existing
    ]
    # 条数上限由调用方（trigger/worker）按配置裁好；这里只负责渲染与 token 截断。
    with_hint = True
    while True:
        text = _render(node_name=node_name, subject_name=subject_name, description=description,
                       causes=causes, need_medium=need_medium, need_hard=need_hard,
                       need_easy=need_easy, exclude_lines=exclude_lines,
                       existing_lines=existing_lines, with_cause_hint=with_hint,
                       anchor_fix=anchor_fix, stem_suggest_chars=stem_suggest_chars,
                       stem_max_chars=stem_max_chars, limits=limits)
        if estimate_tokens(text) <= token_limit:
            return text
        if exclude_lines:
            exclude_lines = exclude_lines[:-1]
            continue
        if existing_lines:
            existing_lines = existing_lines[:-1]
            continue
        if with_hint:
            with_hint = False
            continue
        raise PromptTooLong(
            f"prompt 在截断到极限后仍超过 {token_limit} token（估算 {estimate_tokens(text)}）"
        )
