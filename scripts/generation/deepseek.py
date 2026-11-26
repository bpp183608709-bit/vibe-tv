"""生成管道与模型之间的唯一接缝。

**传输层不在这里。** `server/app/llm/client.py` 已经是这个仓库里唯一跟模型说话的模块：密钥只从
环境变量读、连接 10 秒/总长 60 秒分开、429/5xx 退避 1s→2s→4s 加 30% 抖动、401/402/400/422 一次
不重试、并发上限 8、日志只记 `key=value` 不记内容。再写一份的结果是两套超时、两套重试、两套
脱敏规则，其中一套迟早会落后。

这里只做三件事：

1. **把 `config/generation.yaml` 翻译成 `llm.chat()` 的参数**（模型名、max_tokens、温度、超时）；
2. **把 `LLMError` 换成 `ApiError`**，让 Worker 继续按 `.code` / `.retryable` 记账——Worker 不该
   知道 `LLMError.kind` 这套词；
3. **组装方法 B 的 prompt**（二次求解，不含原答案）。

调试时想看真实响应结构用 `python -m server.app.llm ping`；要看生成质量用
`python -m scripts.generation.smoke`。
"""

from __future__ import annotations

from server.app.llm import client as llm


class ApiError(RuntimeError):
    """`retryable=False` 的错误不重试，Worker 直接降级。

    `code` 是给任务行 `error` 字段看的短标识（`http_402`、`api_timeout`），不是给用户看的文案。
    """

    def __init__(self, code: str, detail: str = "", *, retryable: bool = False) -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail
        self.retryable = retryable


#: `LLMError.kind` → 任务行里的 code。传输层已经重试过，所以到这里的错误默认不再重试。
_KIND_CODE = {
    "auth": "http_401",
    "balance": "http_402",
    "bad-request": "http_400",
    "network": "api_timeout",
    "shape": "api_bad_shape",
}


def _wrap(exc: llm.LLMError) -> ApiError:
    if exc.kind in _KIND_CODE:
        code = _KIND_CODE[exc.kind]
    elif exc.status is not None:
        code = f"http_{exc.status}"
    else:
        code = "api_error"
    # exhausted 表示传输层已经把 4 次机会用完了；再让 Worker 重试等于把请求数翻四倍。
    return ApiError(code, exc.detail, retryable=False)


SOLVE_PROMPT = """你是小学{subject}老师。请独立解答下面这道题。
只输出答案本身：选择题输出选项字母（如 A），填空题输出要填的内容，不要解释，不要加引号。

题干：{stem}
{options}"""


class DeepSeekClient:
    """Worker 看到的全部模型能力：`complete()` 与 `solve()`。"""

    def __init__(self, config) -> None:
        self.config = config
        self.model = str(config.get("api.model"))
        self.max_tokens = int(config.get("api.max_tokens"))
        self.temperature = float(config.get("api.temperature", 0.7))
        self.timeout = float(config.get("api.timeout_seconds"))
        self.json_mode = str(config.get("api.response_format", "") or "") == "json_object"

    def _chat(self, messages: list[dict], *, max_tokens: int, temperature: float,
              json_mode: bool) -> dict:
        try:
            return llm.chat(
                messages,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=json_mode,
                # 出题不需要长思考：开着会把 max_tokens 花在 reasoning_content 上，JSON 还会截断。
                thinking=False,
                timeout=self.timeout,
                model_name=self.model,
            )
        except llm.LLMError as exc:
            raise _wrap(exc) from exc

    def complete(self, prompt: str, *, max_tokens: int | None = None,
                 with_meta: bool = False):
        """生成一批题。返回模型原始文本（可能是 ```json 包裹）。

        `with_meta=True` 返回 `(text, data)`，给 `smoke.py` 看 usage / finish_reason 用。
        """
        # 结构化输出要求 prompt 里出现 "json" 字样，否则 API 直接 400。模板有 ```json，
        # 但这里仍检查一次：模板被人改了不该让请求直接失败。
        json_mode = self.json_mode and "json" in prompt.lower()
        reply = self._chat([{"role": "user", "content": prompt}],
                           max_tokens=int(max_tokens or self.max_tokens),
                           temperature=self.temperature, json_mode=json_mode)
        try:
            text = llm.content_of(reply)
        except llm.LLMError as exc:
            raise _wrap(exc) from exc
        return (text, reply) if with_meta else text

    def solve(self, item: dict, *, subject_name: str = "") -> str:
        """方法 B：不看原答案，重新解一遍。"""
        options = item.get("options") or []
        options_text = ""
        if options:
            labels = "ABCDEFGH"
            options_text = "\n".join(
                f"{labels[index]}. {text}" for index, text in enumerate(options) if index < len(labels)
            )
        prompt = SOLVE_PROMPT.format(subject=subject_name or "数学", stem=item.get("stem") or "",
                                     options=options_text)
        # 短答案：256 token 足够；thinking 关着，不会被 reasoning 占满。
        reply = self._chat([{"role": "user", "content": prompt}],
                           max_tokens=256, temperature=0.0, json_mode=False)
        try:
            return llm.content_of(reply).strip()
        except llm.LLMError as exc:
            raise _wrap(exc) from exc
