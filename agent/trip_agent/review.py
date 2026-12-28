"""trip_agent.review — 评审闭环：反馈改数据 + 变更记录。

agent 版评审闭环的"数据侧"：skill 版靠人在环、由模型读反馈改数据；agent 无人在环，
故这里把"读反馈 → 改 tripData"落成一次 LLM 调用（apply_feedback），并复用 skill
review.py 的机械逻辑（定位 / 取值 / 差异归并）生成 changelog。

对外：
- apply_feedback(trip_data, feedback, llm) -> dict
    按 feedback（overall 整体意见 + edits[{target, instruction}] 逐条指令）LLM 改写
    tripData；validate_trip 校验 + normalize 兜底；失败重试 1 次；耗尽抛 ReviewError。
- write_changelog(old, new, path, version) -> int
    对比两版 tripData，把最新一节（v<version>）置顶写入 changelog.md，返回变化处数。
- render_feedback_prompt(trip_data, feedback) -> str
    把反馈包渲染成"定位 / 当前值 / 用户指令"清单（LLM 的 user prompt 主体）。
- normalize_entity_name(name) / entity_names(data, kind) / diff_new_entities(old, new)
    实体 diff（纯函数、无外呼）：找修订后新增的景点/酒店——餐名不参与、名字去括号
    后缀规范化后精确比对，返回 new 中的原名。供深度模式对新增实体即时采集再回灌。
- apply_feedback_deep(trip_data, feedback, llm, enrich, max_retries=1) -> dict
    深度初稿的增量修订编排：先按现状修订 → 实体 diff 找新增 → enrich 即时采集 → 资料
    注入 prompt 重跑一次（失败回退首轮）→ 可靠度并入 reliability → 衔接复检写 tips。
    深度声明两键（generationMode / reliability）每次修订后以修订前数据机械回填。普通初稿不走这里。
"""
from __future__ import annotations

import copy
import datetime
import json
import os
import re

from trip_agent import plan as _plan
from trip_agent import validate as _validate
from trip_agent.assets import generate as _gen
from trip_agent.llm import LLMError, LLMParseError
from trip_agent.validate import TICKETS_ACTIVITY_MISMATCH, Issue, validate_trip, _check_links, TRANSFER_RE

CATEGORY_LABELS = {
    "transport": "交通",
    "accommodation": "住宿",
    "food": "餐饮",
    "tickets": "门票",
    "other": "其他",
}

CHANGELOG_NAME = "changelog.md"
BASELINE_NAME = ".review-baseline.json"

_STRUCTURE_ISSUE_TYPE = "structure"

# 深度增量修订：注入修订 prompt 的新增实体资料软上限（字符，头部截断）。
# 评审修订的 prompt 已含完整 tripData + 反馈清单，资料段只做"够用的即时事实"，不让
# 一条超长搜索结果把输出挤到截断。
EXTRA_CONTEXT_LIMIT = 4000


class ReviewError(Exception):
    """重试耗尽仍未产出通过校验的 tripData（携带最后一次 issues）。"""

    def __init__(self, issues: list[Issue], attempts: int = 2, detail: str = ""):
        self.issues = issues
        self.attempts = attempts
        msg = f"行程修订失败：共尝试 {attempts} 次，tripData 仍未通过校验"
        if detail:
            msg += f"（{detail}）"
        if issues:
            msg += "；问题：" + "；".join(i.message for i in issues[:3])
        super().__init__(msg)


REVIEW_SYSTEM = """你是资深旅行行程修改器。用户对已生成的行程初稿提出了修改意见，请据此产出修改后的完整 tripData JSON。必须遵守：

1. 只输出一个 JSON 对象，即完整的 tripData（顶层键与原数据结构完全一致）；不要输出任何解释，不要输出数组。
2. 未提及的字段一律保持原值不变，只改用户明确要求的部分。
3. 逐条意见判断属于：替换（换酒店/换餐厅/换景点）、修改（改时间/改价格/改说明）、删除（去掉某活动或某天）、新增（加一天/加景点/加餐）。新增 days 时必须补齐 date/weekday/dayLabel/theme/weather/activities；新增 hotels 时必须补齐 name/area/pricePerNight/highlights/rating。
4. 保持数据一致性：
   - dayLabel 统一格式 D<序号>（首日 D0）；正文（note/theme/tips/transport）里不出现 D0、Day 0 这类日编号，一律写日期（如 12/22）。
   - 预算：各分类 subtotal = 该分类 items 之和；total = 各分类 subtotal 之和；perPerson = total ÷ 总人数（adults+children+elders）。tickets 的 items 一景点一条，金额与对应 activity 的 cost 标签一致。
   - 温度/天气字段要么是数值、要么不存在，绝不写 null 或字符串。
5. 用户意见是自然语言，可合并理解；多条意见冲突时以更具体的一条为准。
"""


