"""两层各自的契约：生成适配层（`scripts/generation/deepseek.py`）与传输层
（`server/app/llm/client.py`）。

传输层是仓库里唯一跟模型说话的模块，也曾经是唯一没有测试的模块。这里补上它最要紧的四件事：
暂态错误重试、配置错误不重试、并发上限、日志里永不出现密钥。全程 `monkeypatch _post`，
没有一个字节上网。

适配层只做翻译，所以断言的是"翻译对不对"：模型名、max_tokens、thinking、json_mode、超时。
"""

from __future__ import annotations

import io
import json
import os
import threading
import urllib.error

import pytest

from scripts.generation.deepseek import ApiError, DeepSeekClient
from scripts.generation.credentials import load_api_key
from server.app.llm import client as llm

NO_KEY_ENV = "GENERATION_TEST_ABSENT_KEY"


def _ok(content: str = "[]") -> tuple[int, bytes]:
    return 200, json.dumps({"choices": [{"message": {"content": content}}],
                            "usage": {"prompt_tokens": 10, "completion_tokens": 5}}).encode()


@pytest.fixture()
def chat_spy(monkeypatch):
    """替换 `llm.chat`，只记参数、不联网。适配层的用例全用它。"""
    calls: list[dict] = []

    def fake_chat(messages, **kwargs):
        calls.append({"messages": messages, **kwargs})
        return {"choices": [{"message": {"content": "[]"}}], "usage": {}}

    monkeypatch.setattr(llm, "chat", fake_chat)
    return calls


@pytest.fixture()
def post_spy(monkeypatch):
    """替换 `llm._post`，返回脚本化的 (status, body)。传输层的用例用它。"""
    script: list[tuple[int, bytes] | BaseException] = []
    seen: list[dict] = []

    def fake_post(path, payload, key, total_timeout):
        seen.append({"path": path, "payload": payload, "key": key, "timeout": total_timeout})
        step = script[min(len(seen) - 1, len(script) - 1)] if script else _ok()
        if isinstance(step, BaseException):
            raise step
        return step

    monkeypatch.setattr(llm, "_post", fake_post)
    monkeypatch.setattr(llm, "require_key", lambda: "sk-test")
    return script, seen


# -- 适配层：翻译 -----------------------------------------------------------

def test_complete_translates_config_into_chat_arguments(cfg, chat_spy):
    cfg.data["api"]["model"] = "deepseek-flash"
    cfg.data["api"]["max_tokens"] = 30000
    client = DeepSeekClient(cfg)
    assert client.complete('请输出 JSON：{"items": []}') == "[]"

    call = chat_spy[0]
    assert call["model_name"] == "deepseek-flash"
    assert call["max_tokens"] == 30000
    assert call["temperature"] == float(cfg.get("api.temperature"))
    assert call["thinking"] is False              # 出题不需要长思考
    assert call["timeout"] == float(cfg.get("api.timeout_seconds"))
    assert call["json_mode"] is True


def test_json_mode_only_when_prompt_mentions_json(cfg, chat_spy):
    """`response_format` 必须配 "json" 字样，否则 API 直接 400；适配层自己先检查。"""
    client = DeepSeekClient(cfg)
    client.complete("请随便写一段话")
    assert chat_spy[0]["json_mode"] is False


def test_solve_does_not_leak_the_original_answer(cfg, chat_spy):
    """方法 B 必须是"不看原答案"的一次独立求解，否则等于自己给自己判卷。"""
    client = DeepSeekClient(cfg)
    client.solve({"stem": "小明有 12 支铅笔，平均分给 3 人，每人多少支？",
                  "correct_answer": "四十二", "options": ["A. 2", "B. 4"]},
                 subject_name="数学")
    call = chat_spy[0]
    prompt = call["messages"][0]["content"]
    assert "小明有 12 支铅笔" in prompt
    assert "四十二" not in prompt
    assert "correct_answer" not in prompt
    assert call["temperature"] == 0.0
    assert call["max_tokens"] == 256
    assert call["json_mode"] is False


@pytest.mark.parametrize("kind,status,code", [
    ("auth", 401, "http_401"),
    ("balance", 402, "http_402"),
    ("bad-request", 400, "http_400"),
    ("exhausted", 503, "http_503"),
    ("network", None, "api_timeout"),
    ("shape", None, "api_bad_shape"),
])
def test_llm_errors_become_api_errors(cfg, monkeypatch, kind, status, code):
    """Worker 只认识 `.code`；`LLMError.kind` 这套词不该漏到生成管道里。

    映射后一律 `retryable=False`：传输层已经重试过了，再叠一层就是 4 倍请求。
    """
    def boom(*args, **kwargs):
        raise llm.LLMError(kind, "x", status=status)

    monkeypatch.setattr(llm, "chat", boom)
    with pytest.raises(ApiError) as caught:
        DeepSeekClient(cfg).complete("prompt")
    assert caught.value.code == code
    assert caught.value.retryable is False


# -- 传输层：重试与不重试 ---------------------------------------------------

