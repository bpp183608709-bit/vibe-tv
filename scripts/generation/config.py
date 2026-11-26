"""`config/generation.yaml` 的加载器：只解析本项目用到的那一小撮 YAML 子集。

为什么不直接用 PyYAML：这台机器是 2C2G 的 ECS，`server/requirements.txt` 明确写着"保持这份清单短"。
为两层映射引入一个第三方解析器，代价大于收益。所以这里实现一个**故意很小**的解析器：

  * 支持：两层（可再深）映射、标量（整数/浮点/布尔/字符串）、整行或行尾 `#` 注释、空行；
  * 不支持：列表、锚点、多行字符串、引号转义、多文档。

遇到不支持的语法**直接报错**而不是猜——配置文件写错时，报错比"安静的错值"便宜得多。
`tests/test_generation_config.py` 会跑真实配置文件，所以哪天有人往 yaml 里加列表，测试会先红。

    from scripts.generation.config import load
    cfg = load()               # -> Config
    cfg.get("validation.similarity_threshold")   # -> 0.7
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PATH = ROOT / "config" / "generation.yaml"


class ConfigError(RuntimeError):
    """配置写错，启动即失败，不允许带着错值继续跑。"""


def _strip_comment(line: str) -> str:
    """去掉注释。`#` 前面必须是行首或空白，否则当作值的一部分（例如 URL 片段）。"""
    out = []
    previous = " "
    for char in line:
        if char == "#" and previous in " \t":
            break
        out.append(char)
        previous = char
    return "".join(out).rstrip()


def _scalar(text: str, *, where: str) -> Any:
    text = text.strip()
    if not text:
        raise ConfigError(f"{where}: 冒号后为空，本解析器不支持多行字符串")
    if text[0] in "\"'" and text[-1:] == text[0] and len(text) >= 2:
        return text[1:-1]
    lowered = text.lower()
    if lowered in ("true", "yes", "on"):
        return True
    if lowered in ("false", "no", "off"):
        return False
    if lowered in ("null", "none", "~"):
        return None
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        pass
    return text


def parse(text: str) -> dict:
    """把 YAML 子集解析成嵌套 dict。缩进必须是偶数空格，层级按缩进深度决定。"""
    root: dict[str, Any] = {}
    # 栈里放 (缩进, 容器)。根容器缩进记为 -1，任何真实行都比它深。
    stack: list[tuple[int, dict]] = [(-1, root)]
    for lineno, raw in enumerate(text.splitlines(), 1):
        if "\t" in raw.split("#", 1)[0]:
            raise ConfigError(f"第 {lineno} 行含制表符：缩进只能用空格")
        line = _strip_comment(raw)
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent % 2:
            raise ConfigError(f"第 {lineno} 行缩进 {indent} 不是 2 的倍数")
        body = line.strip()
        if body.startswith("- "):
            raise ConfigError(f"第 {lineno} 行是列表：本解析器不支持列表，请改成映射或换写法")
        key, sep, value = body.partition(":")
        if not sep:
            raise ConfigError(f"第 {lineno} 行缺少冒号：{body!r}")
        key = key.strip()
        if not key:
            raise ConfigError(f"第 {lineno} 行键为空")

        while stack and indent <= stack[-1][0]:
            stack.pop()
        if not stack:
            raise ConfigError(f"第 {lineno} 行缩进回退过头")
        container = stack[-1][1]
        if key in container:
            raise ConfigError(f"第 {lineno} 行重复的键 {key!r}")

        if value.strip():
            container[key] = _scalar(value, where=f"第 {lineno} 行 {key}")
        else:
            child: dict[str, Any] = {}
            container[key] = child
            stack.append((indent, child))
    return root


#: 必须存在的键。缺一个就在启动时报错，而不是等到第一次生成才发现。
REQUIRED = (
    "api.model",
    "api.base_url",
    "api.api_key_env",
    "api.max_tokens",
    "api.prompt_token_limit",
    "api.timeout_seconds",
    "queue.poll_seconds",
    "queue.task_timeout_seconds",
    "queue.running_stale_seconds",
    "queue.max_reclaim",
    "queue.max_attempts",
    "queue.batch_max_questions",
    "budget.weekly_question_limit",
    "validation.similarity_threshold",
    "validation.ngram",
    "validation.min_rules_passed",
    "validation.difficulty.easy_max_stem",
    "validation.difficulty.medium_min_stem",
    "validation.difficulty.medium_max_stem",
    "validation.difficulty.hard_min_stem",
    "validation.difficulty_fail_retry_ratio",
    "monitor.min_usage",
    "monitor.low_correct_rate",
    "monitor.high_correct_rate",
    "prompt.stem_suggest_chars",
    "prompt.stem_max_chars",
    "prompt.stem_summary_chars",
    "prompt.max_exclude_summaries",
    "prompt.max_existing_summaries",
)


class Config:
    """薄包装：点号取值 + 启动校验。值本身保持 dict / 标量，不做类型体操。"""

    def __init__(self, data: dict, *, source: str = "") -> None:
        self.data = data
        self.source = source
        missing = [key for key in REQUIRED if self.get(key, _MISSING) is _MISSING]
        if missing:
            raise ConfigError(f"{source or 'config'}: 缺少必需的键 {missing}")
        if int(self.get("api.prompt_token_limit")) <= 0:
            raise ConfigError("api.prompt_token_limit 必须为正数")
        if float(self.get("validation.similarity_threshold")) <= 0:
            raise ConfigError("validation.similarity_threshold 必须为正数")
        if float(self.get("api.timeout_seconds")) <= 0:
            raise ConfigError("api.timeout_seconds 必须为正数")
        if int(self.get("queue.batch_max_questions")) < 1:
            raise ConfigError("queue.batch_max_questions 至少为 1")
        suggest = int(self.get("prompt.stem_suggest_chars"))
        longest = int(self.get("prompt.stem_max_chars"))
        if suggest < 0 or longest <= 0 or suggest > longest:
            raise ConfigError("prompt.stem_suggest_chars 必须 ≤ prompt.stem_max_chars 且都为正")

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def require(self, dotted: str) -> Any:
        value = self.get(dotted, _MISSING)
        if value is _MISSING:
            raise ConfigError(f"缺少配置键 {dotted}")
        return value

    def api_key(self) -> str:
        """密钥只从环境变量读，不落配置文件、不进日志。"""
        name = str(self.require("api.api_key_env"))
        return os.environ.get(name, "")


_MISSING = object()


def load(path: str | Path | None = None) -> Config:
    target = Path(path) if path else Path(os.environ.get("GENERATION_CONFIG") or DEFAULT_PATH)
    if not target.exists():
        raise ConfigError(f"找不到配置文件 {target}")
    data = parse(target.read_text(encoding="utf-8"))
    return Config(data, source=str(target))
