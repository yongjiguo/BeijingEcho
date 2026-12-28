"""tripData 校验器：把 tour-operator skill 规则编码为纯内存校验。

接口契约（Task 7 编排重试循环消费 Issue.fix_hint 让 LLM 自修）：
- Issue(issue_type, path, message, fix_hint)
- validate_trip(data: dict, expected_party=None, link_check=False) -> list[Issue]，空列表 = 通过；
  expected_party 为 (adults, children, elders) 三元组，非 None 时校验顶层人数一致性
  （PARTY_MISMATCH）——期望值经参数传入而非塞进 tripData，不污染对外形状；
  link_check（深度模式 E4，Task 8）为 True 时额外做落地/返程衔接缓冲校验（LINK_CHECK），
  缺省 False 时行为与引入前逐字一致

规则口径与 skill-patches/travel-planner 的 normalize/lint 对齐：
- 合计不手填：各分类 subtotal 由 items 求和；total 由各分类求和；
  perPerson = total ÷ 总人数（adults+children+elders，与 assets/generate.normalize 同口径）
- tickets 一景点一条，只收景点门票；交叉核对基准为「排除交通/住宿类活动后的
  activities cost 合计」（2026-12-26 修：机票/接驳/包车等交通活动的 cost 属
  transport 分类，不得计入 tickets，否则重复记账）
- 同一天 activities 的 time（HH:MM）须升序
- dayLabel 统一 D<序号>，到达日为 D0
- 日编号（D3 / Day 3）只出现在 dayLabel，正文一律写日期（MM/DD）
- weather.icon 取值限定枚举；meal 活动必须有 meal.name / meal.perPerson
- 衔接缓冲（link_check=True 时）：到达日首个真实活动 ≥ 落地 + 90 分钟；
  返程日末个真实活动结束 ≤ 前往机场 − 120 分钟。tripData 无结构化起降时间字段，
  落地/返程靠活动名正则识别，时间靠活动 time/duration 推算
"""
from __future__ import annotations

import re
from dataclasses import dataclass

BUDGET_SUM_MISMATCH = "BUDGET_SUM_MISMATCH"
TICKETS_ACTIVITY_MISMATCH = "TICKETS_ACTIVITY_MISMATCH"
TIME_ORDER = "TIME_ORDER"
DAY_LABEL_FORMAT = "DAY_LABEL_FORMAT"
DAY_REF_IN_TEXT = "DAY_REF_IN_TEXT"
WEATHER_ICON = "WEATHER_ICON"
DAY_THEME_ENUM = "DAY_THEME_ENUM"  # days[i].theme 误取页面主题枚举值（B1 日标题污染缺陷，2026-12-28）
MEAL_FIELDS = "MEAL_FIELDS"
PARTY_MISMATCH = "PARTY_MISMATCH"  # 顶层人数与需求（期望值）不一致（M2b Task 6）
STRUCTURE_ISSUE_TYPE = "STRUCTURE"  # 形状门（days / budget / weather 形态、hotels 项 name、budget 五分类），语义同 plan.py
LINK_CHECK = "LINK_CHECK"  # 衔接缓冲不足（深度模式 E4）：落地后首个活动过早 / 返程前末个活动过晚

# 衔接缓冲（E4）：落地 → 首个真实活动（取行李 + 进城）；末个真实活动结束 → 前往机场（转场 + 值机）
ARRIVAL_BUFFER_MIN = 90
DEPARTURE_BUFFER_MIN = 120
# 活动名特征词（航班在 tripData 里只以活动名自由文本出现，无结构化起降字段）
ARRIVAL_RE = re.compile(r"落地|到达|抵达")
# 住宿特征词（终审 I-3）：「到达酒店，办理入住」是住宿到达不是航班落地，不作落地锚点
LODGING_RE = re.compile(r"酒店|民宿|客栈|宾馆|旅馆")
DEPART_RE = re.compile(r"起飞|航班|前往机场|机场|返程|离港|送机")
# 机场内消费活动（审查遗留 D3）：名含「免税」的购物类活动虽命中 DEPART_RE 的「机场」，
# 但不是走向机场的转场，不作返程锚点（「前往首都机场T3」等正常转场不受影响）
AIRPORT_INNER_RE = re.compile(r"免税")
TRANSFER_RE = re.compile(r"落地|到达|抵达|入住|取行李|取车|出发|前往|回酒店|返回|接驳")