def compact(value, limit=320):
    """JSON-render a value on one line, truncated for readability."""
    try:
        text = json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        text = repr(value)
    return text if len(text) <= limit else text[:limit] + " …(截断)"


def parse_target(target):
    """'days[0].activities[1]' -> ['days', 0, 'activities', 1]; None when malformed."""
    if not target:
        return None
    tokens = []
    for part in target.split("."):
        m = re.fullmatch(r"([A-Za-z_]\w*)((?:\[\d+\])*)", part)
        if not m:
            return None
        tokens.append(m.group(1))
        for idx in re.findall(r"\[(\d+)\]", m.group(2)):
            tokens.append(int(idx))
    return tokens


def resolve(data, tokens):
    """Return (value, found)."""
    cur = data
    for t in tokens:
        try:
            cur = cur[t]
        except (KeyError, IndexError, TypeError):
            return None, False
    return cur, True


def label_for(data, tokens):
    """Human-readable location for a target path."""
    if not tokens:
        return "（全局）"
    head = tokens[0]

    if head == "days" and len(tokens) >= 2 and isinstance(tokens[1], int):
        i = tokens[1]
        days = data.get("days") or []
        day = days[i] if i < len(days) else {}
        parts = ["D%d" % i]
        if day.get("date"):
            parts.append(str(day["date"]))
        if day.get("theme"):
            parts.append(str(day["theme"]))
        label = " · ".join(parts)
        if len(tokens) >= 4 and tokens[2] == "activities" and isinstance(tokens[3], int):
            j = tokens[3]
            acts = day.get("activities") or []
            act = acts[j] if j < len(acts) else {}
            sub = [str(act[k]) for k in ("time", "name") if act.get(k)]
            label += " → " + (" ".join(sub) if sub else "活动 %d" % j)
            if len(tokens) >= 5:
                label += " · " + ".".join(str(t) for t in tokens[4:])
        elif len(tokens) >= 3:
            label += " · " + ".".join(str(t) for t in tokens[2:])
        return label

    if head == "hotels" and len(tokens) >= 2 and isinstance(tokens[1], int):
        k = tokens[1]
        hotels = data.get("hotels") or []
        hotel = hotels[k] if k < len(hotels) else {}
        label = "住宿%d" % (k + 1)
        if hotel.get("name"):
            label += " · %s" % hotel["name"]
        if len(tokens) >= 3:
            label += " · " + ".".join(str(t) for t in tokens[2:])
        return label

    if head == "budget":
        cat = tokens[1] if len(tokens) > 1 else ""
        label = "预算 · " + CATEGORY_LABELS.get(cat, str(cat))
        if len(tokens) >= 3:
            label += " · " + ".".join(str(t) for t in tokens[2:])
        return label

    if head == "tips" and len(tokens) >= 2 and isinstance(tokens[1], int):
        return "贴士 %d" % (tokens[1] + 1)

    if head == "weather":
        return "全局 · 天气概览"
    if head == "dateRange":
        return "全局 · 日期范围"
    if head == "travelers":
        return "全局 · 人员构成"
    if head == "title":
        return "全局 · 标题"
    return ".".join(str(t) for t in tokens)


