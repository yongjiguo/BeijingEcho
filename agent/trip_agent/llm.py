"""trip_agent.llm — MiniMax chat 客户端（OpenAI 兼容协议，TokenPlanPlus 订阅制）。

`LLM.complete_json` POST {base_url}/v1/chat/completions（国内端点
api.minimax.cn，model=MiniMax-M4，temperature=1.0 编排创造性任务，
max_completion_tokens 控制输出上限，超时 300s），取
choices[0].message.content；strip_fences 剥离 markdown ```json 围栏后
json.loads；解析失败自动原参数重发一次，仍失败抛 LLMParseError（信息
含两次原始输出片段，供编排层重试循环参考）。

MiniMax M4 thinking 默认开启：思考过程走 choices[0].message.reasoning_content，
最终答案在 choices[0].message.content——本客户端只取 content，解析逻辑
无需感知 reasoning_content。请求固定带 reasoning_effort=low（M4 thinking
不可关闭，默认 max 深度会吃满输出预算，见 REASONING_EFFORT 注释）。MiniMax OpenAI 兼容端点对 response_format
（json_object）支持不明确，默认不发送该字段，JSON 约束由提示词与解析层保证。

HTTP 非 200 / 网络异常 / key 缺失（构造时未传且 MINIMAX_API_KEY 环境变量
缺失，快速失败）抛 LLMError（含状态码或原始错误信息）。
实例方法 `_chat` 可被测试 monkeypatch / 实例属性覆盖——本模块测试一律不
真实外呼 api.minimax.cn。
`FakeLLM` 为测试辅助：next() 按序弹出预设响应并记 used 计数。
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

# ---- MiniMax 供应商配置（TokenPlanPlus 订阅，OpenAI 兼容国内端点） ----
DEFAULT_BASE_URL = "https://api.minimax.cn"
DEFAULT_MODEL = "MiniMax-M4"
API_KEY_ENV = "MINIMAX_API_KEY"

HTTP_TIMEOUT = 300
TEMPERATURE = 1.0
DEFAULT_MAX_TOKENS = 16000
# M4 thinking 不可关闭（disabled 返回 400），五档 low/medium/high/xhigh/max。
# 默认 max 深度下编排类请求 reasoning_tokens 会吃满 max_completion_tokens
# 预算导致 content 为空（实测 8000 thinking tokens ~107s → 120s 超时），
# 固定 low 档（简单任务 thinking 可降至 ~50 tokens）。
REASONING_EFFORT = "low"
_SNIPPET = 200  # LLMParseError 中两次原始输出的片段长度


class LLMError(Exception):
    """MiniMax HTTP 层错误（含状态码或原始错误信息）。"""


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
    """MiniMax chat 客户端（OpenAI 兼容 /v1/chat/completions）：
    complete_json(system, user, max_tokens)。

    thinking 默认开启且思考内容走 choices[0].message.reasoning_content，
    choices[0].message.content 只有最终答案——本类只取 content。
    """

    def __init__(self, api_key: str | None = None, base_url: str | None = None):
        self.api_key = api_key if api_key is not None else os.environ.get(API_KEY_ENV)
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        # token 用量（M1 审查欠账补齐）：last_usage 为最近一次 _chat 的响应
        # usage（缺键补 0），total_usage 为实例生命周期内累计；真实 _chat 路径
        # 才会更新——测试 monkeypatch _chat 的 fake 路径无 usage，保持初始全 0
        self.last_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        self.total_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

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
        """POST /v1/chat/completions 返回 assistant 消息文本；可被测试覆盖。

        副作用：从响应 usage 字段记录 last_usage 并累计 total_usage
        （缺键补 0），stderr 打印单次/累计消耗（进 uvicorn 日志可查）。
        """
        if not self.api_key:
            raise LLMError(f"缺少 API key：未传入 api_key 且环境变量 {API_KEY_ENV} 未设置")
        payload = json.dumps(
            {
                "model": DEFAULT_MODEL,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "temperature": TEMPERATURE,
                "reasoning_effort": REASONING_EFFORT,
                "max_completion_tokens": max_tokens,
            },
            ensure_ascii=False,
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/v1/chat/completions",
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
            raise LLMError(f"MiniMax HTTP {exc.code}: {detail or exc.reason}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise LLMError(f"MiniMax 请求失败: {exc}") from exc
        if status != 200:
            raise LLMError(f"MiniMax HTTP {status}: {body[:500]}")
        try:
            data = json.loads(body)
            content = data["choices"][0]["message"]["content"]
            usage_raw = data.get("usage") or {}
            usage = {
                "prompt_tokens": usage_raw.get("prompt_tokens", 0),
                "completion_tokens": usage_raw.get("completion_tokens", 0),
                "total_tokens": usage_raw.get("total_tokens", 0),
            }
            self.last_usage = usage
            for key in self.total_usage:
                self.total_usage[key] += usage[key]
            print(f"[llm] usage: +{usage['total_tokens']} tokens "
                  f"(prompt {usage['prompt_tokens']} / completion {usage['completion_tokens']}); "
                  f"session total: {self.total_usage['total_tokens']}", file=sys.stderr)
            return content
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"MiniMax 响应结构不符: {body[:500]}") from exc
