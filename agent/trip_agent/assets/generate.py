"""Generate travel plan HTML from tripData JSON and template.

Usage:
    python generate.py <tripData.json> <output.html> [--lang zh|en] [--strict]
    python generate.py --check <tripData.json> <output.html> [--lang zh|en] [--strict]

generate : normalize data (day labels, budget sums), print lint warnings, render HTML
check    : lint + verify that the tripData embedded in the HTML equals the source JSON
review   : render an editable review page (version auto-increments, older versions removed)

Exit codes: 0 ok | 1 --check found drift or a broken page | 2 lint warnings with --strict
"""
import argparse
import html
import json
import os
import re
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_PATH = os.path.join(SCRIPT_DIR, "template.html")

PLACEHOLDER_RE = re.compile(r"\{\{[A-Z_]+\}\}")
EMBEDDED_RE = re.compile(r"const tripData = (\{.*?\n\})\s*;", re.S)
DAY_REF_RE = re.compile(r"(?<![A-Za-z])(?:[Dd]ay\s?\d+|D\d+)(?!\d)")
DAY_LABEL_RE = re.compile(r"D\d+$")
WEATHER_ICONS = {"sunny", "cloudy", "overcast", "rainy", "stormy", "snowy", "partlyCloudy"}
# 行程页主题枚举（B1 单一来源）：LLM 编排输出 theme 枚举；plan.py 提示词按字面列出
# 同样五个名字（测试断言两边一致防漂移）。classic 不写覆盖块，其余四主题经
# template.html 的 [data-theme=...] 块覆盖九个 CSS 变量（primary/accent/grad-end/hero-grad）。
THEMES = ("classic", "imperial", "seaside", "highland", "snow")