DAY_REF_RE = re.compile(r"(?<![A-Za-z])(?:[Dd]ay\s?\d+|D\d+)(?!\d)")
DAY_LABEL_RE = re.compile(r"D\d+$")
WEATHER_ICONS = {"sunny", "cloudy", "overcast", "rainy", "stormy", "snowy", "partlyCloudy"}
# 页面配色主题枚举（B1，单一来源在 assets/generate.THEMES，测试断言两者一致）；
# days[i].theme 是当日主题一句话，误取这些枚举值时报 DAY_THEME_ENUM（2026-12-28 缺陷）
PAGE_THEMES = ("classic", "imperial", "seaside", "highland", "snow")
_BUDGET_CATS = ("transport", "accommodation", "food", "tickets", "other")
_EPS = 0.01  # 金额浮点容差
_HM_RE = re.compile(r"(\d{1,2}):(\d{2})")
_DURATION_RE = re.compile(r"(?:(\d+(?:\.\d+)?)\s*h)?\s*(?:(\d+(?:\.\d+)?)\s*m)?")


@dataclass
class Issue:
    issue_type: str
    path: str
    message: str
    fix_hint: str


def _fmt(n) -> str:
    n = float(n)
    return "{:,.0f}".format(n) if n.is_integer() else "{:.2f}".format(n)


def _party_total(data: dict) -> float:
    """总人数 = adults + children + elders（各键数值型才计入，非法/缺失按 0 计）。

    与 assets/generate._party_denominator 同口径：人均预算分母统一为总人数。
    """
    total = 0.0
    for key in ("adults", "children", "elders"):
        v = data.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            total += v
    return total


def _count(v) -> int:
    """人数键归一为整数：数值型取 int，其余按 0（供一致性比较）。"""
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def _check_party(data: dict, issues: list[Issue], expected_party) -> None:
    """顶层人数一致性（M2b Task 6）：与期望值不符时报 PARTY_MISMATCH。

    expected_party 为 (adults, children, elders) 三元组，由 build_itinerary 内部
    校验时传入 req 的三人数值；缺省 None 时跳过（既有直接调用 validate_trip(data)
    的调用方/测试零改动）。预期值经参数传入而非写入 tripData，不污染对外形状。
    plan._reconcile_party 已先于本校验把顶层人数机械对齐期望值，故编排流程中本
    校验为兜底防线；对独立调用方则是显式一致性检查。
    """
    if expected_party is None:
        return
    expected = tuple(_count(x) for x in expected_party)
    actual = tuple(_count(data.get(k)) for k in ("adults", "children", "elders"))
    if actual == expected:
        return
    issues.append(Issue(
        PARTY_MISMATCH,
        "adults",
        f"出行人数与需求不符：tripData 顶层（成人 {actual[0]} / 儿童 {actual[1]}"
        f" / 老人 {actual[2]}）≠ 需求（成人 {expected[0]} / 儿童 {expected[1]}"
        f" / 老人 {expected[2]}）",
        f"将顶层 adults/children/elders 改为需求值 "
        f"{expected[0]}/{expected[1]}/{expected[2]}",
    ))