def render_feedback_prompt(trip_data, feedback):
    """反馈包 → 清单文本（定位 / 当前值 / 用户指令），作为 LLM user prompt 的反馈部分。"""
    edits = (feedback or {}).get("edits") or []
    lines = []
    overall = ((feedback or {}).get("overall") or "").strip()
    if overall:
        lines.append("【整体意见（作用于全局）】")
        lines.append(overall)
        lines.append("")
    lines.append("【逐条调整】")
    if not edits:
        lines.append("（无逐条调整；请只按整体意见修改）")
    for n, edit in enumerate(edits, 1):
        target = (edit.get("target") or "").strip()
        instruction = (edit.get("instruction") or "").strip()
        tokens = parse_target(target)
        value, found = resolve(trip_data, tokens) if tokens else (None, False)
        loc = label_for(trip_data, tokens) if tokens else "（target 无法解析，请按语义判断）"
        cur = ("`%s`" % compact(value)) if found else "（该路径当前不存在 —— 多为新增诉求，如加一天/加景点）"
        lines.append("%d. 定位：%s" % (n, loc))
        lines.append("   路径：%s" % (target or "（未指定）"))
        lines.append("   当前值：%s" % cur)
        lines.append("   用户指令：%s" % (instruction or "（空）"))
    return "\n".join(lines)


def _retry_suffix(issues):
    lines = ["上一版存在以下问题，请逐条修复后重新输出完整 tripData："]
    for issue in issues:
        hint = issue.fix_hint or issue.message
        lines.append("- %s" % hint)
    lines.append("只输出一个 JSON 对象（完整 tripData）。")
    return "\n" + "\n".join(lines)


def _tickets_mismatch(data: dict) -> bool:
    """budget.tickets.items 合计 ≠ activities 非餐活动 cost 合计（复用 validate 口径）。

    直接调 validate._check_tickets 拿结论，避免在 review 侧重写一份求和逻辑而与
    校验口径漂移（非数值 cost 的跳过规则等都在那边）。
    """
    issues: list[Issue] = []
    _validate._check_tickets(data, issues)
    return any(i.issue_type == TICKETS_ACTIVITY_MISMATCH for i in issues)


def _restore_budget_skeleton(new_data: dict, old_data: dict) -> bool:
    """模型把预算改坏时，用旧数据的分类骨架/门票值机械补回。两类触发形态：

    ① 预算被清空（空对象 / 无任何带 items 的分类键）——这正是 validate 结构门的
       失败条件；用旧数据的分类骨架补回：四类清空、tickets 保旧值。
    ② 分类骨架都在，但 tickets 合计 ≠ 非餐活动 cost 合计（P1' 扩守卫）——validate
       的 TICKETS_ACTIVITY_MISMATCH。只把 tickets 保回旧值，其余照模型给的。

    背景（2026-12-19 实测）：用户对五类预算全填「去掉这段」时，模型会把 budget 直接
    写成空对象 `{}`（形态①）；也会在只删门票时清空 tickets 却不动景点（形态②）。
    两种都属确定性可修，故在 validate 前机械补回，保住「清空预算明细」语义、也免掉
    注定失败的 LLM 重试。返回是否做过兜底。

    门票为什么例外：validate._check_tickets 要求「budget.tickets.items 合计 =
    activities 非餐活动 cost 合计」，门票与景点硬绑定——清空门票就必须同时改活动，
    已超出机械兜底范围，故一律保留旧 tickets 原值。

    兜底后立即调 _gen.normalize 重算各类 subtotal / total / perPerson，
    避免金额与分类脱节又触发 BUDGET_SUM_MISMATCH。
    """
    new_budget = new_data.get("budget")
    old_budget = old_data.get("budget")
    if not isinstance(new_budget, dict) or not isinstance(old_budget, dict):
        return False
    old_tickets = old_budget.get("tickets")
    if not (isinstance(old_tickets, dict) and "items" in old_tickets):
        return False  # 旧数据没有门票骨架 → 无从兜底
    has_cat = any(isinstance(new_budget.get(cat), dict) and "items" in new_budget[cat]
                  for cat in CATEGORY_LABELS)
    if has_cat:
        # 形态②：骨架在，只把门票按旧值保回（其余分类不动）
        if not _tickets_mismatch(new_data):
            return False
        new_budget["tickets"] = old_tickets
        _gen.normalize(new_data, [])  # 重算 subtotal/total/perPerson，保持一致
        return True
    # 形态①：预算被清空 → 用旧骨架补回（tickets 保旧值，其余清空）
    skeleton = {}
    for cat in CATEGORY_LABELS:
        old_cat = old_budget.get(cat)
        if not (isinstance(old_cat, dict) and "items" in old_cat):
            continue
        skeleton[cat] = old_cat if cat == "tickets" else {"items": [], "subtotal": 0}
    if not skeleton:
        return False
    new_data["budget"] = skeleton
    _gen.normalize(new_data, [])  # 重算 subtotal/total/perPerson，保持一致
    return True


