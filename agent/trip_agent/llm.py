"""trip_agent.llm — DeepSeek chat 客户端（JSON mode）。

`LLM.complete_json` POST {base_url}/chat/completions（model=deepseek-chat，
response_format={"type":"json_object"}，temperature=1.0 编排创造性任务，
超时 120s），取 choices[0].message.content；strip_fences 剥离 markdown
```json 围栏后 json.loads；解析失败自动原参数重发一次，仍失败抛
LLMParseError（信息含两次原始输出片段，供编排层重试循环参考）。

HTTP 非 200 / 网络异常 / key 缺失（构造时未传且 DEEPSEEK_API_KEY 环境变量
缺失，快速失败）抛 LLMError（含状态码或原始错误信息）。
实例方法 `_chat` 可被测试 monkeypatch / 实例属性覆盖——本模块测试一律不
真实外呼 api.deepseek.com。
`FakeLLM` 为测试辅助：next() 按序弹出预设响应并记 used 计数。
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

DEFAULT_BASE_URL = "https://api.deepseek.com"
MODEL = "deepseek-chat"
HTTP_TIMEOUT = 120
TEMPERATURE = 1.0
DEFAULT_MAX_TOKENS = 8000
_SNIPPET = 200  # LLMParseError 中两次原始输出的片段长度


class LLMError(Exception):
    """DeepSeek HTTP 层错误（含状态码或原始错误信息）。"""


class LLMParseError(Exception):
    """两次 JSON 解析均失败（信息含两次原始输出片段）。"""


def strip_fences(text: str) -> str:
    """剥离 markdown ```json …``` / ``` …``` 围栏；无围栏原样（strip 空白）返回。"""
    s = text.strip()
    if s.startswith("```"):
        s = s[3:]
        if s.startswith("json"):  # 语言标注行
            s = s[4:]
        s = s.rstrip()
        if s.endswith("```"):
            s = s[:-3]
    return s.strip()


class FakeLLM:
    """测试辅助：按序弹出 responses，used 记已弹出数。"""

    def __init__(self, responses: list[str]):
        self.responses = list(responses)
        self.used = 0

    def next(self) -> str:
        if not self.responses:
            raise AssertionError("FakeLLM 队列已空：实际调用次数超出预设响应数")
        self.used += 1
        return self.responses.pop(0)


class LLM:
    """DeepSeek chat 客户端：complete_json(system, user, max_tokens)。"""

    def __init__(self, api_key: str | None = None, base_url: str | None = None):
        self.api_key = api_key if api_key is not None else os.environ.get("DEEPSEEK_API_KEY")
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")

    def complete_json(self, system: str, user: str, max_tokens: int = DEFAULT_MAX_TOKENS) -> dict:
        """对话并解析为 dict；解析失败原参数重发一次，仍失败抛 LLMParseError。"""
        first = self._chat(system, user, max_tokens)
        try:
            return json.loads(strip_fences(first))
        except json.JSONDecodeError:
            pass
        second = self._chat(system, user, max_tokens)
        try:
            return json.loads(strip_fences(second))
        except json.JSONDecodeError:
            raise LLMParseError(
                "两次 JSON 解析均失败；"
                f"第一次输出片段: {first[:_SNIPPET]!r}；"
                f"第二次输出片段: {second[:_SNIPPET]!r}"
            ) from None

    def _chat(self, system: str, user: str, max_tokens: int) -> str:
        """POST /chat/completions 返回 assistant 消息文本；可被测试覆盖。"""
        if not self.api_key:
            raise LLMError("缺少 API key：未传入 api_key 且环境变量 DEEPSEEK_API_KEY 未设置")
        payload = json.dumps(
            {
                "model": MODEL,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "response_format": {"type": "json_object"},
                "temperature": TEMPERATURE,
                "max_tokens": max_tokens,
            },
            ensure_ascii=False,
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
                status = resp.status
                body = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", errors="replace")
            except (OSError, urllib.error.URLError):
                pass
            raise LLMError(f"DeepSeek HTTP {exc.code}: {detail or exc.reason}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise LLMError(f"DeepSeek 请求失败: {exc}") from exc
        if status != 200:
            raise LLMError(f"DeepSeek HTTP {status}: {body[:500]}")
        try:
            data = json.loads(body)
            return data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"DeepSeek 响应结构不符: {body[:500]}") from exc