def _check_budget(data: dict, issues: list[Issue]) -> None:
    budget = data.get("budget") or {}
    cat_sums: dict[str, float] = {}
    for cat in _BUDGET_CATS:
        blk = budget.get(cat)
        if not isinstance(blk, dict):
            continue
        s = 0.0
        for idx, item in enumerate(blk.get("items", [])):
            if not isinstance(item, dict):
                continue
            c = item.get("cost", 0)
            if isinstance(c, (int, float)):
                s += c
            else:  # 非数值 cost（如"免费"）不参与求和，报 STRUCTURE 让 LLM 改数字
                issues.append(Issue(
                    STRUCTURE_ISSUE_TYPE,
                    f"budget.{cat}.items[{idx}].cost",
                    f"cost 非数值 budget.{cat}.items[{idx}]: {c!r}（求和已跳过该项）",
                    f"将 budget.{cat}.items[{idx}].cost 改为数字；文字说明（如'免费'）移入备注类文本字段",
                ))
        cat_sums[cat] = s
        subtotal = blk.get("subtotal")
        if not isinstance(subtotal, (int, float)) or abs(float(subtotal) - s) > _EPS:
            issues.append(Issue(
                BUDGET_SUM_MISMATCH,
                f"budget.{cat}.subtotal",
                f"预算小计重算 [{cat}]：合计不手填，subtotal 由 items 求和"
                f"；手填 {subtotal!r} ≠ 分项之和 {_fmt(s)}",
                f"将 budget.{cat}.subtotal 改为 items 求和值 {_fmt(s)}",
            ))

    if not cat_sums:
        return
    total = sum(cat_sums.values())
    filled_total = budget.get("total")
    if not isinstance(filled_total, (int, float)) or abs(float(filled_total) - total) > _EPS:
        issues.append(Issue(
            BUDGET_SUM_MISMATCH,
            "budget.total",
            f"预算合计重算：合计不手填，total = 各分类 subtotal 求和"
            f"；手填 {filled_total!r} ≠ 分项求和 {_fmt(total)}",
            f"将 budget.total 改为各分类 subtotal 求和值 {_fmt(total)}",
        ))

    adults = data.get("adults")
    denom = _party_total(data)
    if denom <= 0:
        issues.append(Issue(
            BUDGET_SUM_MISMATCH,
            "adults",
            f"人均重算：perPerson = total ÷ 总人数（adults+children+elders），"
            f"顶层人数（成人数）字段缺失或非法（当前 adults={adults!r}）",
            "在顶层补 adults 字段（成人数，正整数；儿童/老人另记 children/elders），"
            "并将 budget.perPerson 改为 total ÷ 总人数",
        ))
        return
    per = total / denom
    filled_per = budget.get("perPerson")
    if not isinstance(filled_per, (int, float)) or abs(float(filled_per) - per) > _EPS:
        issues.append(Issue(
            BUDGET_SUM_MISMATCH,
            "budget.perPerson",
            f"人均重算：perPerson = total ÷ 总人数 = {_fmt(total)} ÷ {_fmt(denom)}"
            f"；手填 {filled_per!r} ≠ {_fmt(per)}",
            f"将 budget.perPerson 改为 total ÷ 总人数 = {_fmt(per)}",
        ))


def _check_tickets(data: dict, issues: list[Issue]) -> None:
    # 交通/住宿特征词（2026-12-26 修）：活动名命中即视为交通/住宿类活动，其 cost 属
    # transport/accommodation 分类，不参与门票交叉核对——旧口径
    # 「tickets = 所有非餐 activity cost 之和」会把机票/接驳/包车逼进 tickets 造成
    # 重复记账（19:23 会话实测：总预算虚高一倍，机票在 transport 与 tickets 各计一次）。
    # 特征词只匹配活动名（2026-12-27 修：此前连 transport 一起匹配，景点写「地铁/网约车
    # 怎么去」就被整条误伤——故宫/景山门票漏计（10:33 会话实测）；纯交通活动的名字
    # 本身含「飞往/返回/接驳」等词，只匹配名字足够拦截防重复计）。
    _NON_TICKET_KW = ("飞机", "航班", "飞往", "返回", "机场", "火车站", "高铁", "动车",
                      "接驳", "包车", "网约车", "出租车", "地铁", "直通车", "入住", "酒店")
    def _is_non_ticket(a: dict) -> bool:
        hay = f"{a.get('name', '')}"
        return any(k in hay for k in _NON_TICKET_KW)
    act_sum = 0.0
    for di, day in enumerate(data.get("days", [])):
        if not isinstance(day, dict):
            continue
        for ai, a in enumerate(day.get("activities", [])):
            if not isinstance(a, dict) or a.get("meal"):
                continue
            if _is_non_ticket(a):
                continue
            c = a.get("cost", 0)
            if isinstance(c, (int, float)):
                act_sum += c
            elif c:  # 非零且非数值（如"免费"）→ 报 STRUCTURE；缺失/0/空串同旧口径按 0 计
                issues.append(Issue(
                    STRUCTURE_ISSUE_TYPE,
                    f"days[{di}].activities[{ai}].cost",
                    f"cost 非数值 days[{di}].activities[{ai}]: {c!r}（交叉核对已跳过该项）",
                    f"将 days[{di}].activities[{ai}].cost 改为数字；文字说明（如'免费'）移入 note",
                ))
    tickets = (data.get("budget") or {}).get("tickets")
    if not isinstance(tickets, dict):
        return
    t_sum = 0.0
    for idx, item in enumerate(tickets.get("items", [])):
        if not isinstance(item, dict):
            continue
        c = item.get("cost", 0)
        if isinstance(c, (int, float)):
            t_sum += c
        else:  # 非数值 cost 不参与求和，报 STRUCTURE 让 LLM 改数字
            issues.append(Issue(
                STRUCTURE_ISSUE_TYPE,
                f"budget.tickets.items[{idx}].cost",
                f"cost 非数值 budget.tickets.items[{idx}]: {c!r}（求和已跳过该项）",
                f"将 budget.tickets.items[{idx}].cost 改为数字；文字说明移入备注类文本字段",
            ))
    if abs(float(t_sum) - float(act_sum)) > _EPS:
        issues.append(Issue(
            TICKETS_ACTIVITY_MISMATCH,
            "budget.tickets.items",
            f"门票交叉核对: budget.tickets.items 分项合计 {_fmt(t_sum)}"
            f" ≠ 景点门票类活动 cost 合计 {_fmt(act_sum)}（交通/住宿类活动已排除）",
            f"tickets 只收景点门票，交通（机票/接驳/包车/市内）与住宿费用计入 "
            f"transport/accommodation、不进 tickets：调整 budget.tickets.items"
            f" 使分项合计等于 {_fmt(act_sum)}，并同步 budget.tickets.subtotal",
        ))