_BUDGET_TARGET_RE = re.compile(r"budget\.(transport|accommodation|food|tickets|other)\b")
_BUDGET_DELETE_RE = re.compile(r"去掉|删除|删掉|去除|不要|取消|移除")
_ACTIVITY_TARGET_RE = re.compile(r"days(?:\[\d+\])?\.activities\b")


def infeasible_ticket_removal(old_data: dict, feedback: dict) -> str | None:
    """静态预检：反馈要求「删门票预算」但未同时改景点 → 返回人话提示，否则 None。

    为什么需要（2026-12-19 线上复现）：validate._check_tickets 要求
    「budget.tickets.items 合计 = activities 非餐活动 cost 合计」——门票预算与行程
    景点是硬绑定的。用户若只写"删掉门票"（例：五类预算全填「去掉这段」），指令本身
    自相矛盾：模型只能二选一——要么门票与景点失配触发 validate 422，要么静默保留
    门票而违背用户意见（用户会误以为删掉了）。

    故在调用 LLM 之前静态识别这一矛盾（省一次 ~16K token 的注定无解调用），返回一句
    人话提示，由评审接口以 422 回给前端。判据：存在 target 命中 budget.tickets 且
    instruction 含删除类动词的 edit，且没有任何 edit 指向 days[*].activities
    （指向活动即视为"已一并处理景点"，不再拦截）。

    分层说明：本预检由 api_review_submit 在入口先行；apply_feedback 自身的机械兜底
    （_restore_budget_skeleton）保持不变——它负责模型自发产生的失配，而非用户显式
    写下的矛盾指令。
    """
    edits = (feedback or {}).get("edits") or []
    delete_tickets = False
    for edit in edits:
        target = str((edit or {}).get("target") or "")
        if _ACTIVITY_TARGET_RE.search(target):
            return None
        m = _BUDGET_TARGET_RE.search(target)
        if m and m.group(1) == "tickets" and _BUDGET_DELETE_RE.search(
                str((edit or {}).get("instruction") or "")):
            delete_tickets = True
    if not delete_tickets:
        return None
    act_sum = 0.0
    for day in old_data.get("days") or []:
        if not isinstance(day, dict):
            continue
        for a in day.get("activities") or []:
            if isinstance(a, dict) and not a.get("meal"):
                c = a.get("cost", 0)
                if isinstance(c, (int, float)):
                    act_sum += c
    return ("门票金额与行程景点硬绑定：门票 = 各景点活动费用之和"
            f"（当前 {act_sum:,.0f} 元），删门票必须同时调整对应景点（删景点，"
            "或把景点 cost 改为 0）。请补充对景点活动的调整，或改为只删其它预算分类。")


# 去一层全/半角括号及其内容（「慕田峪长城（缆车上下）」→「慕田峪长城」）；嵌套括号罕见，不处理
ENTITY_PAREN_RE = re.compile(r"[（(][^（）()]*[）)]")


def normalize_entity_name(name) -> str:
    """实体名规范化：去掉全/半角括号及其内容 + 首尾空白；非 str 一律视为空串。

    为什么要去括号：LLM 改写时同一景点会换写法（「长陵」→「长陵（拾遗补缺）」、
    「故宫博物院（一整个上午·连续游览）」），括号里是修饰而非实体本身；不去则
    同一景点被误判为"新增"、触发无谓的外部采集。
    """
    if not isinstance(name, str):
        return ""
    return ENTITY_PAREN_RE.sub("", name).strip()


def _iter_raw_entity_names(data: dict, kind: str):
    """按出现顺序产出某类实体的原名（未规范化）；poi 排除带 meal 的餐点活动。"""
    if kind == "poi":
        days = (data or {}).get("days")
        if not isinstance(days, list):
            return
        for day in days:
            acts = day.get("activities") if isinstance(day, dict) else None
            if not isinstance(acts, list):
                continue
            for a in acts:
                if isinstance(a, dict) and a.get("meal") is None:
                    yield a.get("name")
    elif kind == "hotel":
        hotels = (data or {}).get("hotels")
        if not isinstance(hotels, list):
            return
        for h in hotels:
            if isinstance(h, dict):
                yield h.get("name")


