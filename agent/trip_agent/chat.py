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
    "八要素清单（引导示例）：\n"
    "1. 出发地（可选：本地游/同城出行可不填，如：成都）；2. 出发日期（具体到日，如 2026-12-27）；"
    "3. 行程天数（如：5 天）；4. 同行人（成人/儿童/老人人数，如：两大一小）；"
    "5. 目的地（具体城市/地区，如：三亚）；"
    "6. 预算（可选：用户未提供则不追问，我按舒适档估算，如：8000）；"
    "7. 偏好（可选，如：海岛、美食、亲子、历史古迹）；"
    "8. 入住酒店（可选：客人已自订好的酒店名，如：北京王府井希尔顿）。\n"
    "相对日期推算：以用户消息上方首行\"今天：…（星期X）\"为唯一时间基准，"
    "把相对表述换算为具体 YYYY-MM-DD：\"下周六\"→即将到来的下个周六的日期；"
    "\"12月下旬\"→就近合理日（如 12-20）；\"月底\"→当月最后一天。"
    "禁止凭训练数据里的时间观念猜日期。\n"
    "追问策略：每轮最多追问 2-3 个缺失要素，友好口语化，一次问清；"
    "核心要素＝目的地、出发日期、行程天数、同行人；出发地、预算、偏好、入住酒店均为可选项——"
    "出发地非必问项，用户未提供时按本地游处理、不要反复追问出发地；"
    "预算为可选项，用户未提供时不要主动追问、按舒适档估算即可；"
    "入住酒店为可选项，且只给一次询问机会：本轮若仍在追问其它缺失要素，就顺带问一次"
    "\"酒店是否已经订好\"；若核心要素一次给齐、无需追问，就在友好确认要点时末尾补问一次"
    "\"酒店定了吗\"；两种情形合计最多问一次（更早轮次已问过就不再问），"
    "用户未提供或不作答一律视为未自订，此后不再追问、不得因此阻塞规划；"
    "当核心要素已齐时，不要再追问预算、偏好等可选项，"
    "改为友好确认要点并询问用户是否现在开始规划；"
    "\"当前需求状态\"里已确认的要素不要重复问；用户更正时以最新说法为准。\n"
    "patch 规则：只包含本轮新确认或修正的要素键（origin/destination/start_date/"
    "days/adults/children/elders/budget/preferences/hotel），已确认过的要素不要重复输出；"
    "用户要求去掉/取消/不限某个已填要素（如\"去掉预算限制\"\"不管预算\"\"不限天数\""
    "\"不指定酒店\"）时，该键输出 null 表示清除（如 {\"budget\": null}），"
    "清空全部偏好为 {\"preferences\": null}；清除后在回复里如实确认；"
    "只清除用户明确要求去掉的键，用户没提到的其他键绝对不要置 null"
    "（置错会把已确认信息抹掉并引发错误）。\n"
    "destination_vague 判定：本轮用户表达的目的地意向不是具体城市/地区名"
    "（例如\"暖和的地方\"\"小众一些\"\"随便哪里都行\"）时为 true；"
    "给出了具体城市/地区名则为 false。\n"
    "is_modification 判定：本轮用户消息是在**修改/调整行程内容**（换景点、改天数/"
    "日期/预算/人数、换酒店、加删偏好等）时为 true；纯寒暄（谢谢/好的/辛苦了）、"
    "提问咨询（门票多少钱/天气如何）、确认开始（开始/没问题/就这样）一律为 false。\n"
    "任何时候只输出一个 JSON 对象，不要输出任何其它文字："
    '{"reply": "给用户的回复", "patch": {...}, "destination_vague": false, '
    '"is_modification": false}'
)