def _check_days(data: dict, issues: list[Issue]) -> None:
    for i, day in enumerate(data.get("days", [])):
        label = str(day.get("dayLabel", ""))
        expect = f"D{i}"  # 到达日 D0，次日 D1，以此类推
        if not DAY_LABEL_RE.fullmatch(label) or label != expect:
            issues.append(Issue(
                DAY_LABEL_FORMAT,
                f"days[{i}].dayLabel",
                f"dayLabel 归一化 days[{i}]({day.get('date', '?')})：统一格式 D<序号>，"
                f"到达日为 D0；当前 {label!r} ≠ {expect!r}",
                f"将 days[{i}].dayLabel 改为 {expect}",
            ))

        acts = day.get("activities", [])
        times = [a.get("time", "") for a in acts if isinstance(a, dict) and a.get("time")]
        if times != sorted(times):
            issues.append(Issue(
                TIME_ORDER,
                f"days[{i}].activities",
                f"活动时间未按升序 days[{i}]({day.get('date', '?')}): {' '.join(times)}",
                f"将 days[{i}].activities 按 time（HH:MM 字符串升序）重排",
            ))

        icon = (day.get("weather") or {}).get("icon")
        if icon not in WEATHER_ICONS:
            issues.append(Issue(
                WEATHER_ICON,
                f"days[{i}].weather.icon",
                f"天气图标取值未知 days[{i}]({day.get('date', '?')}): {icon!r}",
                f"将 days[{i}].weather.icon 改为 {' / '.join(sorted(WEATHER_ICONS))} 之一",
            ))

        theme_title = str(day.get("theme") or "").strip()
        if theme_title in PAGE_THEMES:  # 日标题枚举污染（2026-12-28 实锤缺陷）
            issues.append(Issue(
                DAY_THEME_ENUM,
                f"days[{i}].theme",
                f"当日主题误用页面主题枚举值 days[{i}]({day.get('date', '?')}): {theme_title!r}",
                f"将 days[{i}].theme 改写为当日主题一句话（如「紫禁城一整天（明史核心）」），"
                f"不得使用 {'/'.join(PAGE_THEMES)} 这类页面主题枚举值",
            ))

        for j, a in enumerate(acts):
            meal = a.get("meal") if isinstance(a, dict) else None
            if meal is None:  # 仅键缺失/None 跳过；空 dict {} 仍走字段检查（终审波 M-1）
                continue
            missing = [k for k in ("name", "perPerson") if meal.get(k) is None]
            if missing:
                issues.append(Issue(
                    MEAL_FIELDS,
                    f"days[{i}].activities[{j}].meal",
                    f"餐点字段缺失 days[{i}]({day.get('date', '?')}) {a.get('time', '?')}: {missing}",
                    f"为 days[{i}].activities[{j}].meal 补 {'、'.join(missing)} 字段",
                ))