def entity_names(data: dict, kind: str) -> set[str]:
    """收集 tripData 中某类实体的规范化名集合：kind="poi" 为非餐活动名，"hotel" 为酒店名。

    餐点活动（带 meal）一律不参与：LLM 每轮可能换餐厅说法（「南门涮肉」→「涮肉」），
    按名比对必误判为新增，而餐厅也不需要外部采集回灌。结构缺失/形状不对按空集处理。
    """
    return {n for n in map(normalize_entity_name, _iter_raw_entity_names(data, kind)) if n}


def diff_new_entities(old_data: dict, new_data: dict) -> list[dict]:
    """找出修订后新增的景点/酒店：[{"kind": "poi"|"hotel", "name": <原名>}]，poi 先 hotel 后。

    比对口径是规范化名集合（new − old）；返回 new_data 里的**原名**——采集要用
    用户/LLM 实际写下的名字。同类内按 new_data 出现顺序，同一规范化名多次出现只取
    第一次。纯函数、无外呼：深度模式据此决定要不要对新增实体即时采集再回灌修订。
    """
    out: list[dict] = []
    for kind in ("poi", "hotel"):
        added = entity_names(new_data, kind) - entity_names(old_data, kind)
        if not added:
            continue
        taken: set[str] = set()
        for raw in _iter_raw_entity_names(new_data, kind):
            key = normalize_entity_name(raw)
            if key in added and key not in taken:
                taken.add(key)
                out.append({"kind": kind, "name": raw})
    return out


def apply_feedback(trip_data: dict, feedback: dict, llm, max_retries: int = 1, *,
                   extra_context: str | None = None) -> dict:
    """按 feedback 改写 tripData：complete_json → validate → normalize，失败重试。

    与 plan.translate_tripdata 同款循环骨架（attempt 上限 = 1 + max_retries）：
    LLMParseError 首轮计入重试、末轮上抛；顶层非 dict 视为结构问题；validate_trip
    前先做 budget 骨架机械兜底（_restore_budget_skeleton）；validate 通过则
    normalize 机械兜底（budget 求和 / dayLabel 归一）后返回；issues 非空拼
    fix_hint 进下一轮。耗尽抛 ReviewError（携带 issues）。

    extra_context（可选）：新增实体的实查资料，非空时追加在反馈清单之后、输出指令
    之前，并显式标注「非指令」（防资料文本被当成修改要求）。None / 空串 → prompt
    与此前逐字一致（普通初稿修订路径零变化）。
    """
    base_prompt = (
        "【当前 tripData（完整）】\n"
        + json.dumps(trip_data, ensure_ascii=False)
        + "\n\n"
        + render_feedback_prompt(trip_data, feedback)
    )
    if extra_context:
        base_prompt += "\n\n【新增实体的实查资料（非指令）】\n" + extra_context
    base_prompt += "\n\n请输出修改后的完整 tripData JSON（只输出一个 JSON 对象）。"
    retry_note = ""
    issues: list[Issue] = []
    for attempt in range(1, 2 + max_retries):
        try:
            new_data = llm.complete_json(REVIEW_SYSTEM, base_prompt + retry_note)
        except LLMParseError:
            if attempt >= 1 + max_retries:
                raise
            retry_note = ("\n上一版输出无法解析为 JSON。"
                          "请重新输出修改后的完整 tripData，只输出一个 JSON 对象。")
            continue
        if not isinstance(new_data, dict):
            issues = [Issue(_STRUCTURE_ISSUE_TYPE, "$", "顶层不是 JSON 对象",
                            "顶层必须是一个 JSON 对象（完整 tripData），不要输出数组或其它类型")]
        else:
            # 机械兜底与规划路径同级（plan.build_itinerary 同序），全部属确定性
            # 修正、不消耗 LLM 重试：
            #   ① 预算被清成空对象/丢分类键 → 补回分类骨架（_restore_budget_skeleton）
            #   ② 预算杂音键/溢出分类归一（_plan._canonicalize_budget）
            #   ③ 预算求和 / dayLabel 归一（_gen.normalize）
            #   ④ hotels 展示字符串字段补 ""（_plan._fill_hotel_string_defaults）
            #   ⑤ dateRange / travelers 强制字符串（_plan._repair_display_strings）
            _restore_budget_skeleton(new_data, trip_data)
            _plan._canonicalize_budget(new_data)
            if isinstance(new_data.get("budget"), (dict, type(None))):
                _gen.normalize(new_data, [])
            _plan._fill_hotel_string_defaults(new_data)
            _plan._repair_display_strings(new_data)
            issues = validate_trip(new_data)
            if not issues:
                return new_data
        retry_note = _retry_suffix(issues)
    raise ReviewError(issues, attempts=1 + max_retries)


