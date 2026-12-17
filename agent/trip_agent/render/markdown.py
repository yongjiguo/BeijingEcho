# agent/trip_agent/render/markdown.py
"""Markdown renderer for validated tripData. Pure string assembly, no mutation."""

CATEGORY_LABELS = {
    "transport": "交通",
    "accommodation": "住宿",
    "food": "餐饮",
    "tickets": "门票",
    "other": "其他",
}


def _activity_line(a: dict) -> str:
    meal = a.get("meal")
    if meal:
        return ("- %s **%s**（%s）人均 ¥%s 推荐：%s 位置：%s"
                % (a.get("time", ""), meal.get("name", ""), meal.get("cuisine", ""),
                   meal.get("perPerson", ""), meal.get("recommended", ""), meal.get("location", "")))
    line = "- %s %s" % (a.get("time", ""), a.get("name", ""))
    if a.get("duration"):
        line += "（%s）" % a["duration"]
    line += " 交通：%s" % a.get("transport", "")
    if a.get("note"):
        line += "；%s" % a["note"]
    return line


def render_markdown(trip_data: dict) -> str:
    lines = ["# %s" % trip_data.get("title", ""), ""]

    lines += ["## 概览", ""]
    lines.append("- 日期：%s" % trip_data.get("dateRange", ""))
    lines.append("- 出行：%s" % trip_data.get("travelers", ""))
    if trip_data.get("adults"):
        lines.append("- 人数：%s 人" % trip_data["adults"])
    lines.append("")

    w = trip_data.get("weather") or {}
    lines += ["## 天气", ""]
    lines.append("- 概况：%s" % w.get("summary", ""))
    lines.append("- 气温：平均最高 %s℃ / 平均最低 %s℃" % (w.get("avgHigh", ""), w.get("avgLow", "")))
    lines.append("- 降水：%s" % w.get("rainfall", ""))
    lines.append("- 穿衣：%s" % w.get("clothing", ""))
    lines.append("- 提示：%s" % w.get("tips", ""))
    lines.append("")

    lines += ["## 每日行程", ""]
    for day in trip_data.get("days", []):
        lines.append("### %s %s %s %s" % (day.get("date", ""), day.get("weekday", ""),
                                          day.get("dayLabel", ""), day.get("theme", "")))
        lines.append("")
        for a in day.get("activities", []):
            lines.append(_activity_line(a))
        lines.append("")

    lines += ["## 住宿", ""]
    for h in trip_data.get("hotels", []):
        lines.append("- %s｜位置：%s｜¥%s/晚｜亮点：%s｜评分：%s"
                     % (h.get("name", ""), h.get("area", ""), h.get("pricePerNight", ""),
                        h.get("highlights", ""), h.get("rating", "")))
    lines.append("")

    budget = trip_data.get("budget") or {}
    lines += ["## 预算", ""]
    lines += ["| 分类 | 明细 | 小计 |", "| --- | --- | --- |"]
    for key in ("transport", "accommodation", "food", "tickets", "other"):
        blk = budget.get(key)
        if not isinstance(blk, dict):
            continue
        items = "；".join("%s ¥%s" % (it.get("name", ""), it.get("cost", 0))
                         for it in blk.get("items", []))
        lines.append("| %s | %s | ¥%s |" % (CATEGORY_LABELS[key], items, blk.get("subtotal", 0)))
    lines.append("| **总计** | 人均 ¥%s | **¥%s** |" % (budget.get("perPerson", 0), budget.get("total", 0)))
    lines.append("")

    lines += ["## 贴士", ""]
    for t in trip_data.get("tips", []):
        lines.append("- %s" % t)
    lines.append("")

    return "\n".join(lines)
