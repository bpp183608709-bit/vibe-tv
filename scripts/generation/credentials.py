"""密钥的唯一入口。

密钥不落盘、不进代码、不进日志、不进命令行。上游 `tvault-run.sh` 解密后把它注入环境变量，
这里只做一件事：读环境变量，读不到就带明确原因退出。

为什么是 `exit(78)`：systemd 的 `Restart=on-failure` 会把非零退出当成崩溃重启，而
`EX_CONFIG(78)` 是 sysexits.h 里"配置错误"的标准码。用同一个码，运维在
`systemctl status` 里一眼就能分清"密钥没注入"和"代码崩了"。任务规格明确要求这个值，
不要改成 1。

日志里只有一句话，不含变量值、长度、前缀——连"长度"都不该出现：密钥长度也是信息。
"""

from __future__ import annotations

import os
import sys

ENV_NAME = "DEEPSEEK_API_KEY"
EXIT_CONFIG = 78


class MissingKey(RuntimeError):
    """给测试用；生产路径直接 exit，不抛这个。"""


def load_api_key(env: str = ENV_NAME) -> str:
    """读密钥；缺失即 `sys.exit(78)`。调用方只该在进程入口用它。

    直接用 `print` 而不是 `logging`：这行字是人在 `systemctl status` 里读的第一句，
    它不该依赖 `basicConfig` 是否已经跑过、日志级别是什么。
    """
    key = os.environ.get(env, "").strip()
    if not key:
        print(f"FATAL: {env} 未注入，请检查 tvault 凭证", file=sys.stderr, flush=True)
        raise SystemExit(EXIT_CONFIG)
    return key


def require_api_key(env: str = ENV_NAME) -> str:
    """不退出、只校验的版本：给库内调用方（例如要提前给出可读错误时）。"""
    key = os.environ.get(env, "").strip()
    if not key:
        raise MissingKey(f"{env} 未注入")
    return key
