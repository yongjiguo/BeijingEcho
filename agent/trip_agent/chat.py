"""trip_agent.chat — N1 对话节点：多轮旅行要素收集。

chat_turn 固定顺序组装 user prompt（首行日期锚点"今天：YYYY-MM-DD（星期X）"
作相对日期推算基准 → state.summary() 需求摘要 → 最近 6 条 history（旧→新）
→ 本轮用户消息 → JSON 输出格式要求）→ llm.complete_json(N1_SYSTEM, prompt)
→ 返回 ChatTurnResult。

职责边界：chat_turn **不应用 patch**——状态写入一律由服务层经
RequirementState.apply_patch 完成（单一写入口）；也 **不采信 LLM 的"齐了"**
——ready 以状态机 is_ready() 为准。candidates_needed = destination 仍缺失
且 LLM 判定 destination_vague（用户意向非具体城市/地区，如"暖和的地方"）
→ 上层据此触发 N2 目的地候选推荐。

LLMError / LLMParseError 兜底：按错误类型返回如实文案（LLMError 透出
截断后的真实错误原因 + 额度/网络排查提示；LLMParseError 与非 dict 输出
提示重发）+ 空 patch + candidates_needed=False，不向上抛出。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from .llm import LLM, LLMError, LLMParseError
from .requirement import RequirementState

N1_SYSTEM = (
    "你是旅行规划要素收集助手，通过多轮友好口语化的对话，帮用户把旅行需求聊清楚。\n"
    "七要素清单（引导示例）：\n"
    "1. 出发地（可选：本地游/同城出行可不填，如：成都）；2. 出发日期（具体到日，如 2026-12-27）；"
    "3. 行程天数（如：5 天）；4. 同行人（成人/儿童/老人人数，如：两大一小）；"
    "5. 目的地（具体城市/地区，如：三亚）；"
    "6. 预算（可选：用户未提供则不追问，我按舒适档估算，如：8000）；"
    "7. 偏好（可选，如：海岛、美食、亲子、历史古迹）。\n"
    "相对日期推算：以用户消息上方首行\"今天：…（星期X）\"为唯一时间基准，"
    "把相对表述换算为具体 YYYY-MM-DD：\"下周六\"→即将到来的下个周六的日期；"
    "\"12月下旬\"→就近合理日（如 12-20）；\"月底\"→当月最后一天。"
    "禁止凭训练数据里的时间观念猜日期。\n"
    "追问策略：每轮最多追问 2-3 个缺失要素，友好口语化，一次问清；"
    "核心要素＝目的地、出发日期、行程天数、同行人；出发地、预算、偏好均为可选项——"
    "出发地非必问项，用户未提供时按本地游处理、不要反复追问出发地；"
    "预算为可选项，用户未提供时不要主动追问、按舒适档估算即可；"
    "当核心要素已齐时，不要再追问预算、偏好等可选项，"
    "改为友好确认要点并询问用户是否现在开始规划；"
    "\"当前需求状态\"里已确认的要素不要重复问；用户更正时以最新说法为准。\n"
    "patch 规则：只包含本轮新确认或修正的要素键（origin/destination/start_date/"
    "days/adults/children/elders/budget/preferences），已确认过的要素不要重复输出。\n"
    "destination_vague 判定：本轮用户表达的目的地意向不是具体城市/地区名"
    "（例如\"暖和的地方\"\"小众一些\"\"随便哪里都行\"）时为 true；"
    "给出了具体城市/地区名则为 false。\n"
    "任何时候只输出一个 JSON 对象，不要输出任何其它文字："
    '{"reply": "给用户的回复", "patch": {...}, "destination_vague": false}'
)

PARSE_FAIL_REPLY = "AI 返回了无法解析的内容，请再发一次试试。"
CHAT_MAX_TOKENS = 8000
HISTORY_MAX_TURNS = 6
WEEKDAY_CN = ["一", "二", "三", "四", "五", "六", "日"]

# 偏好/否定信号词（对话中自动沉淀为偏好规则，brief「否定/偏好信号」）：
# 多字词优先，避免"别"误命中"特别/告别"、"不"误命中"不错"等中性词；
# "不能吃/不太能吃"等覆盖"我不能吃辣""不太能吃辣"的饮食忌口表达。
_INSIGHT_SIGNALS = (
    "不吃", "不喝", "不要", "不喜欢", "不推荐", "别推荐",
    "不能吃", "不能喝", "不太能吃", "不太能喝",
    "避免", "忌口", "忌吃", "禁止", "讨厌", "过敏", "偏好", "喜欢",
)
_INSIGHT_CLAUSE_SPLIT = re.compile(r"[，,。.；;！!？?\n]")
# 正反问句式（A 不 A：要不要／喜不喜欢／去不去）是询问而非偏好表达，
# 单靠子串会误命中"不要""喜欢"，故整句跳过不沉淀。
_INSIGHT_ANOTA = re.compile(r"([\u4e00-\u9fff])不\1")


@dataclass
class ChatTurnResult:
    """一轮 N1 对话产物（Task 5 服务层消费）：reply 展示、patch 待服务层应用、
    candidates_needed 触发 N2 候选推荐；insight_patch 为本轮从用户话语抽取的
    偏好/否定规则（元素 {"text", "dest"}，可为空列表），服务层据此写入 KB。"""

    reply: str
    patch: dict
    candidates_needed: bool
    insight_patch: list[dict] = field(default_factory=list)


def _extract_insight_patch(user_message: str, dest: str | None = None) -> list[dict]:
    """从用户话语抽取偏好/否定规则：命中信号词的分句沉淀为 {"text", "dest"}。

    仅依赖用户话语（不依赖 LLM），故解析失败/外呼失败路径同样可沉淀。
    正反问（"要不要""喜不喜欢"）是询问句，整句跳过，避免把中性/疑问表达误当偏好。
    """
    text = (user_message or "").strip()
    if not text:
        return []
    patches: list[dict] = []
    for clause in _INSIGHT_CLAUSE_SPLIT.split(text):
        clause = clause.strip()
        if not clause or _INSIGHT_ANOTA.search(clause):
            continue
        if any(sig in clause for sig in _INSIGHT_SIGNALS):
            patches.append({"text": clause, "dest": dest or ""})
    return patches


def build_user_prompt(state: RequirementState, history: list[dict],
                      user_message: str) -> str:
    """固定顺序组装 user prompt：日期锚点 → 状态摘要 → 最近 6 条 history（旧→新）
    → 本轮消息 → 输出格式要求。"""
    today = date.today()
    lines = [
        f"今天：{today.isoformat()}（星期{WEEKDAY_CN[today.weekday()]}）",
        f"当前需求状态：{state.summary()}",
        "最近对话：",
    ]
    for msg in list(history)[-HISTORY_MAX_TURNS:]:
        speaker = "用户" if msg.get("role") == "user" else "助手"
        lines.append(f"{speaker}：{msg.get('content', '')}")
    lines.append(f"用户：{user_message}")
    lines.append('输出格式：只输出 JSON {"reply": "...", "patch": {...}, "destination_vague": bool}')
    return "\n".join(lines)


def _default_llm() -> LLM:
    """api 服务层 LLM 懒构造工厂（monkeypatch `chat_mod._default_llm` 注入测试替身）。"""
    return LLM()


def chat_turn(state: RequirementState, history: list[dict],
              user_message: str, llm: LLM) -> ChatTurnResult:
    """N1 单轮：组装 prompt → LLM 抽取 → 返回结果。

    不应用 patch（服务层经 apply_patch 单一写入口）、不抛 LLM 异常
    （按错误类型兜底为如实文案 + 空 patch）。
    """
    prompt = build_user_prompt(state, history, user_message)
    insight_patch = _extract_insight_patch(user_message, state.destination)
    try:
        data = llm.complete_json(N1_SYSTEM, prompt, max_tokens=CHAT_MAX_TOKENS)
        if not isinstance(data, dict):
            return ChatTurnResult(reply=PARSE_FAIL_REPLY, patch={},
                                  candidates_needed=False,
                                  insight_patch=insight_patch)
        patch = data.get("patch")
        return ChatTurnResult(
            reply=str(data.get("reply") or ""),
            patch=dict(patch) if isinstance(patch, dict) else {},
            candidates_needed=(
                "destination" in state.missing_core()
                and data.get("destination_vague") is True
            ),
            insight_patch=insight_patch,
        )
    except LLMError as e:
        reason = str(e)[:120]
        reply = (f"AI 服务调用失败：{reason}。"
                 "常见原因是 token 额度用尽或网络异常，请检查 MiniMax 额度后重试。")
        return ChatTurnResult(reply=reply, patch={}, candidates_needed=False,
                              insight_patch=insight_patch)
    except LLMParseError:
        return ChatTurnResult(reply=PARSE_FAIL_REPLY, patch={},
                              candidates_needed=False,
                              insight_patch=insight_patch)