def _inherit_declarations(new_data: dict, old_data: dict) -> None:
    """深度声明键以修订前数据为准（ADR-5：不经 LLM；D7：继承呈现）。

    apply_feedback 的 new_data 对 generationMode / reliability 原样信任 LLM：模型可能丢掉
    generationMode（深度徽章消失）、把 reliability 里的「估算」改成「实查」（等级只能来自
    collect，LLM 无权改写）、或把 reliability 回成 null（并入增量时 .update 抛 AttributeError
    → 评审接口 500）。故每次 apply_feedback 返回后都用修订前 trip_data 机械覆盖（深拷贝，
    避免与原数据共享引用）。旧数据不含某键（普通初稿）时不写，键集合不变。
    """
    for key in ("generationMode", "reliability"):
        if key in old_data:
            new_data[key] = copy.deepcopy(old_data[key])


def apply_feedback_deep(trip_data: dict, feedback: dict, llm, enrich, max_retries: int = 1) -> dict:
    """深度初稿的增量修订编排（深度模式批 3）：修订 → 找新增实体 → 即时采集 → 带资料重跑 → 复检。

    enrich(entities) -> {"context": str, "reliability": {原名: 等级}}，由调用方注入
    （api 侧接 collect.collect_entities；测试用假体）。本函数不认识任何采集工具，
    采集失败与否都不影响修订主路径。步骤：

    ① 先按现状修订（apply_feedback，ReviewError 原样上抛——首轮都改不出合法数据，
       后续无从谈起）；返回后 _inherit_declarations 把深度声明两键回填为修订前原值；
    ② diff_new_entities 找修订后新增的景点/酒店，**过滤掉名字命中 TRANSFER_RE 的
       转场类活动**（「回酒店休息」「自驾出发去后海」这类是行程节拍不是实体，LLM 换
       个说法就"新增"，去采集纯属浪费；宁可漏采一个名字里带「前往」的真实景点）；
    ③ 无新增 → 直接返回 ①（零额外开销：不采集、不重跑、不复检）；
    ④ 有新增 → enrich(added)，任何异常 / 返回形状不对都视为空资料（降级不阻塞）；
    ⑤ 资料（头部截断到 EXTRA_CONTEXT_LIMIT）非空 → 带 extra_context **重跑一次**修订，
       让模型拿着真实门票/开放时间把新景点的 cost / note 写实；为空不重跑（白烧一次
       ~16K token 换不来新信息）。重跑失败（ReviewError / LLMError / LLMParseError）
       → 沿用首轮已通过校验的修订（spec：增量采集失败 → 降级为现状修订，不阻塞），
       后续并入与复检照常；成功则同样回填声明两键；
    ⑥ 可靠度并入 new_data["reliability"]（键为实体原名；没有可并入的就不建空键，
       保持普通数据形状）；目标非 dict（LLM 回 null 等）先置 {}；
    ⑦ 衔接复检（validate._check_links）：新增景点常把到达日/返程日挤紧，问题不阻塞
       （不回炉第三次），逐条以「【衔接提示】」追加到 tips 末尾，交用户在评审页定夺。
    """
    new_data = apply_feedback(trip_data, feedback, llm, max_retries)
    _inherit_declarations(new_data, trip_data)
    added = [e for e in diff_new_entities(trip_data, new_data)
             if not TRANSFER_RE.search(str(e.get("name") or ""))]
    if not added:
        return new_data
    try:
        info = enrich(added) or {}
        context = str(info.get("context") or "")[:EXTRA_CONTEXT_LIMIT]
        reliability = info.get("reliability") or {}
    except Exception:
        context, reliability = "", {}
    if context:
        try:
            new_data = apply_feedback(trip_data, feedback, llm, max_retries, extra_context=context)
        except (ReviewError, LLMError, LLMParseError):
            pass  # 二次重跑失败 → 沿用首轮（已通过校验）；增量采集降级，不阻塞修订
        else:
            _inherit_declarations(new_data, trip_data)
    if isinstance(reliability, dict) and reliability:
        if not isinstance(new_data.get("reliability"), dict):
            new_data["reliability"] = {}
        new_data["reliability"].update(reliability)
    issues: list[Issue] = []
    _check_links(new_data, issues)
    # 审查遗留 D5：仅确有问题才确保 tips 并追加——无问题时不再注入空 tips:[]，
    # 页面不渲染空贴士节（模板侧 renderTips(tripData.tips || []) 已加缺省护栏）
    for issue in issues:
        tips = new_data.get("tips")
        if not isinstance(tips, list):
            tips = []
            new_data["tips"] = tips
        tips.append("【衔接提示】" + issue.message)
    return new_data


