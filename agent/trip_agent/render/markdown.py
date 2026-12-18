# agent/trip_agent/render/markdown.py
"""Markdown renderer for validated tripData. Pure string assembly, no mutation.

render_markdown(trip_data, lang="zh")：默认 zh 与历史行为逐字一致（完全向后
兼容）；lang="en" 输出英文标签版（英文版行程 co-generation 消费，数值与
数据内容原样拼接，翻译由上游 translate_tripdata 完成）。
"""

CATEGORY_LABELS = {
    "transport": "交通",
    "accommodation": "住宿",
    "food": "餐饮",
    "tickets": "门票",
    "other": "其他",
}

# 英文分类标签（lang="en" 预算表用；与 assets/generate.py UI.en.BUDGET_LABELS 同口径）
CATEGORY_LABELS_EN = {
    "transport": "Transport",
    "accommodation": "Accommodation",
    "food": "Food",
    "tickets": "Tickets",
    "other": "Other",
}

# 节名与固定文案两套（zh 现状逐字不变；en 按英文版规格）
_LABELS = {
    "zh": {
        "overview": "概览",
        "bullet": "- %s：%s",
        "dates": "日期",
        "travelers": "出行",
        "party_fmt": "- 人数：%s",
        "weather": "天气",
        "summary": "概况",
        "temp": "- 气温：平均最高 %s℃ / 平均最低 %s℃",
        "rainfall": "降水",
        "clothing": "穿衣",
        "tips": "提示",
        "daily": "每日行程",
        "stay": "住宿",
        "hotel_line": "- %s｜位置：%s｜¥%s/晚｜亮点：%s｜评分：%s",
        "budget": "预算",
        "table_head": ["| 分类 | 明细 | 小计 |", "| --- | --- | --- |"],
        "items_join": "；",
        "item_cost": "%s ¥%s",
        "total_line": "| **总计** | 人均 ¥%s | **¥%s** |",
        "tips_section": "贴士",
        "meal_line": "- %s **%s**（%s）人均 ¥%s 推荐：%s 位置：%s",
        "duration_fmt": "（%s）",
        "transport_fmt": " 交通：%s",
        "note_fmt": "；%s",
    },
    "en": {
        "overview": "Overview",
        "bullet": "- %s: %s",
        "dates": "Dates",
        "travelers": "Travelers",
        "party_fmt": "- Party: %s",
        "weather": "Weather",
        "summary": "Summary",
        "temp": "- Temperature: avg high %s°C / avg low %s°C",
        "rainfall": "Rainfall",
        "clothing": "Clothing",
        "tips": "Tips",
        "daily": "Daily Itinerary",
        "stay": "Accommodation",
        "hotel_line": "- %s | Area: %s | ¥%s/night | Highlights: %s | Rating: %s",
        "budget": "Budget",
        "table_head": ["| Category | Details | Subtotal |", "| --- | --- | --- |"],
        "items_join": "; ",
        "item_cost": "%s ¥%s",
        "total_line": "| **Total** | Per person ¥%s | **¥%s** |",
        "tips_section": "Tips",
        "meal_line": "- %s **%s** (%s) ¥%s/person Recommended: %s Location: %s",
        "duration_fmt": " (%s)",
        "transport_fmt": " Transport: %s",
        "note_fmt": "; %s",
    },
}


def _temp(v) -> object:
    """温度值容错：数值原样返回，缺失/None/其它 → 空串（绝不渲染 None/undefined）。"""
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else ""


def _party_text(trip_data: dict) -> str:
    """人数行文案：优先用 travelers 串；缺失时由三数值拼装（不再只取 adults）。

    拼装口径与 plan._format_travelers 一致：数量为 0 的类别不出现；全为 0 回退
    "0 人"（与 reconcile 产物口径统一）。
    """
    travelers = trip_data.get("travelers")
    if travelers:
        return str(travelers)
    counts = tuple(trip_data.get(k) or 0 for k in ("adults", "children", "elders"))
    labels = ("成人", "儿童", "老人")
    text = " ".join(f"{n} {label}" for n, label in zip(counts, labels) if n)
    return text or "0 人"


def _activity_line(a: dict, L: dict) -> str:
    meal = a.get("meal")
    if meal:
        return L["meal_line"] % (a.get("time", ""), meal.get("name", ""),
                                 meal.get("cuisine", ""), meal.get("perPerson", ""),
                                 meal.get("recommended", ""), meal.get("location", ""))
    line = "- %s %s" % (a.get("time", ""), a.get("name", ""))
    if a.get("duration"):
        line += L["duration_fmt"] % a["duration"]
    line += L["transport_fmt"] % a.get("transport", "")
    if a.get("note"):
        line += L["note_fmt"] % a["note"]
    return line


def render_markdown(trip_data: dict, lang: str = "zh") -> str:
    L = _LABELS[lang]
    lines = ["# %s" % trip_data.get("title", ""), ""]

    lines += ["## %s" % L["overview"], ""]
    lines.append(L["bullet"] % (L["dates"], trip_data.get("dateRange", "")))
    lines.append(L["bullet"] % (L["travelers"], trip_data.get("travelers", "")))
    party = _party_text(trip_data)
    if party:
        lines.append(L["party_fmt"] % party)
    lines.append("")

    w = trip_data.get("weather") or {}
    lines += ["## %s" % L["weather"], ""]
    lines.append(L["bullet"] % (L["summary"], w.get("summary", "")))
    lines.append(L["temp"] % (_temp(w.get("avgHigh")), _temp(w.get("avgLow"))))
    lines.append(L["bullet"] % (L["rainfall"], w.get("rainfall", "")))
    lines.append(L["bullet"] % (L["clothing"], w.get("clothing", "")))
    lines.append(L["bullet"] % (L["tips"], w.get("tips", "")))
    lines.append("")

    lines += ["## %s" % L["daily"], ""]
    for day in trip_data.get("days", []):
        lines.append("### %s %s %s %s" % (day.get("date", ""), day.get("weekday", ""),
                                          day.get("dayLabel", ""), day.get("theme", "")))
        lines.append("")
        for a in day.get("activities", []):
            lines.append(_activity_line(a, L))
        lines.append("")

    lines += ["## %s" % L["stay"], ""]
    for h in trip_data.get("hotels", []):
        lines.append(L["hotel_line"]
                     % (h.get("name", ""), h.get("area", ""), h.get("pricePerNight", ""),
                        h.get("highlights", ""), h.get("rating", "")))
    lines.append("")

    budget = trip_data.get("budget") or {}
    category_labels = CATEGORY_LABELS if lang == "zh" else CATEGORY_LABELS_EN
    lines += ["## %s" % L["budget"], ""]
    lines += list(L["table_head"])
    for key in ("transport", "accommodation", "food", "tickets", "other"):
        blk = budget.get(key)
        if not isinstance(blk, dict):
            continue
        items = L["items_join"].join(
            L["item_cost"] % (it.get("name", ""), it.get("cost", 0))
            for it in blk.get("items", []))
        lines.append("| %s | %s | ¥%s |" % (category_labels[key], items, blk.get("subtotal", 0)))
    lines.append(L["total_line"] % (budget.get("perPerson", 0), budget.get("total", 0)))
    lines.append("")

    lines += ["## %s" % L["tips_section"], ""]
    for t in trip_data.get("tips", []):
        lines.append("- %s" % t)
    lines.append("")

    return "\n".join(lines)
