"""生成管道测试的公共夹具：一个 SQLite 库、一个可改的配置、一个假模型。

这里的库是**真的 schema**（`schema.sqlite.sql`），不是手搭的三张表：生成管道与 `question`、
`mastery_event`、`weakness` 有交叉查询，假表迟早会和真表长得不一样。

假客户端只做两件事：按顺序吐出预设的模型输出、记录 prompt。用例从不碰网络——CI 里没有
`DEEPSEEK_API_KEY` 时必须跳过而不是失败，这里靠"根本不构造真客户端"来保证。
"""

from __future__ import annotations

import itertools
import json
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.generation.config import DEFAULT_PATH, Config, parse  # noqa: E402
from server.app.db import Database  # noqa: E402

NODE = "math-6up-d01"
NODE_NAME = "分数乘整数"
DEVICE = "01DEVICEGENERATION0000001"
OTHER_DEVICE = "01DEVICEGENERATION0000002"
UNIT = "math-6up-u01"
T0 = "2026-11-22 09:00:00"


def seed_base(db) -> None:
    db.execute("INSERT INTO subject (id, code, name_zh, sort_order) VALUES (1, 'math', '数学', 1)")
    db.execute("INSERT INTO textbook (id, subject_id, publisher, grade, term, title_zh)"
               " VALUES (1, 1, 'pep', 6, 'up', '六年级上册')")
    db.execute("INSERT INTO unit (id, textbook_id, ordinal, code, name_zh)"
               " VALUES (1, 1, 1, ?, '分数乘法')", (UNIT,))
    db.execute("INSERT INTO topic (id, unit_id, ordinal, chapter_order, code, name_zh, summary_zh)"
               " VALUES (1, 1, 1, 1, ?, ?, '理解分数乘整数的意义并准确计算')", (NODE, NODE_NAME))
    for device in (DEVICE, OTHER_DEVICE):
        db.execute("INSERT INTO device (id) VALUES (?)", (device,))


@pytest.fixture()
def gen_db():
    with tempfile.TemporaryDirectory() as tmp:
        db = Database(f"sqlite:{Path(tmp) / 'generation.sqlite3'}")
        db.connect(init_schema=True)
        seed_base(db)
        yield db
        db.close()


@pytest.fixture()
def cfg():
    """真实配置的一次性副本。用例可以就地改阈值，不会影响磁盘上的文件。"""
    data = parse(DEFAULT_PATH.read_text(encoding="utf-8"))
    return Config(data, source=str(DEFAULT_PATH))


@pytest.fixture()
def add_questions(gen_db):
    counter = itertools.count(1)

    def _add(plan, *, topic_id: int = 1, node: str = NODE, with_options: bool = True) -> list[str]:
        """plan = [(ability_tag, difficulty)] → 造题并返回 question.code 列表。"""
        codes = []
        for ability, difficulty in plan:
            index = next(counter)
            code = f"{node}-q{index:03d}"
            gen_db.execute(
                "INSERT INTO question (id, textbook_id, topic_id, code, angle, ability_tag,"
                " difficulty, qtype, stem, stem_len, answer_norm, verify_status, template_key,"
                " param_hash) VALUES (?, 1, ?, ?, 'recall', ?, ?, ?, ?, ?, 'A', 'manual_ok', ?, ?)",
                (1000 + index, topic_id, code, ability, difficulty,
                 "choice" if with_options else "fill", f"{ability}第{index}题的题干", 12,
                 f"t{index}", f"h{index}"),
            )
            if with_options:
                for position, label in enumerate("ABCD"):
                    gen_db.execute(
                        "INSERT INTO question_option (question_id, label, text, is_correct)"
                        " VALUES (?, ?, ?, ?)",
                        (1000 + index, label, f"选项{label}{index}", 1 if label == "A" else 0),
                    )
            codes.append(code)
        return codes

    return _add


@pytest.fixture()
def add_weakness(gen_db):
    counter = itertools.count(1)

    def _add(*, causes=("理解意义",), status: str = "ok", resolved: int = 0,
             device: str = DEVICE, topic_id: int = 1, node: str = NODE) -> str:
        weakness_id = f"01WEAKNESSGENERATION{next(counter):06d}"[:26]
        gen_db.execute(
            "INSERT INTO weakness (weakness_id, device_id, topic_id, diagnostic_node_id,"
            " mastery_level, weighted_accuracy, sample_count, evidence_question_ids,"
            " parent_aggregate_node_id, parent_aggregate_name, resolved, opened_at,"
            " cause_tags, cause_status) VALUES (?, ?, ?, ?, 0, 500, 5, '[]', ?, '分数乘法', ?, ?, ?, ?)",
            (weakness_id, device, topic_id, node, UNIT, resolved, T0,
             json.dumps([{"tag": tag, "level": 0, "wa": 500, "sample": 3, "hard_wrong": 1}
                         for tag in causes], ensure_ascii=False), status),
        )
        return weakness_id

    return _add


