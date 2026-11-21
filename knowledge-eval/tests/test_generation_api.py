"""传输层：T14 的"测试不真调 API"，以及错误分类。

T14 说的是"集成测试必须 mock，CI 里没有 `DEEPSEEK_API_KEY` 时要跳过而不是失败"。要让这条
成立，得有个能被替换的传输口：`DeepSeekClient(opener=...)` 就是它。这里的两个假 opener 让
"发出去的请求长什么样"和"网络出问题时抛什么"都能离线断言，全程没有一个字节上网。

第二个测试顺带守住成本上限：`max_tokens=30000` 写在 config 里，不是写在调用点。谁把它改成
硬编码，这条用例会红。
"""

from __future__ import annotations

import io
import json
import os
import urllib.error

import pytest

from scripts.generation.deepseek import ApiError, DeepSeekClient

NO_KEY_ENV = "GENERATION_TEST_ABSENT_KEY"


class _Response:
    def __init__(self, payload: dict) -> None:
        self._body = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        return None


class _Recorder:
    """记下最后一次请求，返回一个规整的 chat/completions 响应。"""

    def __init__(self) -> None:
        self.requests: list = []
        self.timeout = None

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        self.timeout = timeout
        return _Response({"choices": [{"message": {"content": "[]"}}]})


class _Explode:
    def __init__(self, error: BaseException) -> None:
        self.error = error

    def __call__(self, request, timeout=None):
        raise self.error


@pytest.fixture()
def client_factory(cfg, monkeypatch):
    def _build(*, opener=None, key="test-key"):
        cfg.data["api"]["api_key_env"] = "GENERATION_TEST_KEY"
        if key is None:
            monkeypatch.delenv("GENERATION_TEST_KEY", raising=False)
        else:
            monkeypatch.setenv("GENERATION_TEST_KEY", key)
        return DeepSeekClient(cfg, opener=opener)

    return _build


def test_missing_key_raises_instead_of_calling_out(client_factory):
    """没有密钥时构造成功、调用即抛——错误落在任务行里，而不是进程启动不起来。"""
    recorder = _Recorder()
    client = client_factory(opener=recorder, key=None)
    with pytest.raises(ApiError) as caught:
        client.complete("随便一段 prompt")
    assert caught.value.code == "missing_api_key"
    assert caught.value.retryable is False     # 不重试：缺密钥重试三次也是缺
    assert recorder.requests == []


def test_request_carries_configured_model_and_budget(client_factory, cfg):
    """成本上限来自 config：模型名、max_tokens、超时都必须是配置里的数。"""
    recorder = _Recorder()
    client = client_factory(opener=recorder)
    assert client.complete("生成 5 道题") == "[]"

    request = recorder.requests[0]
    payload = json.loads(request.data.decode("utf-8"))
    assert payload["model"] == cfg.get("api.model") == "deepseek-chat"
    assert payload["max_tokens"] == int(cfg.get("api.max_tokens")) == 30000
    assert payload["stream"] is False
    assert request.get_header("Authorization") == "Bearer test-key"
    assert recorder.timeout == float(cfg.get("api.timeout_seconds"))


def test_solve_prompt_does_not_leak_the_original_answer(client_factory):
    """方法 B 必须是"不看原答案"的一次独立求解，否则等于自己给自己判卷。

    答案故意写成题面上不会出现的四个字：只要它出现在 prompt 里，就是泄露。
    """
    recorder = _Recorder()
    client = client_factory(opener=recorder)
    client.solve({"stem": "小明有 12 支铅笔，平均分给 3 人，每人多少支？",
                  "correct_answer": "四十二", "options": ["A. 2", "B. 4"]},
                 subject_name="数学")
    prompt = json.loads(recorder.requests[0].data.decode("utf-8"))["messages"][0]["content"]
    assert "小明有 12 支铅笔" in prompt
    assert "四十二" not in prompt
    assert "correct_answer" not in prompt


def test_timeout_is_not_retryable(client_factory):
    """超时属于"这次不行"，重试也是等 90 秒，直接降级。"""
    client = client_factory(opener=_Explode(urllib.error.URLError("timed out")))
    with pytest.raises(ApiError) as caught:
        client.complete("prompt")
    assert caught.value.code == "api_timeout"
    assert caught.value.retryable is False


def test_server_error_is_retryable_client_error_is_not(client_factory):
    """5xx 可以再试一次；4xx 是我们自己发错了，重试只是浪费钱。"""
    for code, retryable in ((500, True), (503, True), (400, False), (401, False)):
        client = client_factory(opener=_Explode(
            urllib.error.HTTPError("http://x", code, "boom", {}, io.BytesIO(b"{}"))))
        with pytest.raises(ApiError) as caught:
            client.complete("prompt")
        assert caught.value.code == f"http_{code}"
        assert caught.value.retryable is retryable


@pytest.mark.skipif(not os.environ.get("DEEPSEEK_API_KEY"),
                    reason="T14：CI 没有 DEEPSEEK_API_KEY 时跳过，不失败")
def test_t14_live_smoke_is_optional(cfg):
    """唯一会真联网的用例，默认跳过。手动验管道时才带密钥跑。"""
    cfg.data["api"]["api_key_env"] = "DEEPSEEK_API_KEY"
    client = DeepSeekClient(cfg)
    text = client.complete("只回复两个字：收到", max_tokens=16)
    assert text.strip()