# Page UI strings by locale. Body placeholders are {{UI_<KEY>}}; JS reads the same dict as `UI`.
UI = {
    "zh": {
        "LANG": "zh-CN",
        "NAV_ARIA": "快速导航",
        "NAV_WEATHER": "天气",
        "NAV_ITINERARY": "行程",
        "NAV_STAY": "住宿",
        "NAV_BUDGET": "预算",
        "NAV_TIPS": "贴士",
        "SEC_WEATHER": "天气概览",
        "SEC_DAYS": "每日行程",
        "SEC_HOTELS": "住宿推荐",
        "SEC_BUDGET": "预算明细",
        "SEC_TIPS": "实用贴士",
        "TH_CATEGORY": "分类",
        "TH_ITEM": "项目",
        "TH_COST": "费用",
        "ESTIMATED": "预估 ",
        "TOTAL_LABEL": "预估总费用",
        "PER_PERSON": "人均 ",
        "FOOTER": "由 AI 生成 · 价格与信息仅供参考，请以实际为准 · ",
        "BUDGET_LABELS": {"transport": "交通", "accommodation": "住宿", "food": "餐饮", "tickets": "门票", "other": "其他"},
        "PRECIPITATION": "降水概率 ",
        "RECOMMENDED": "推荐：",
        "PER_PERSON_SHORT": "/人",
        "FREE": "免费",
        "BADGE_RECOMMENDED": "推荐",
        "PER_NIGHT": "/晚",
        "BADGE_BOOKED": "已自订",
        "SEC_HOTELS_BOOKED": "住宿安排",
        "HOTEL_BOOKED_NOTE": "客人已自订，费用不计入预算",
        # 复制动作（2026-12-25 定稿页底部四钮）；EN 半钮文案/反馈恒为英文（2026-12-25 二次调整）
        "COPY_TITLE": "复制行程内容",
        "COPY_MD_ZH": "复制文字版 中文",
        "COPY_MD_EN": "Copy text · EN",
        "COPY_SUM_ZH": "复制摘要 中文",
        "COPY_SUM_EN": "Copy summary · EN",
        "COPY_OK": "已复制 ✓",
        "COPY_OK_EN": "Copied ✓",
        "COPY_FAIL": "获取失败，可打开此链接手动复制：",
        "COPY_MANUAL": "请手动复制（全选）：",
        # 中英语言 Tab（2026-12-25 定稿页顶部切换 plan.html / plan-en.html）
        "LANG_TAB_ZH": "中文",
        "LANG_TAB_EN": "English",
        # 返回管家悬浮钮（2026-12-25）：仅由智能体新标签打开时显示
        "BACK_AGENT": "返回管家",
        # Hero 右上分享钮（2026-12-26）：复制当前页完整 URL，气泡提示
        "SHARE": "分享",
        "SHARE_TIP": "已复制页面链接，可粘贴发送给需要的人",
        "SHARE_TITLE": "复制页面链接",
        # 深度模式 E7（2026-12-27）：hero 深度徽章 + 可靠度声明区。REL_DIM/REL_LEVEL
        # 仅 JS 读（字典不进 {{UI_*}} 占位符）；REL_LEVEL 的键是 collect 的中文等级值
        # （英文版由代码回填原值，不翻译），值为页面语言的展示标签
        "SEC_RELIABILITY": "数据可靠度",
        "DEEP_BADGE": "深度思考",
        "REL_DIM": {"flights": "大交通", "hotels": "住宿", "poi_facts": "景点",
                    "weather": "天气", "xhs_notes": "小红书攻略", "food": "美食", "xhs_detail": "笔记详情",
                    "crowd": "人群适配"},
        "REL_LEVEL": {"实查": "实时查询", "实查(区间)": "实时查询(价格区间)", "实查(缓存)": "知识库缓存", "参考": "网络参考",
                      "估算": "估算", "本地游": "本地出行"},
    },
    "en": {
        "LANG": "en",
        "NAV_ARIA": "Quick navigation",
        "NAV_WEATHER": "Weather",
        "NAV_ITINERARY": "Itinerary",
        "NAV_STAY": "Stay",
        "NAV_BUDGET": "Budget",
        "NAV_TIPS": "Tips",
        "SEC_WEATHER": "Weather Overview",
        "SEC_DAYS": "Daily Itinerary",
        "SEC_HOTELS": "Where to Stay",
        "SEC_BUDGET": "Budget Breakdown",
        "SEC_TIPS": "Practical Tips",
        "TH_CATEGORY": "Category",
        "TH_ITEM": "Item",
        "TH_COST": "Cost",
        "ESTIMATED": "Estimated ",
        "TOTAL_LABEL": "Estimated total",
        "PER_PERSON": "Per person ",
        "FOOTER": "AI-generated · Prices & details are for reference only — verify before booking · ",
        "BUDGET_LABELS": {"transport": "Transport", "accommodation": "Stay", "food": "Food", "tickets": "Tickets", "other": "Other"},
        "PRECIPITATION": "Precipitation ",
        "RECOMMENDED": "Recommended: ",
        "PER_PERSON_SHORT": "/person",
        "FREE": "Free",
        "BADGE_RECOMMENDED": "Recommended",
        "PER_NIGHT": "/night",
        "BADGE_BOOKED": "Booked",
        "SEC_HOTELS_BOOKED": "Accommodation",
        "HOTEL_BOOKED_NOTE": "Pre-booked by guest — not included in budget",
        # 复制动作（2026-12-25 定稿页底部四钮）
        "COPY_TITLE": "Copy itinerary",
        "COPY_MD_ZH": "Copy text · ZH",
        "COPY_MD_EN": "Copy text · EN",
        "COPY_SUM_ZH": "Copy summary · ZH",
        "COPY_SUM_EN": "Copy summary · EN",
        "COPY_OK": "Copied ✓",
        "COPY_OK_EN": "Copied ✓",
        "COPY_FAIL": "Fetch failed — copy manually from this link: ",
        "COPY_MANUAL": "Copy manually (select all): ",
        # 中英语言 Tab（2026-12-25 定稿页顶部切换 plan.html / plan-en.html）
        "LANG_TAB_ZH": "中文",
        "LANG_TAB_EN": "English",
        # 返回管家悬浮钮（2026-12-25）：仅由智能体新标签打开时显示
        "BACK_AGENT": "Back to Agent",
        # Hero 右上分享钮（2026-12-26）：复制当前页完整 URL，气泡提示
        "SHARE": "Share",
        "SHARE_TIP": "Link copied — paste and send it to whoever needs it.",
        "SHARE_TITLE": "Copy page link",
        # 深度模式 E7：英文页的等级值仍是中文键（代码回填），靠 REL_LEVEL 映射成英文标签
        "SEC_RELIABILITY": "Data Reliability",
        "DEEP_BADGE": "Deep Research",
        "REL_DIM": {"flights": "Transport", "hotels": "Hotels", "poi_facts": "Attractions",
                    "weather": "Weather", "xhs_notes": "Xiaohongshu guides", "food": "Food", "xhs_detail": "Note details",
                    "crowd": "Family access"},
        "REL_LEVEL": {"实查": "Live lookup", "实查(区间)": "Live lookup (price range)", "实查(缓存)": "KB cache", "参考": "Web reference",
                      "估算": "Estimated", "本地游": "Local trip"},
    },
}