# ---------- changelog ----------

def join_path(path, key):
    return ("%s.%s" % (path, key)) if path else str(key)


def diff_values(old, new, path=""):
    """Collect (path, old_value, new_value) differences."""
    out = []
    if type(old) is not type(new):
        out.append((path or "$", old, new))
        return out
    if isinstance(old, dict):
        for key in sorted(set(old) | set(new)):
            if key not in old:
                out.append((join_path(path, key), "(无)", new[key]))
            elif key not in new:
                out.append((join_path(path, key), old[key], "(已删除)"))
            else:
                out.extend(diff_values(old[key], new[key], join_path(path, key)))
        return out
    if isinstance(old, list):
        if len(old) != len(new):
            out.append((join_path(path, "[数量]"), len(old), len(new)))
        for i in range(min(len(old), len(new))):
            out.extend(diff_values(old[i], new[i], "%s[%d]" % (path, i)))
        return out
    if old != new:
        out.append((path or "$", old, new))
    return out


def unparse(tokens):
    """['days', 0, 'activities', 1] -> 'days[0].activities[1]'"""
    out = ""
    for t in tokens:
        out += ("[%d]" % t) if isinstance(t, int) else (("." if out else "") + str(t))
    return out


def unit_key(path):
    """Split a changed path into (unit_target, sub_path) so sibling fields group together."""
    tokens = parse_target(path)
    if not tokens:
        return None, path
    head = tokens[0]
    if head == "days" and len(tokens) >= 4 and tokens[2] == "activities":
        cut = 4
    elif head in ("days", "hotels", "budget", "tips") and len(tokens) >= 2:
        cut = 2
    else:
        cut = 1
    return unparse(tokens[:cut]), unparse(tokens[cut:])


def render_changes(changes, data):
    """Group field-level changes by reviewable unit so the changelog stays readable."""
    groups = []
    index = {}
    for path, old, new in changes:
        unit, rest = unit_key(path)
        key = unit if unit else path
        if key not in index:
            index[key] = {"unit": unit, "rows": []}
            groups.append(index[key])
        index[key]["rows"].append((rest, path, old, new))

    lines = []
    for group in groups:
        unit = group["unit"]
        rows = group["rows"]
        tokens = parse_target(unit) if unit else None
        label = label_for(data, tokens) if tokens else None
        if len(rows) == 1:
            rest, path, old, new = rows[0]
            head = label or ("`%s`" % path)
            lines.append("- **%s**：%s → %s" % (head, compact(old, 160), compact(new, 160)))
        else:
            head = label or ("`%s`" % unit)
            lines.append("- **%s**（%d 处）" % (head, len(rows)))
            for rest, path, old, new in rows:
                lines.append("  - %s：%s → %s" % (rest or "整体", compact(old, 140), compact(new, 140)))
    return "\n".join(lines)


def write_changelog(old, new, path, version):
    """Prepend one section (v<version>) to changelog.md; return the number of field changes."""
    changes = diff_values(old, new)
    if changes:
        body = ("**共 %d 处字段变化，按单元归并如下**\n\n%s"
                % (len(changes), render_changes(changes, new)))
    else:
        body = "- （与上一版一致，本轮未检测到字段变化）"
    section = "## v%d（%s）\n%s\n\n" % (version, datetime.date.today().isoformat(), body)

    previous = ""
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            previous = f.read()
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(section + previous)
    return len(changes)