def _parse_hm(value) -> int | None:
    """活动 time "HH:MM" → 当日分钟数；非法/缺失 → None（调用方据此跳过该条规则）。"""
    if not isinstance(value, str):
        return None
    m = _HM_RE.fullmatch(value.strip())
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    if h > 23 or mi > 59:
        return None
    return h * 60 + mi


def _fmt_hm(minutes: int) -> str:
    """分钟 → "HH:MM"；越过 0 点（≥1440）→ "次日 HH:MM"（审查遗留 D6：提示文案
    不再出现 25:00 式伪时间）。仅用于 Issue 文案，无数据写入路径。"""
    if minutes >= 1440:
        minutes %= 1440
        return f"次日 {minutes // 60:02d}:{minutes % 60:02d}"
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _duration_hours(value) -> float:
    """活动 duration → 小时："1.5h" / "45m" / "1h30m"；数值型（bool 排除）按小时
    解释（审查遗留 D7：LLM 偶发输出数字，与字符串口径 1.5h=1.5 一致，负数按 0）；
    其它类型 → 0（餐点活动常无 duration）。"""
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return max(0.0, float(value))
    if not isinstance(value, str):
        return 0.0
    m = _DURATION_RE.fullmatch(value.strip().lower())
    if not m or not any(m.groups()):
        return 0.0
    hours, minutes = m.group(1), m.group(2)
    return (float(hours) if hours else 0.0) + (float(minutes) if minutes else 0.0) / 60


def _acts(day) -> list[dict]:
    acts = day.get("activities") if isinstance(day, dict) else None
    return [a for a in acts if isinstance(a, dict)] if isinstance(acts, list) else []


def _name(a: dict) -> str:
    return str(a.get("name") or "")


def _check_arrival_link(day, issues: list[Issue]) -> None:
    """规则①（到达日 days[0]）：首个 name 匹配 ARRIVAL_RE 且不含住宿特征词（LODGING_RE）
    的活动 = 落地（「到达酒店，办理入住」是住宿到达，spec 只认航班落地）；其后首个 name
    不匹配 TRANSFER_RE 的活动 = 首个真实活动（取车/入住等转场活动跳过），须满足
    time ≥ 落地 time + ARRIVAL_BUFFER_MIN。找不到落地/真实活动或 time 非 HH:MM → 沉默。
    """
    acts = _acts(day)
    land_idx = next((i for i, a in enumerate(acts)
                     if ARRIVAL_RE.search(_name(a)) and not LODGING_RE.search(_name(a))), None)
    if land_idx is None:
        return
    real = next((a for a in acts[land_idx + 1:] if not TRANSFER_RE.search(_name(a))), None)
    if real is None:
        return
    land = acts[land_idx]
    land_t, real_t = _parse_hm(land.get("time")), _parse_hm(real.get("time"))
    if land_t is None or real_t is None:
        return
    earliest = land_t + ARRIVAL_BUFFER_MIN
    if real_t >= earliest:
        return
    issues.append(Issue(
        LINK_CHECK,
        "days[0].activities",
        f"落地 {land.get('time')} 后首个活动 {real.get('time')} 开始，"
        f"缓冲不足 1.5 小时（取行李+进城）；首个活动最早 {_fmt_hm(earliest)} 开始",
        f"将 days[0] 首个活动推迟到 {_fmt_hm(earliest)} 之后，或移到次日",
    ))


