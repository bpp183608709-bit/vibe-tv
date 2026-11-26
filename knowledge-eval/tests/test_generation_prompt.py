"""T3 / T3b：Prompt 组装是纯函数，且真的会在超预算时按顺序截断。

快照测试用的是仓库里的 `fixtures/generation_prompt_golden.txt`。它一旦变化，说明有人改了
模板措辞——这正是需要人看一眼的时刻，所以让它红，而不是用一个"包含某些关键词"的松散断言放过去。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.generation import prompt_builder

GOLDEN = Path(__file__).resolve().parent / "fixtures" / "generation_prompt_golden.txt"

INPUT = dict(
    node_name="分数乘整数",
    subject_name="数学",
    description="理解分数乘整数的意义并准确计算",
    causes=["理解意义", "执行计算"],
    need_medium=2,
    need_hard=1,
    need_easy=2,
    exclude=[
        {"stem": "3/4 × 8 等于多少", "difficulty": 1, "ability_tag": "执行计算"},
        {"stem": "一盒糖有 12 颗，吃掉 1/3，还剩几颗", "difficulty": 2, "ability_tag": "理解意义"},
    ],
    existing=[
        {"stem": "铁丝每段 2/5 米，3 段共多长", "difficulty": 2, "ability_tag": "执行计算"},
    ],
    token_limit=8000,
)


def test_t3_prompt_matches_snapshot():
    """T3：固定输入 → 固定 prompt。"""
    assert prompt_builder.build(**INPUT) == GOLDEN.read_text(encoding="utf-8")


def test_t3_prompt_is_pure():
    """P1：同样的输入跑两次，逐字节相同。"""
    assert prompt_builder.build(**INPUT) == prompt_builder.build(**INPUT)


def test_t3_prompt_contains_every_required_block():
    """§3.1 的六块结构，缺一块都算不合格。"""
    text = prompt_builder.build(**INPUT)
    for block in ("【诊断节点】", "【主因线】", "【难度配比】", "【已做过的题】",
                  "【题库中已有题】", "【输出格式】", "【硬性要求】"):
        assert block in text
    assert "分母不超过 20" in text          # §3.2 的学科追加


def test_t3b_over_budget_truncates_excludes_first():
    """T3b：超预算时先删已做题摘要——已有题摘要与主因线描述这时都还在。"""
    full = prompt_builder.build(**INPUT)
    text = prompt_builder.build(**{**INPUT, "token_limit": 1194})
    assert prompt_builder.estimate_tokens(text) <= 1194
    assert prompt_builder.estimate_tokens(text) < prompt_builder.estimate_tokens(full)
    assert "3/4 × 8" not in text             # 已做过的两道被删
    assert "铁丝每段" in text                # 已有题还在
    assert "- 理解意义：" in text            # 主因线描述还在


def test_t3b_then_drops_existing_then_hints():
    """继续收紧：先删已有题摘要，最后才退到"只留主因线名字"。"""
    text = prompt_builder.build(**{**INPUT, "token_limit": 1171})
    assert prompt_builder.estimate_tokens(text) <= 1171
    assert "铁丝每段" not in text
    assert "- 理解意义：" in text

    tight = prompt_builder.build(**{**INPUT, "token_limit": 1130})
    assert prompt_builder.estimate_tokens(tight) <= 1130
    assert "- 理解意义：" not in tight       # 描述退化成名字
    assert "【主因线】" in tight


def test_t3b_impossible_budget_raises_instead_of_sending():
    """连模板本身都放不下时抛 PromptTooLong：宁可失败，也不发一个必然被 API 拒的请求。"""
    with pytest.raises(prompt_builder.PromptTooLong):
        prompt_builder.build(**{**INPUT, "token_limit": 1103})


def test_difficulty_anchor_is_only_added_on_retry():
    """规格 §4.2：难度不通过率过半时"触发重试并调整 prompt 的难度锚点描述"。

    默认不带这句——首轮就加等于预设模型一定会标错难度，也会让快照对不上。
    """
    plain = prompt_builder.build(**INPUT)
    assert prompt_builder.ANCHOR_FIX not in plain
    fixed = prompt_builder.build(**{**INPUT, "anchor_fix": True})
    assert prompt_builder.ANCHOR_FIX in fixed
    assert fixed.count(prompt_builder.ANCHOR_FIX) == 1
    # 加在难度配比里，不是散落在别处
    assert fixed.index(prompt_builder.ANCHOR_FIX) > fixed.index("- 易难度 2 道")
    assert fixed.index(prompt_builder.ANCHOR_FIX) < fixed.index("【已做过的题】")
    assert prompt_builder.estimate_tokens(fixed) > prompt_builder.estimate_tokens(plain)


def test_token_estimate_is_deterministic_and_monotonic():
    short = "小明买铅笔"
    longer = short * 3
    assert prompt_builder.estimate_tokens(short) == prompt_builder.estimate_tokens(short)
    assert prompt_builder.estimate_tokens(longer) > prompt_builder.estimate_tokens(short)


def test_stem_length_limits_are_spelled_out_in_the_prompt():
    """题干长度必须写进 prompt，而且默认值与题库实测长度对齐（中位 83、p90 137、p95 153）。"""
    text = prompt_builder.build(**INPUT)
    assert "【题干长度】" in text
    assert "题干一般控制在 120 字以内" in text
    assert "最多不超过 150 字" in text
    assert "电视" in text                      # 告诉模型这个上限为什么存在
    # 每档的字数范围跟着初筛阈值走：不写「难要 100 字以上」，模型就会把难题写成 90 字然后被打回。
    assert "题干 50—150 字" in text
    assert "题干 100—150 字" in text
    assert "题干 50 字以内" in text


def test_stem_length_limits_follow_the_config():
    """运维改配置能直接改到 prompt 上——否则这两个数字会变成写死在代码里的死规矩。"""
    text = prompt_builder.build(**{**INPUT, "stem_suggest_chars": 80, "stem_max_chars": 120})
    assert "题干一般控制在 80 字以内" in text and "最多不超过 120 字" in text


def test_difficulty_length_ranges_come_from_the_config():
    """档界由调用方传入：运维调 validation.difficulty 时，prompt 里的字数范围必须跟着动。"""
    text = prompt_builder.build(**{**INPUT, "limits": {"easy_max": 40, "medium_min": 60,
                                                      "medium_max": 130, "hard_min": 90}})
    assert "题干 60—130 字" in text
    assert "题干 90—150 字" in text
    assert "题干 40 字以内" in text