class FakeClient:
    """按顺序返回预设输出；元素是异常时抛出，是字符串时原样返回。"""

    def __init__(self, batches, *, solved=None) -> None:
        self.batches = list(batches)
        self.prompts: list[str] = []
        self.calls = 0
        self.solved = solved
        self.solve_calls = 0

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        self.calls += 1
        if not self.batches:
            raise AssertionError("fake client ran out of batches")
        batch = self.batches.pop(0)
        if isinstance(batch, BaseException):
            raise batch
        if isinstance(batch, (list, dict)):
            return json.dumps(batch, ensure_ascii=False)
        return str(batch)

    def solve(self, item: dict, *, subject_name: str = "") -> str:
        self.solve_calls += 1
        if callable(self.solved):
            return self.solved(item)
        if self.solved is not None:
            return self.solved
        return str(item.get("correct_answer") or "")


@pytest.fixture()
def fake_client():
    return FakeClient


# ---------------------------------------------------------------------------
# 造题：题干要能通过难度初筛，又两两不相似
# ---------------------------------------------------------------------------

_SCENES = [
    ("小明的妈妈在文具店挑了十二支铅笔和三个橡皮", "先数清每盒里装了几支", "再按同组人数平均分开",
     "最后核对每人拿到的数量是否相同"),
    ("小红用彩纸折纸鹤准备布置教室", "先把正方形的纸沿对角线压平", "再按颜色分成两摞摆放",
     "最后数一数两种颜色各有多少只"),
    ("爸爸给书架加一层新的层板", "先量出侧板到墙面的距离", "再把钉子均匀敲进侧板",
     "最后把层板放上去试是否稳固"),
    ("奶奶包饺子准备一家人的晚饭", "先拌好肉馅并尝咸淡", "再捏出均匀的褶皱",
     "最后把饺子摆满整块盖帘"),
    ("小雨整理一学期攒下的卡片", "先按大小分成三组", "再给每组贴上不同颜色的标签",
     "最后按标签顺序放进盒子"),
    ("体育课分组跳绳比赛", "先按身高分成两队", "再轮流上场计分",
     "最后比较两队的得分高低"),
    ("值日生负责擦教室的玻璃窗", "先把玻璃喷湿", "再用干布从上往下擦净",
     "最后检查边角有没有水痕"),
    ("妈妈把苹果分给来做客的孩子", "先洗净果皮", "再切成大小接近的小瓣",
     "最后按人数平均装盘"),
    ("小刚在棋盘上摆棋子", "先摆好四个边角", "再补齐中间的交叉点",
     "最后检查是否左右对称"),
    ("小美给阳台的花浇水", "先装满水壶", "再逐盆浇透根部",
     "最后把托盘里的积水倒掉"),
]


def make_item(index: int, difficulty: str = "中", *, ability: str = "理解意义",
              answer: str = "A") -> dict:
    """造一道能过难度初筛的题。难度靠题干长度与步数撑起来，不靠标签。"""
    scene = _SCENES[index % len(_SCENES)]
    if difficulty == "易":
        stem = f"{scene[0]}，{scene[1]}，问一共有多少。"
    elif difficulty == "难":
        stem = (f"{scene[0]}，{scene[1]}，{scene[2]}，{scene[3]}。"
                f"注意两种情况结论不同，请说明两种做法的区别，并写出完整步骤。")
    else:
        # 中档要过 50 字的下限，也得有 2–3 个步骤标记；只用前三句时有一半场景不到 50 字，
        # 补上第四句（每个场景各不相同，不会把两两相似度顶上去）。
        stem = f"{scene[0]}，{scene[1]}，{scene[2]}，{scene[3]}，问这样安排是否合理。"
    return {
        "ability_tag": ability,
        "difficulty": difficulty,
        "question_type": "选择题",
        "stem": f"{stem}（第{index + 1}组）",
        "options": ["第一种说法", "第二种说法", "第三种说法", "第四种说法"],
        "correct_answer": answer,
        "explanation": "按步骤判断即可",
    }


def make_batch(start: int, *, medium: int = 2, hard: int = 1, easy: int = 2,
               ability: str = "理解意义") -> list[dict]:
    """一批 2 中 + 1 难 + 2 易，正好是消除短窗要的配比。"""
    items = []
    index = start
    for _ in range(medium):
        items.append(make_item(index, "中", ability=ability))
        index += 1
    for _ in range(hard):
        items.append(make_item(index, "难", ability=ability))
        index += 1
    for _ in range(easy):
        items.append(make_item(index, "易", ability=ability))
        index += 1
    return items