def _check_departure_link(day, issues: list[Issue]) -> None:
    """规则②（返程日 days[-1]）：最后一个 name 匹配 DEPART_RE 的活动 = 走向机场；其前最后一个
    name 不匹配 TRANSFER_RE|DEPART_RE 的活动 = 末个真实活动（餐点活动亦视为真实活动），
    须满足 time + duration ≤ 走向机场 time − DEPARTURE_BUFFER_MIN。找不到或 time 非 HH:MM → 沉默。
    """
    acts = _acts(day)
    depart_idx = next((i for i in range(len(acts) - 1, -1, -1)
                       if DEPART_RE.search(_name(acts[i])) and not AIRPORT_INNER_RE.search(_name(acts[i]))), None)
    if depart_idx is None:
        return
    real = next((a for a in reversed(acts[:depart_idx])
                 if not TRANSFER_RE.search(_name(a)) and not DEPART_RE.search(_name(a))), None)
    if real is None:
        return
    depart = acts[depart_idx]
    depart_t, real_t = _parse_hm(depart.get("time")), _parse_hm(real.get("time"))
    if depart_t is None or real_t is None:
        return
    end_t = real_t + round(_duration_hours(real.get("duration")) * 60)
    latest_end = depart_t - DEPARTURE_BUFFER_MIN
    if end_t <= latest_end:
        return
    earliest_depart = end_t + DEPARTURE_BUFFER_MIN
    issues.append(Issue(
        LINK_CHECK,
        "days[-1].activities",
        f"末个活动 {_fmt_hm(end_t)} 结束，距前往机场 {depart.get('time')} 不足 2 小时"
        f"（转场+值机）；末个活动最晚 {_fmt_hm(latest_end)} 结束，或前往机场不早于 {_fmt_hm(earliest_depart)}",
        f"将返程日最后一个活动提前到 {_fmt_hm(latest_end)} 前结束，"
        f"或推迟前往机场到 {_fmt_hm(earliest_depart)} 之后",
    ))


def _check_links(data: dict, issues: list[Issue]) -> None:
    """衔接缓冲（深度模式 E4）：到达日落地 → 首个真实活动 ≥ 90 分钟；返程日末个真实活动
    结束 → 前往机场 ≥ 120 分钟。days 非列表/为空或识别不到落地/返程活动时对应规则沉默；
    单日行程 days[0] 即 days[-1]，两条规则各自独立判断（不豁免规则②）。
    只有 validate_trip(link_check=True) 才调用（普通模式零变化）。
    """
    days = data.get("days")
    if not isinstance(days, list):
        return
    if days and isinstance(days[0], dict):
        _check_arrival_link(days[0], issues)
    if days and isinstance(days[-1], dict):
        _check_departure_link(days[-1], issues)


def _iter_strings(obj, path: str):
    if isinstance(obj, str):
        yield path, obj
    elif isinstance(obj, list):
        for idx, v in enumerate(obj):
            yield from _iter_strings(v, f"{path}[{idx}]")
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _iter_strings(v, f"{path}.{k}")


def _check_day_refs(data: dict, issues: list[Issue]) -> None:
    for i, day in enumerate(data.get("days", [])):
        scope = {k: v for k, v in day.items() if k != "dayLabel"}
        for path, s in _iter_strings(scope, f"days[{i}]"):
            for m in DAY_REF_RE.finditer(s):
                ctx = s[max(0, m.start() - 10):m.end() + 8]
                issues.append(Issue(
                    DAY_REF_IN_TEXT,
                    path,
                    f"日编号残留 {path}: …{ctx}…（日编号只出现在 dayLabel，正文一律写日期）",
                    f"将 {path} 中的「{m.group(0)}」改为具体日期（MM/DD 格式）",
                ))
    for path, s in _iter_strings(data.get("tips", []), "tips"):
        for m in DAY_REF_RE.finditer(s):
            ctx = s[max(0, m.start() - 10):m.end() + 8]
            issues.append(Issue(
                DAY_REF_IN_TEXT,
                path,
                f"日编号残留 {path}: …{ctx}…（日编号只出现在 dayLabel，正文一律写日期）",
                f"将 {path} 中的「{m.group(0)}」改为具体日期（MM/DD 格式）",
            ))