def _whole(x):
    """Return an int when the value is a whole number, else round to 2 decimals."""
    if isinstance(x, (int, float)) and float(x).is_integer():
        return int(x)
    return round(x, 2) if isinstance(x, float) else x


def _fmt(n):
    n = float(n)
    return "{:,.0f}".format(n) if n.is_integer() else "{:,.2f}".format(n)


# 英文人数类别（数量为 1 用单数，其余加 s）
_EN_PARTY_WORDS = (("adults", "adult"), ("children", "child"), ("elders", "elder"))


def _party_counts_en(data) -> str:
    """英文人数串：由三数值确定性拼装（单复数正确；0 不出现；全 0 回退 "0 travelers"）。"""
    parts = []
    for key, word in _EN_PARTY_WORDS:
        n = data.get(key) or 0
        if isinstance(n, (int, float)) and not isinstance(n, bool) and n > 0:
            n = int(n)
            parts.append("%d %s" % (n, word if n == 1 else word + "s"))
    return ", ".join(parts) or "0 travelers"


def _display_travelers(data, lang) -> str:
    """hero 人数展示串：en 且 travelers 为中文（非 ASCII）时用三数值拼装英文串兜底，
    否则原样返回 travelers——翻译依赖 LLM 不可靠，渲染侧必须确定性兜底，英文页不出现中文人数。"""
    text = str(data.get("travelers") or "")
    if lang == "en" and text and not text.isascii():
        return _party_counts_en(data)
    return text


def _party_denominator(data) -> float:
    """人均预算分母 = 总人数（adults + children + elders）。

    缺失时依次回退：total_party → adults → 1（与 validate._party_total 同口径，
    人均分母统一为总人数，消灭「只除 adults」导致的人均虚高）。
    """
    total = 0
    for key in ("adults", "children", "elders"):
        v = data.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
            total += v
    if total > 0:
        return total
    tp = data.get("total_party")
    if isinstance(tp, (int, float)) and not isinstance(tp, bool) and tp > 0:
        return tp
    adults = data.get("adults")
    if isinstance(adults, (int, float)) and not isinstance(adults, bool) and adults > 0:
        return adults
    return 1