def test_transient_status_is_retried_then_gives_up(post_spy, monkeypatch):
    script, seen = post_spy
    script.extend([(500, b"{}")] * 4)
    monkeypatch.setattr(llm.random, "random", lambda: 0.0)
    waits: list[float] = []
    monkeypatch.setattr(llm.time, "sleep", waits.append)

    with pytest.raises(llm.LLMError) as caught:
        llm.chat([{"role": "user", "content": "x"}])
    assert caught.value.kind == "exhausted"
    assert caught.value.retryable is True          # 语义是"已用完"，不是"请再试"
    assert len(seen) == 4                          # 初次 + 3 次重试
    assert waits == [1.0, 2.0, 4.0]


def test_transient_status_can_succeed_on_retry(post_spy, monkeypatch):
    script, seen = post_spy
    script.extend([(429, b"{}"), _ok("好")])
    monkeypatch.setattr(llm.random, "random", lambda: 0.0)
    monkeypatch.setattr(llm.time, "sleep", lambda _: None)

    reply = llm.chat([{"role": "user", "content": "x"}])
    assert llm.content_of(reply) == "好"
    assert len(seen) == 2


@pytest.mark.parametrize("status,kind", [(400, "bad-request"), (401, "auth"),
                                         (402, "balance"), (422, "bad-request")])
def test_fatal_status_is_never_retried(post_spy, monkeypatch, status, kind):
    script, seen = post_spy
    script.extend([(status, b"{}")])
    monkeypatch.setattr(llm.time, "sleep", lambda _: pytest.fail("不该退避"))
    with pytest.raises(llm.LLMError) as caught:
        llm.chat([{"role": "user", "content": "x"}])
    assert caught.value.kind == kind
    assert len(seen) == 1


def test_payload_follows_the_baseline(post_spy):
    """stream 关、temperature 0.7、max_tokens 2048、thinking 显式关闭、不传 penalty。"""
    _, seen = post_spy
    llm.chat([{"role": "user", "content": "x"}])
    payload = seen[0]["payload"]
    assert payload["stream"] is False
    assert payload["temperature"] == 0.7
    assert payload["max_tokens"] == 2048
    assert payload["thinking"] == {"type": "disabled"}
    assert "frequency_penalty" not in payload
    assert "presence_penalty" not in payload
    assert seen[0]["path"] == "/chat/completions"


def test_thinking_none_leaves_the_field_out(post_spy):
    """`None` 是留给"确实想要服务端默认"的调用方的逃生口，不是默认值。"""
    _, seen = post_spy
    llm.chat([{"role": "user", "content": "x"}], thinking=None)
    assert "thinking" not in seen[0]["payload"]


def test_json_mode_sets_response_format(post_spy):
    _, seen = post_spy
    llm.chat([{"role": "user", "content": "输出 json"}], json_mode=True)
    assert seen[0]["payload"]["response_format"] == {"type": "json_object"}


# -- 传输层：并发与密钥 -----------------------------------------------------

def test_concurrency_is_capped(post_spy, monkeypatch):
    """并发上限是客户端自己的责任：账号额度高，不代表可以瞬时打满。"""
    script, _ = post_spy
    script.extend([_ok()])
    monkeypatch.setenv("DEEPSEEK_CONCURRENCY", "2")
    monkeypatch.setattr(llm, "_slots", None)       # 模块级信号量缓存，逐用例重建
    active = 0
    peak = 0
    lock = threading.Lock()

    def slow_post(path, payload, key, total_timeout):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            threading.Event().wait(0.02)
            return _ok()
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(llm, "_post", slow_post)
    threads = [threading.Thread(target=llm.chat, args=([{"role": "user", "content": "x"}],))
               for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert peak <= 2


def test_process_entry_exits_78_without_key(monkeypatch, capsys):
    """进程入口缺失密钥 = EX_CONFIG(78)，stderr 只有一句话。"""
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(SystemExit) as caught:
        load_api_key("DEEPSEEK_API_KEY")
    assert caught.value.code == 78
    err = capsys.readouterr().err
    assert "未注入" in err


def test_transport_logs_never_contain_the_key(post_spy, monkeypatch, capsys):
    """日志里只有 key=value 的事件名，绝无密钥——连前缀都不许出现。"""
    script, seen = post_spy
    script.extend([(500, b"{}")] * 4)
    monkeypatch.setattr(llm, "require_key", lambda: "sk-this-must-never-be-logged-123456")
    monkeypatch.setattr(llm.random, "random", lambda: 0.0)
    monkeypatch.setattr(llm.time, "sleep", lambda _: None)

    with pytest.raises(llm.LLMError):
        llm.chat([{"role": "user", "content": "x"}])
    captured = capsys.readouterr()
    secret = "sk-this-must-never-be-logged-123456"
    assert secret not in captured.err
    assert secret not in captured.out
    assert secret[:10] not in captured.err
    assert seen[0]["key"] == secret                # 密钥确实用上了，只是没被打印


@pytest.mark.skipif(not os.environ.get("DEEPSEEK_API_KEY"),
                    reason="T14：CI 没有 DEEPSEEK_API_KEY 时跳过，不失败")
def test_t14_live_smoke_is_optional(cfg):
    """唯一会真联网的用例，默认跳过。手动验管道时才带密钥跑。"""
    cfg.data["api"]["api_key_env"] = "DEEPSEEK_API_KEY"
    client = DeepSeekClient(cfg)
    text = client.complete("只回复两个字：收到", max_tokens=16)
    assert text.strip()