def _check_structure(data: dict, issues: list[Issue]) -> tuple[bool, bool]:
    """形状门（Task 7 裁决加固 + 终审修复波 2 三条语义结构门）。

    - days 须非空数组
    - budget 存在则须为 dict，且至少一个五分类键（transport/accommodation/
      food/tickets/other）含 items——run8/10/11 无分类键形态会让分类求和
      空转，须报 STRUCTURE 拦截（budget_ok=False 时跳过分类相关检查）
    - weather 存在则须为 dict（run8 list 形态崩 markdown 渲染）；
      F3 注（超出本波裁决范围）：weather 为 dict 时内部键缺失不在此拦截
    - hotels 各项须含 name（身份字段，plan 侧机械兜底不补；空列表允许）

    返回 (days_ok, budget_ok)；任一门失败时后续对应检查跳过
    （days 非 list / budget 非 dict 或无分类键会让分类求和、逐日遍历直接崩溃或空转）。
    """
    days = data.get("days")
    days_ok = isinstance(days, list) and bool(days)
    if not days_ok:
        issues.append(Issue(
            STRUCTURE_ISSUE_TYPE,
            "days",
            "tripData 结构不符：缺少非空 days 逐日行程数组",
            "顶层补齐 days 数组；每天含 date/weekday/dayLabel(D0 起)/theme/weather.icon/activities",
        ))
    budget = data.get("budget")
    budget_ok = budget is None or (
        isinstance(budget, dict) and any(
            isinstance(budget.get(cat), dict) and "items" in budget[cat]
            for cat in _BUDGET_CATS))
    if not budget_ok:
        if isinstance(budget, dict):  # dict 但无带 items 的五分类键
            issues.append(Issue(
                STRUCTURE_ISSUE_TYPE,
                "budget",
                "tripData 结构不符：budget 缺少任何带 items 的分类键"
                "（transport/accommodation/food/tickets/other 五分类全部缺失或形态不符）",
                "顶层 budget 改为 JSON 对象：含 transport/accommodation/food/tickets/other"
                " 五个分类键，每个分类为对象且含 items 数组（项含 name/cost），另含 total/perPerson",
            ))
        else:  # 非 dict 非 None（Task 10 原有口径）
            issues.append(Issue(
                STRUCTURE_ISSUE_TYPE,
                "budget",
                f"tripData 结构不符：budget 须为对象，当前为 {type(budget).__name__}",
                "顶层 budget 改为 JSON 对象（含 transport/accommodation/food/tickets/other"
                " 分类与 total/perPerson）",
            ))
    weather = data.get("weather")
    if weather is not None and not isinstance(weather, dict):
        issues.append(Issue(
            STRUCTURE_ISSUE_TYPE,
            "weather",
            f"tripData 结构不符：weather 须为对象，当前为 {type(weather).__name__}",
            "顶层 weather 改为 JSON 对象，含 summary/avgHigh/avgLow/clothing/tips 字段",
        ))
    hotels = data.get("hotels")
    if isinstance(hotels, list):
        for idx, hotel in enumerate(hotels):
            if not isinstance(hotel, dict) or hotel.get("name") is None:
                issues.append(Issue(
                    STRUCTURE_ISSUE_TYPE,
                    f"hotels[{idx}]",
                    f"tripData 结构不符：hotels[{idx}] 缺少 name（酒店身份字段）",
                    "每个酒店必须有 name 字段；补齐缺失的酒店名称后再输出",
                ))
    return days_ok, budget_ok


def validate_trip(data: dict, expected_party: tuple | None = None,
                  link_check: bool = False) -> list[Issue]:
    """校验 tripData，返回问题列表；空列表 = 通过。

    expected_party（可选，M2b Task 6）：(adults, children, elders) 三元组，非 None
    时额外校验顶层人数一致性（PARTY_MISMATCH）；缺省 None 时行为与旧版逐字一致。
    link_check（可选，深度模式 E4）：True 时额外做落地/返程衔接缓冲校验（LINK_CHECK，
    由编排侧决定重排 1 次后降级为 tips）；缺省 False 时不校验衔接，行为与旧版逐字一致。
    """
    issues: list[Issue] = []
    days_ok, budget_ok = _check_structure(data, issues)
    if budget_ok:
        _check_budget(data, issues)
        _check_tickets(data, issues)
    if days_ok:
        _check_days(data, issues)
        _check_day_refs(data, issues)
        if link_check:
            _check_links(data, issues)
    _check_party(data, issues, expected_party)
    return issues