def normalize(data, warnings, weather_daily=None):
    """Make day labels and budget sums consistent. Mutates data in place.

    weather_daily（可选）：采集侧逐日温度 [{"high": <num>, "low": <num>}, ...]（与 days 同序）。
    逐日温度对齐（M2b Task 4）仅在显式传入该参数时执行：days[i].weather 的 high/low
    非数值时用 weather_daily[i] 回填；回填源也缺 → 删除该键——保证传给模板/页面的键
    要么是数值、要么不存在，绝不出现 None/字符串/undefined 触发 `undefined°`。
    缺省 None 时不做温度对齐（旧调用方零改动，与 render/html.py 契约一致）；
    注意：显式传入「空 list」仍视为提供了回填源 → 会执行对齐并清理非数值温度键。
    """
    for i, day in enumerate(data.get("days", [])):
        raw = str(day.get("dayLabel", "")).strip()
        label = raw
        m = re.fullmatch(r"[Dd]ay\s*(\d+)", raw)
        if m:
            label = "D" + str(int(m.group(1)))
        elif not DAY_LABEL_RE.fullmatch(raw):
            label = "D%d" % i
        if label != raw:
            warnings.append("dayLabel 归一化 %s: %r → %r" % (day.get("date", i), raw, label))
        day["dayLabel"] = label

        # 人群适配（批C Task 9）：familyNote 机械清理（非 str 删、超 120 字截断）——
        # 放在 days 循环内、budget 段 early return 之前，budget 空的路径也能清理
        acts = day.get("activities")
        for act in acts if isinstance(acts, list) else []:
            note = act.get("familyNote") if isinstance(act, dict) else None
            if note is not None and not isinstance(note, str):
                act.pop("familyNote", None)      # 非 str（LLM 杂数）→ 删除
            elif isinstance(note, str) and len(note) > 120:
                act["familyNote"] = note[:120]   # 超长 → 截断

    if weather_daily is not None:                 # 缺省 None → 完全不动温度键（向后兼容）
        for i, day in enumerate(data.get("days", [])):
            weather = day.get("weather")
            if not isinstance(weather, dict):
                continue
            src = (weather_daily[i]
                   if i < len(weather_daily) and isinstance(weather_daily[i], dict) else {})
            for key in ("high", "low"):
                cur = weather.get(key)
                if isinstance(cur, (int, float)) and not isinstance(cur, bool):
                    continue  # 已是数值 → 原样保留
                fill = src.get(key)
                if isinstance(fill, (int, float)) and not isinstance(fill, bool):
                    weather[key] = int(fill)  # 用采集侧逐日温度回填
                else:
                    weather.pop(key, None)    # 无回填源 → 删除键（绝不留 None/字符串）

    budget = data.get("budget") or {}
    cats = [(k, v) for k, v in budget.items() if isinstance(v, dict) and "items" in v]
    if not cats:
        return
    for cat, blk in cats:
        s = _whole(sum(item.get("cost", 0) for item in blk["items"]))
        if "subtotal" in blk and blk["subtotal"] != s:
            warnings.append("预算小计重算 [%s]: 手填 %s ≠ 分项之和 %s" % (cat, blk["subtotal"], s))
        blk["subtotal"] = s

    old_total = budget.get("total")
    total = _whole(sum(blk["subtotal"] for _, blk in cats))
    if old_total != total:
        warnings.append("预算合计重算: 手填 %s → 分项求和 %s" % (old_total, total))
    budget["total"] = total

    old_per = budget.get("perPerson")
    denom = _party_denominator(data)          # 人均分母 = 总人数（adults+children+elders）
    per = _whole(total / denom)
    if per != old_per:
        warnings.append("人均重算: 手填 %s → %s" % (old_per, per))
    budget["perPerson"] = per


def _strings(obj, path):
    if isinstance(obj, str):
        yield path, obj
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _strings(v, "%s[%d]" % (path, i))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _strings(v, "%s.%s" % (path, k))


def lint(data, warnings):
    days = data.get("days", [])

    # Day-number references in free text go stale whenever the itinerary changes.
    scopes = [("tips", data.get("tips", []))]
    for day in days:
        scopes.append((str(day.get("date", "?")), {k: v for k, v in day.items() if k != "dayLabel"}))
    for scope, obj in scopes:
        for path, s in _strings(obj, scope):
            for m in DAY_REF_RE.finditer(s):
                ctx = s[max(0, m.start() - 10):m.end() + 8]
                warnings.append("日编号残留 %s: …%s… → 改为日期(MM/DD)" % (path, ctx))

    for day in days:
        date = day.get("date")
        times = [a.get("time", "") for a in day.get("activities", []) if a.get("time")]
        if times != sorted(times):
            warnings.append("活动时间未按升序 %s: %s" % (date, " ".join(times)))
        icon = (day.get("weather") or {}).get("icon")
        if icon not in WEATHER_ICONS:
            warnings.append("天气图标取值未知 %s: %r" % (date, icon))
        for a in day.get("activities", []):
            if a.get("meal"):
                missing = [k for k in ("name", "perPerson", "location") if k not in a["meal"]]
                if missing:
                    warnings.append("餐点字段缺失 %s %s: %s" % (date, a.get("time"), missing))

    # Ticket tags on activities should add up to the tickets category.
    act_sum = _whole(sum(a.get("cost", 0) for day in days for a in day.get("activities", [])
                         if not a.get("meal") and a.get("cost")))
    tickets = (data.get("budget") or {}).get("tickets")
    if isinstance(tickets, dict) and "subtotal" in tickets and act_sum != tickets["subtotal"]:
        warnings.append("门票交叉核对: 活动门票标签合计 %s ≠ 预算 tickets 小计 %s" % (act_sum, tickets["subtotal"]))