PARSE_FAIL_REPLY = "AI 返回了无法解析的内容，请再发一次试试。"
CHAT_MAX_TOKENS = 8000
HISTORY_MAX_TURNS = 6
# 文字摘要上限：300-500 字中文约 1-1.6K token，留出余量避免被截断
SUMMARY_MAX_TOKENS = 2000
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
    偏好/否定规则（元素 {"text", "dest"}，可为空列表），服务层据此写入 KB；
    is_modification 为模型判定的"本轮是否在修改行程内容"（2026-12-24 新增，
    服务层透传 state 事件，前端据此在已出摘要的会话自动重生成摘要）。"""

    reply: str
    patch: dict
    candidates_needed: bool
    insight_patch: list[dict] = field(default_factory=list)
    is_modification: bool = False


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
    lines.append('输出格式：只输出 JSON {"reply": "...", "patch": {...}, '
                 '"destination_vague": bool, "is_modification": bool}')
    return "\n".join(lines)


def _default_llm() -> LLM:
    """api 服务层 LLM 懒构造工厂（monkeypatch `chat_mod._default_llm` 注入测试替身）。"""
    return LLM()


SUMMARY_SYSTEM = (
    "你是资深旅行规划师。用户的需求要素已确认完毕，请先给一份**文字行程方案摘要**，"
    "让用户在不开正式行程页的前提下，先看清这趟行程大致怎么走。\n"
    "必须按以下四个小节输出，小节标签原样保留，节与节之间空一行：\n"
    "【行程安排】每天独占一行，格式固定为「第 N 天：…」，且**每天那一行之间必须空一行**。"
    "以 3 天为例，该小节的精确形状是（空行不能省）：\n"
    "第 1 天：……\n"
    "\n"
    "第 2 天：……\n"
    "\n"
    "第 3 天：……\n"
    "每行说明当天主要去哪、节奏松紧；\n"
    "【住宿建议】一句话区域建议与理由；\n"
    "【预算思路】一句话（交通/住宿/餐饮/门票各占多少）；\n"
    "【需要尽快确认】1-2 条，每条独占一行（如门票放票时间、出发日期是否有效）。\n"
    "格式要求：全文必须使用简体中文，禁止繁体字（2026-12-26 修：MiniMax 生成旅游长文"
    "偶发繁体输出，20:14 会话实测）；纯中文自然语言，靠换行分段，禁止把所有内容挤成一段；"
    "不要输出 JSON，不要 Markdown 语法（# * ` 等一律不用），"
    "除上述小节标签外不要给内容加编号或符号前缀；总长控制在 300-500 字。\n"
    "事实要求：不得编造「已确认需求」与「最近对话」之外的事实；"
    "最近对话里用户明确做出的行程修正或调整（换景点、改安排、改预算等）**必须**"
    "落实到摘要中，即使它们没有出现在要素字段里；价格、天气、开放时间等无法确定时"
    "一律写「参考」「以实际为准」，不得给死数。"
)


def text_summary(state: RequirementState, llm: LLM,
                 history: list[dict] | None = None) -> str:
    """按已确认要素生成一段文字行程方案摘要（纯文本；不落 tripData、不生成页面）。

    与 chat_turn 的区别：这里要的是自然语言长文，故走 llm.complete_text（不做 JSON
    解析与修复重发）。LLMError / LLMParseError 一律上抛——由服务层映射成 503 人话提示，
    不吞错（避免用户看到"摘要已生成"却是空白）。

    history（2026-12-24 修）：最近对话。行程级修正（如"把长城改为长陵"）往往不落在
    要素字段里、只活在对话中——不传入就会出现"改了但新摘要照旧"（用户实测反馈）。
    旧摘要（role="summary"）不传入：避免模型锚定旧文照抄、丢掉新修正。
    """
    lines = [
        f"今天：{date.today().isoformat()}",
        f"已确认需求：{state.summary()}",
    ]
    msgs = [m for m in (history or []) if m.get("role") != "summary"]
    if msgs:
        lines.append("最近对话（其中用户做出的行程修正/调整必须在摘要中体现；"
                     "与已确认需求冲突时以最近对话为准）：")
        for m in msgs[-HISTORY_MAX_TURNS:]:
            speaker = "用户" if m.get("role") == "user" else "助手"
            lines.append(f"{speaker}：{m.get('content', '')}")
    lines.append("请按上述要求输出这段文字行程方案摘要。")
    return llm.complete_text(SUMMARY_SYSTEM, "\n".join(lines),
                             max_tokens=SUMMARY_MAX_TOKENS)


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
            is_modification=data.get("is_modification") is True,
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
