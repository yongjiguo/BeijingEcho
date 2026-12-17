"""tripData 校验器：把 tour-operator skill 规则编码为纯内存校验。

接口契约（Task 7 编排重试循环消费 Issue.fix_hint 让 LLM 自修）：
- Issue(issue_type, path, message, fix_hint)
- validate_trip(data: dict) -> list[Issue]，空列表 = 通过

规则口径与 skill-patches/travel-planner 的 normalize/lint 对齐：
- 合计不手填：各分类 subtotal 由 items 求和；total 由各分类求和；perPerson = total ÷ adults
- tickets 一景点一条，与 activities 非餐活动 cost 标签交叉核对（两者之和须一致）
- 同一天 activities 的 time（HH:MM）须升序
- dayLabel 统一 D<序号>，到达日为 D0
- 日编号（D3 / Day 3）只出现在 dayLabel，正文一律写日期（MM/DD）
- weather.icon 取值限定枚举；meal 活动必须有 meal.name / meal.perPerson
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
MEAL_FIELDS = "MEAL_FIELDS"

DAY_REF_RE = re.compile(r"(?<![A-Za-z])(?:[Dd]ay\s?\d+|D\d+)(?!\d)")
DAY_LABEL_RE = re.compile(r"D\d+$")
WEATHER_ICONS = {"sunny", "cloudy", "overcast", "rainy", "stormy", "snowy", "partlyCloudy"}
_BUDGET_CATS = ("transport", "accommodation", "food", "tickets", "other")
_EPS = 0.01  # 金额浮点容差


@dataclass
class Issue:
    issue_type: str
    path: str
    message: str
    fix_hint: str


def _fmt(n) -> str:
    n = float(n)
    return "{:,.0f}".format(n) if n.is_integer() else "{:.2f}".format(n)


def _check_budget(data: dict, issues: list[Issue]) -> None:
    budget = data.get("budget") or {}
    cat_sums: dict[str, float] = {}
    for cat in _BUDGET_CATS:
        blk = budget.get(cat)
        if not isinstance(blk, dict):
            continue
        s = sum(item.get("cost", 0) for item in blk.get("items", []) if isinstance(item, dict))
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
    if not isinstance(adults, (int, float)) or adults <= 0:
        issues.append(Issue(
            BUDGET_SUM_MISMATCH,
            "adults",
            f"人均重算：perPerson = total ÷ adults，顶层 adults（成人数）字段缺失或非法"
            f"（当前 {adults!r}）",
            "在顶层补 adults 字段（成人数，正整数），并将 budget.perPerson 改为 total ÷ adults",
        ))
        return
    per = total / adults
    filled_per = budget.get("perPerson")
    if not isinstance(filled_per, (int, float)) or abs(float(filled_per) - per) > _EPS:
        issues.append(Issue(
            BUDGET_SUM_MISMATCH,
            "budget.perPerson",
            f"人均重算：perPerson = total ÷ adults = {_fmt(total)} ÷ {adults}"
            f"；手填 {filled_per!r} ≠ {_fmt(per)}",
            f"将 budget.perPerson 改为 total ÷ adults = {_fmt(per)}",
        ))


def _check_tickets(data: dict, issues: list[Issue]) -> None:
    act_sum = sum(
        a.get("cost", 0)
        for day in data.get("days", [])
        for a in day.get("activities", [])
        if isinstance(a, dict) and not a.get("meal") and a.get("cost")
    )
    tickets = (data.get("budget") or {}).get("tickets")
    if not isinstance(tickets, dict):
        return
    t_sum = sum(item.get("cost", 0) for item in tickets.get("items", []) if isinstance(item, dict))
    if abs(float(t_sum) - float(act_sum)) > _EPS:
        issues.append(Issue(
            TICKETS_ACTIVITY_MISMATCH,
            "budget.tickets.items",
            f"门票交叉核对: budget.tickets.items 分项合计 {_fmt(t_sum)}"
            f" ≠ activities 非餐活动 cost 标签合计 {_fmt(act_sum)}",
            f"tickets 一景点一条且与对应 activity cost 同数：调整 budget.tickets.items"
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

        for j, a in enumerate(acts):
            meal = a.get("meal") if isinstance(a, dict) else None
            if not meal:
                continue
            missing = [k for k in ("name", "perPerson") if meal.get(k) is None]
            if missing:
                issues.append(Issue(
                    MEAL_FIELDS,
                    f"days[{i}].activities[{j}].meal",
                    f"餐点字段缺失 days[{i}]({day.get('date', '?')}) {a.get('time', '?')}: {missing}",
                    f"为 days[{i}].activities[{j}].meal 补 {'、'.join(missing)} 字段",
                ))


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


def validate_trip(data: dict) -> list[Issue]:
    """校验 tripData，返回问题列表；空列表 = 通过。"""
    issues: list[Issue] = []
    _check_budget(data, issues)
    _check_tickets(data, issues)
    _check_days(data, issues)
    _check_day_refs(data, issues)
    return issues