def first_diff(a, b, path="$"):
    """Path of the first difference between two JSON values, or None when equal."""
    if type(a) is not type(b):
        return path
    if isinstance(a, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                return "%s.%s" % (path, k)
            d = first_diff(a[k], b[k], "%s.%s" % (path, k))
            if d:
                return d
        return None
    if isinstance(a, list):
        if len(a) != len(b):
            return "%s[长度 %s≠%s]" % (path, len(a), len(b))
        for i, (x, y) in enumerate(zip(a, b)):
            d = first_diff(x, y, "%s[%d]" % (path, i))
            if d:
                return d
        return None
    return None if a == b else path


def render(data, lang):
    ui = UI[lang]
    with open(TEMPLATE_PATH, encoding="utf-8") as f:
        page = f.read()
    budget = data.get("budget") or {}
    replacements = {
        "{{TRIP_DATA_JSON}}": json.dumps(data, ensure_ascii=False, indent=2).replace("</", "<\\/"),
        "{{UI_JSON}}": json.dumps(ui, ensure_ascii=False).replace("</", "<\\/"),
        "{{LANG}}": ui["LANG"],
        "{{TRIP_TITLE}}": html.escape(str(data.get("title", ""))),
        "{{DATE_RANGE}}": html.escape(str(data.get("dateRange", ""))),
        "{{TRAVELERS}}": html.escape(_display_travelers(data, lang)),
        "{{TOTAL_BUDGET}}": _fmt(budget.get("total", 0)),
        "{{PER_PERSON}}": _fmt(budget.get("perPerson", 0)),
        "{{GENERATION_DATE}}": html.escape(str(data.get("generationDate", ""))),
        # 主题缺省/非枚举（含 None）一律回落 classic，无条件填充防止占位符残留
        "{{TRIP_THEME}}": data.get("theme") if data.get("theme") in THEMES else "classic",
    }
    for key, value in ui.items():
        if key != "LANG" and not isinstance(value, dict):
            replacements["{{UI_%s}}" % key] = html.escape(str(value))
    for placeholder, value in replacements.items():
        page = page.replace(placeholder, value)
    left = sorted(set(PLACEHOLDER_RE.findall(page)))
    if left:
        raise SystemExit("模板占位符未填充: %s" % left)
    return page


def check(data, output_path, lang):
    """Return True when the page does not match the source data."""
    if not os.path.exists(output_path):
        print("FAIL 页面不存在: %s" % output_path)
        return True
    with open(output_path, encoding="utf-8") as f:
        page = f.read()
    failed = False
    left = sorted(set(PLACEHOLDER_RE.findall(page)))
    if left:
        print("FAIL 残留占位符: %s" % left)
        failed = True
    if ('<html lang="%s"' % UI[lang]["LANG"]) not in page:
        print("FAIL 页面 lang 属性与 --lang %s 不符" % lang)
        failed = True
    m = EMBEDDED_RE.search(page)
    if not m:
        print("FAIL 页面中未找到内嵌数据（应为 const tripData = {...};）")
        return True
    embedded = json.loads(m.group(1))
    normalize(embedded, [])  # ignore label/sum normalization, only content drift matters
    diff = first_diff(embedded, data)
    if diff:
        print("FAIL 页面内嵌数据与源数据不一致，请重新生成。首个差异位置: %s" % diff)
        failed = True
    return failed


# ---------- review mode (--review) ----------
# 与 travel-planner skill 同源：渲染可编辑评审页并注入评审层（review-layer.html）。
# agent 场景下评审层走 HTTP（POST 到 /api/review/*），不再用文件选择器写盘。

REVIEW_LAYER_PATH = os.path.join(SCRIPT_DIR, "review-layer.html")
REVIEW_FILE_RE = re.compile(r"^(?P<base>.+)-v(?P<ver>\d+)\.html$")
REVIEW_TAIL_RE = re.compile(r"-v\d+$")


def read_latest_changes(out_dir):
    """Return the newest section of changelog.md (written by review.py), or a placeholder."""
    path = os.path.join(out_dir, "changelog.md")
    if not os.path.exists(path):
        return "（首版，暂无改动记录）"
    with open(path, encoding="utf-8") as f:
        text = f.read().strip()
    if not text:
        return "（首版，暂无改动记录）"
    parts = re.split(r"(?m)^##\s+", text)
    return ("## " + parts[1]).strip() if len(parts) > 1 else text


def next_review_version(out_dir, stem):
    """Next version number for a review page stem (1 when none exists yet)."""
    version = 1
    if os.path.isdir(out_dir):
        for name in os.listdir(out_dir):
            m = REVIEW_FILE_RE.match(name)
            if m and m.group("base") == stem:
                version = max(version, int(m.group("ver")) + 1)
    return version


def cleanup_old_reviews(out_dir, stem, keep_name):
    """Keep only the newest review page for a trip; return the removed file names."""
    removed = []
    for name in os.listdir(out_dir):
        m = REVIEW_FILE_RE.match(name)
        if m and m.group("base") == stem and name != keep_name:
            os.remove(os.path.join(out_dir, name))
            removed.append(name)
    return sorted(removed)


def inject_review(page, version, changes):
    """Insert the review layer (styles + toolbar + fixed bar + logic) before </body>."""
    with open(REVIEW_LAYER_PATH, encoding="utf-8") as f:
        layer = f.read()
    layer = layer.replace("__VERSION__", str(version)).replace("__CHANGES__", html.escape(changes))
    if "</body>" not in page:
        raise SystemExit("模板缺少 </body>，无法注入评审层")
    return page.replace("</body>", layer.rstrip() + "\n</body>")


def emit_review(page, output, lang, budget, warnings, strict):
    """Write a review-mode page: versioned file name, injected layer, older versions removed."""
    out_dir = os.path.dirname(os.path.abspath(output))
    if not os.path.isdir(out_dir):
        raise SystemExit("输出目录不存在: %s" % out_dir)
    stem = REVIEW_TAIL_RE.sub("", os.path.splitext(os.path.basename(output))[0])
    version = next_review_version(out_dir, stem)
    name = "%s-v%d.html" % (stem, version)
    path = os.path.join(out_dir, name)
    changes = read_latest_changes(out_dir)
    with open(path, "w", encoding="utf-8") as f:
        f.write(inject_review(page, version, changes))
    removed = cleanup_old_reviews(out_dir, stem, name)
    print("Generated(REVIEW): %s  (lang=%s, 合计 ¥%s, 人均 ¥%s)"
          % (path, lang, _fmt(budget.get("total", 0)), _fmt(budget.get("perPerson", 0))))
    print("评审版 v%d：文件名 %s，旧版已清理" % (version, name))
    if removed:
        print("Cleanup: 已删除旧版评审页 %s" % ", ".join(removed))
    return 2 if (strict and warnings) else 0


def main():
    parser = argparse.ArgumentParser(description="Generate or verify a travel plan HTML page.")
    parser.add_argument("data", help="tripData JSON 文件")
    parser.add_argument("output", help="输出 HTML 文件")
    parser.add_argument("--lang", choices=sorted(UI), help="页面语言，默认按数据文件自动判断")
    parser.add_argument("--check", action="store_true", help="只校验：页面内嵌数据必须与源数据一致")
    parser.add_argument("--review", action="store_true",
                        help="渲染可编辑评审页（注入评审层；版本号自动递增并清理旧版）")
    parser.add_argument("--strict", action="store_true", help="有 lint 告警时以退出码 2 结束")
    args = parser.parse_args()

    with open(args.data, encoding="utf-8") as f:
        data = json.load(f)
    lang = args.lang or data.get("lang") or ("en" if os.path.basename(args.data).endswith("-en.json") else "zh")

    warnings = []
    normalize(data, warnings)
    lint(data, warnings)
    for w in warnings:
        print("WARN  " + w)
    print("lint: %d 条告警" % len(warnings))

    if args.check:
        if check(data, args.output, lang):
            return 1
        print("CHECK OK 页面内嵌数据与源数据一致: %s" % args.output)
        return 2 if (args.strict and warnings) else 0

    page = render(data, lang)
    budget = data.get("budget") or {}
    if args.review:
        return emit_review(page, args.output, lang, budget, warnings, args.strict)
    with open(args.output, "w", encoding="utf-8") as f:
        f.write(page)
    print("Generated: %s  (lang=%s, 合计 ¥%s, 人均 ¥%s)"
          % (args.output, lang, _fmt(budget.get("total", 0)), _fmt(budget.get("perPerson", 0))))
    return 2 if (args.strict and warnings) else 0


if __name__ == "__main__":
    sys.exit(main())
