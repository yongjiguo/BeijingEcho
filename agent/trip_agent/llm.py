"""trip_agent.llm — MiniMax chat 客户端（OpenAI 兼容协议，TokenPlanPlus 订阅制）。

`LLM.complete_json` POST {base_url}/v1/chat/completions（国内端点
api.minimax.cn，model=MiniMax-M3.1-Flash，temperature=0.2 抑制采样方差，
max_completion_tokens 控制输出上限，超时 300s），取
choices[0].message.content；strip_fences 剥离 markdown ```json 围栏后
json.loads；解析失败时第二次调用带上 JSON 语法纠错提示（错误类型/位置/原文，
见 json_fix_note）重发一次；两次都失败再做一次确定性有界最小编辑（repair_json：
删多余右括号 / 按栈补缺失右括号，见该函数 docstring），仍救不回才抛 LLMParseError
（信息含两次原始输出片段，供编排层重试循环参考）。

MiniMax-M3.1-Flash thinking 默认开启：思考过程走 choices[0].message.reasoning_content，
最终答案在 choices[0].message.content——本客户端只取 content，解析逻辑
无需感知 reasoning_content。请求固定带 reasoning_effort=low（thinking
不可关闭，默认 max 深度会吃满输出预算，见 REASONING_EFFORT 注释）。MiniMax OpenAI 兼容端点对 response_format
（json_object）**实测静默忽略**（2026-12-19 探针：非法 type 亦返回 200，
且要求 markdown 包裹时加不加该字段输出一致）→ 不发该字段，JSON 约束由提示词、
语法纠错重发与解析层保证。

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
DEFAULT_MODEL = "MiniMax-M3.1-Flash"
API_KEY_ENV = "MINIMAX_API_KEY"

HTTP_TIMEOUT = 300
# 采样温度：结构类任务（完整 tripData JSON）对采样方差极敏感——2026-12-19 实测
# 同一条修订指令 4 次采样给出 3 种形态（budget 整块空对象 / 五类空明细 /
# 四类空+门票保留），其中两种不合规；另抓到两次 JSON 语法手误。原值 1.0 是
# 面向"编排创造性"设的，代价是每次输出都不一样；降到 0.2 让同一提示基本稳定，
# 只牺牲少量文案多样性（0.0 亦被端点接受，但更易复读）。
TEMPERATURE = 0.2
DEFAULT_MAX_TOKENS = 16000
# M3.1-Flash / M4 同属 always-thinks 系列，thinking 不可关闭（disabled 返回
# 400），五档 low/medium/high/xhigh/max。
# 默认 max 深度下编排类请求 reasoning_tokens 会吃满 max_completion_tokens
# 预算导致 content 为空（实测 8000 thinking tokens ~107s → 120s 超时），
# 固定 low 档（简单任务 thinking 可降至 ~50 tokens）。
REASONING_EFFORT = "low"
_SNIPPET = 200  # LLMParseError 中两次原始输出的片段长度
_EXCERPT = 60   # 语法纠错提示中出错位置前后各取的字符数
_REPAIR_WINDOW = 200  # 括号兜底的候选窗口（以 exc.pos 为中心，按离出错位置由近到远试删）


# 语法层加固：解析失败后的第二次调用带上"错在哪 + 原文 + 修正要求"，不再原样重发。
# 2026-12-19 两次独立实证：① `"duration":120分钟"`（值缺左引号）导致整段 6388 字符
# 输出作废；② 一次修订重试的两次输出均语法坏 → 白烧 29,931 tokens 无产出。
JSON_FIX_NOTE = (
    "\n\n【上一次输出无法解析为 JSON，请修正后重新只输出一个 JSON 对象】\n"
    "解析错误：{err}（第 {pos} 个字符附近）\n"
    "出错位置原文：{excerpt}\n"
    "修正要求：所有字符串值必须用双引号完整包裹（例如 \"120分钟\"，不能写成 120分钟\"）；"
    "不要输出任何解释文字、注释或 markdown 围栏。"
)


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


def json_fix_note(text: str, exc: json.JSONDecodeError) -> str:
    """JSON 语法纠错提示：错误类型 + 出错位置 + 出错原文（供解析失败后的重发调用）。

    text 须为已剥围栏的待解析文本（exc.pos 相对同一串）。换行压成空格以便回灌。
    """
    start = max(0, exc.pos - _EXCERPT)
    excerpt = text[start:exc.pos + _EXCERPT].replace("\n", " ")
    return JSON_FIX_NOTE.format(err=exc.msg, pos=exc.pos, excerpt=excerpt)


def _missing_closers(text: str) -> str:
    """扫描未闭合的 { / [ 栈，返回按序补齐所需的右括号串（都闭合时为空串）。

    跳过字符串字面量内的括号——它们在双引号里不算结构符号。
    """
    stack = []
    in_str = False
    esc = False
    for ch in text:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append(ch)
        elif ch in "}]" and stack:
            stack.pop()
    return "".join("}" if c == "{" else "]" for c in reversed(stack))


def repair_json(text: str, exc: json.JSONDecodeError):
    """有界最小编辑兜底：删掉出错位置附近多余的右括号，或按未闭合栈补右括号。

    背景（2026-12-19 实测根因）：7 次真实输出中 4 次在 days→hotels 边界多吐一个
    `}`（尾部形如 `..."}}]}],`，正确应为 `..."}}]}],`），使整段 ~6.5KB 输出作废、
    触发 LLMParseError → 评审提交 503。该手误是单字符级的，且 JSONDecodeError.pos
    精确指向它（4/4 均 pos=6125），故在"两次解析都失败"后做确定性最小编辑——能救回
    就不抛错，也不再白烧一次模型调用。

    只做两类有界（单点、可解释）编辑：
      (a) 删除 exc.pos ±_REPAIR_WINDOW 窗口内的一个右括号，按离出错位置由近到远试
          —— 治「多一个」；
      (b) 在末尾按未闭合括号栈补齐右括号 —— 治「少一个 / 被截断」。
    逐个候选 json.loads，第一个成功即返回；全失败返回 None（调用方仍抛 LLMParseError）。

    返回解析结果（任意 JSON 值）；本函数不做语义校验，由调用方的 validate 把关。
    """
    positions = sorted(
        range(max(0, exc.pos - _REPAIR_WINDOW), min(len(text), exc.pos + _REPAIR_WINDOW)),
        key=lambda k: abs(k - exc.pos),
    )
    for i in positions:
        if text[i] not in "}]":
            continue
        try:
            return json.loads(text[:i] + text[i + 1:])
        except json.JSONDecodeError:
            continue
    closers = _missing_closers(text)
    if closers:
        try:
            return json.loads(text + closers)
        except json.JSONDecodeError:
            pass
    return None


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
        """对话并解析为 dict；解析失败按"错误回灌"重发一次，仍失败做括号兜底。

        第二次调用带上 JSON_FIX_NOTE（错误类型 + 出错位置 + 出错原文 + 双引号要求），
        取代此前的"原参数原样重发"——盲掷式重发在长输出上命中率不足（实测有整轮
        两次输出均语法坏、白烧 29,931 tokens 的案例）。

        两次都解析失败时，先做一次确定性有界最小编辑（repair_json）：多/少一个右括号
        这类单字符手误（实测 days→hotels 边界最常见）直接救回，不再抛 LLMParseError
        （线上表现即评审提交 503）。救不回才抛，抛出的信息含两次原始输出片段。
        """
        first = self._chat(system, user, max_tokens)
        cleaned = strip_fences(first)
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError as exc:
            fix_note = json_fix_note(cleaned, exc)
        second = self._chat(system, user + fix_note, max_tokens)
        cleaned_second = strip_fences(second)
        try:
            return json.loads(cleaned_second)
        except json.JSONDecodeError as exc:
            repaired = repair_json(cleaned_second, exc)
            if repaired is not None:
                print(f"[llm] warn: 第二次输出 JSON 语法坏，已按有界最小编辑兜底"
                      f"（{exc.msg} @ {exc.pos}）", file=sys.stderr)
                return repaired
            raise LLMParseError(
                "两次 JSON 解析均失败；"
                f"第一次输出片段: {first[:_SNIPPET]!r}；"
                f"第二次输出片段: {second[:_SNIPPET]!r}"
            ) from None

    def complete_text(self, system: str, user: str,
                      max_tokens: int = DEFAULT_MAX_TOKENS) -> str:
        """对话并返回纯文本（不做 JSON 解析、不做修复重发）。

        用于「文字摘要」这类本来就该是自然语言长文的输出：套 complete_json 只会因为
        解析失败白烧一次重发。副作用同 _chat（last_usage / total_usage 记账）。
        """
        return self._chat(system, user, max_tokens)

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
