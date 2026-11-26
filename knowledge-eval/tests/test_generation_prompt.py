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
    text = prompt_builder.build(**{**INPUT, "token_limit": 960})
    assert prompt_builder.estimate_tokens(text) <= 960
    assert prompt_builder.estimate_tokens(text) < prompt_builder.estimate_tokens(full)
    assert "3/4 × 8" not in text             # 已做过的两道被删
    assert "铁丝每段" in text                # 已有题还在
    assert "- 理解意义：" in text            # 主因线描述还在


def test_t3b_then_drops_existing_then_hints():
    """继续收紧：先删已有题摘要，最后才退到"只留主因线名字"。"""
    text = prompt_builder.build(**{**INPUT, "token_limit": 940})
    assert prompt_builder.estimate_tokens(text) <= 940
    assert "铁丝每段" not in text
    assert "- 理解意义：" in text

    tight = prompt_builder.build(**{**INPUT, "token_limit": 900})
    assert prompt_builder.estimate_tokens(tight) <= 900
    assert "- 理解意义：" not in tight       # 描述退化成名字
    assert "【主因线】" in tight


def test_t3b_impossible_budget_raises_instead_of_sending():
    """连模板本身都放不下时抛 PromptTooLong：宁可失败，也不发一个必然被 API 拒的请求。"""
    with pytest.raises(prompt_builder.PromptTooLong):
        prompt_builder.build(**{**INPUT, "token_limit": 860})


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
