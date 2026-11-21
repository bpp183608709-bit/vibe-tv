"""DeepSeek 客户端。只用标准库 `urllib`，和这个工程"不引框架"的一贯选择一致。

测试永远不碰网络：Worker 接受任何实现 `complete()` / `solve()` 的对象，用例注入假客户端。
没有 `DEEPSEEK_API_KEY` 时构造成功、调用即抛 `ApiError(missing_api_key)`——这样 CI 里"没有密钥"
表现为跳过而不是崩溃，也让误部署在没配密钥的机器上时错误出现在任务行里，而不是进程启动时。

方法 B（二次求解）在这里：`solve()` 用**不含原答案**的独立 prompt 重新解一遍，两答案比对由
`validator.check_answer` 完成。这一步会多花一次调用，是 V1 允许的代价。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request


class ApiError(RuntimeError):
    """`retryable=False` 的错误不重试（超时、缺密钥、400），直接降级。"""

    def __init__(self, code: str, detail: str = "", *, retryable: bool = True) -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail
        self.retryable = retryable


SOLVE_PROMPT = """你是小学{subject}老师。请独立解答下面这道题。
只输出答案本身：选择题输出选项字母（如 A），填空题输出要填的内容，不要解释，不要加引号。

题干：{stem}
{options}"""


class DeepSeekClient:
    def __init__(self, config, *, opener=None) -> None:
        self.config = config
        self._opener = opener or urllib.request.urlopen
        self.model = str(config.get("api.model"))
        self.base_url = str(config.get("api.base_url")).rstrip("/")
        self.timeout = float(config.get("api.timeout_seconds"))
        self.max_tokens = int(config.get("api.max_tokens"))
        self.temperature = float(config.get("api.temperature", 0.7))
        self._key_env = str(config.get("api.api_key_env"))

    # -- transport ---------------------------------------------------------

    def _post(self, payload: dict) -> dict:
        import os

        key = os.environ.get(self._key_env, "")
        if not key:
            raise ApiError("missing_api_key", self._key_env, retryable=False)
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
            method="POST",
        )
        try:
            with self._opener(request, timeout=self.timeout) as response:
                body = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8")[:300]
            except Exception:  # noqa: BLE001
                pass
            raise ApiError(f"http_{exc.code}", detail, retryable=exc.code >= 500) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ApiError("api_timeout", str(exc), retryable=False) from exc
        try:
            return json.loads(body)
        except ValueError as exc:
            raise ApiError("api_bad_json", body[:200]) from exc

    # -- public ------------------------------------------------------------

    def complete(self, prompt: str, *, max_tokens: int | None = None) -> str:
        """生成一批题。返回模型原始文本（可能是 ```json 包裹）。"""
        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": int(max_tokens or self.max_tokens),
            "temperature": self.temperature,
            "stream": False,
        }
        data = self._post(payload)
        try:
            return str(data["choices"][0]["message"]["content"])
        except (KeyError, IndexError, TypeError) as exc:
            raise ApiError("api_bad_shape", json.dumps(data)[:200]) from exc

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
        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 256,
            "temperature": 0.0,
            "stream": False,
        }
        data = self._post(payload)
        try:
            return str(data["choices"][0]["message"]["content"]).strip()
        except (KeyError, IndexError, TypeError) as exc:
            raise ApiError("api_bad_shape", json.dumps(data)[:200]) from exc
