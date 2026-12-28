# agent/tests/test_render.py
import json, pathlib, re, subprocess, sys
from trip_agent.render.html import render_html
from trip_agent.render.markdown import render_markdown

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "beijing_trip.json"

def test_render_html_and_check(tmp_path):
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    out = render_html(data, tmp_path / "plan.html")
    assert out.exists() and "tripData" in out.read_text(encoding="utf-8")
    # Review Focus #5 完整版：与拷贝来的 generate.py --check 对齐
    r = subprocess.run([sys.executable,
        str(pathlib.Path(__file__).parent.parent / "trip_agent" / "assets" / "generate.py"),
        "--check", str(FIXTURE), str(out)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr

def test_render_markdown_structure():
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    md = render_markdown(data)
    for section in ["概览", "天气", "每日行程", "住宿", "预算", "贴士"]:
        assert section in md
    day0 = data["days"][0]
    act = day0["activities"][0]
    assert act["name"] in md
    assert str(data["budget"]["total"]) in md

# ---- 以下为格式锁定补充（brief 规格的 Markdown 渲染细节与 HTML lang 属性） ----

def test_render_markdown_details():
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    md = render_markdown(data)
    # 标题
    assert f"# {data['title']}" in md
    # 住宿节：hotel name 与 rating
    hotel = data["hotels"][0]
    assert hotel["name"] in md
    assert str(hotel["rating"]) in md
    # 预算节：五个分类名（fixture 的 food 明细文本自带"餐饮"二字，故按出现断言而非全局计数）
    for label in ["交通", "住宿", "餐饮", "门票", "其他"]:
        assert label in md
    # 预算节内：tickets 明细 item 的 name 必须落在预算节文本里
    budget_section = md.split("## 预算", 1)[1].split("## 贴士", 1)[0]
    assert data["budget"]["tickets"]["items"][0]["name"] in budget_section
    # meal 活动单独渲染：含店名与人均数值
    meal = next(a["meal"] for day in data["days"] for a in day["activities"] if a.get("meal"))
    assert meal["name"] in md
    assert f"人均 ¥{meal['perPerson']}" in md

def test_render_html_lang_attribute(tmp_path):
    # fixture 无顶层 lang 字段，故走显式 lang 参数：默认 zh → zh-CN，传 en → en
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    zh_out = render_html(data, tmp_path / "plan_zh.html")
    assert '<html lang="zh-CN"' in zh_out.read_text(encoding="utf-8")
    en_out = render_html(data, tmp_path / "plan_en.html", lang="en")
    assert '<html lang="en"' in en_out.read_text(encoding="utf-8")

# ---- 英文版共生成：render_markdown(lang="en")（默认 zh 完全向后兼容） ----

def test_render_markdown_en_sections():
    # 英文节名全集 + 数值内容；默认 lang="zh" 时不含英文节名（向后兼容哨兵）
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    md = render_markdown(data, lang="en")
    for section in ["Overview", "Weather", "Daily Itinerary",
                    "Accommodation", "Budget", "Tips"]:
        assert f"## {section}" in md
    assert f"# {data['title']}" in md
    # 逐日标题：date/weekday/dayLabel/theme 依次拼接
    day0 = data["days"][0]
    assert f"### {day0['date']} {day0['weekday']} {day0['dayLabel']} {day0['theme']}" in md
    # 预算节：英文分类名 + Total/Per person 行，数值不变
    budget_section = md.split("## Budget", 1)[1].split("## Tips", 1)[0]
    for label in ["Transport", "Accommodation", "Food", "Tickets", "Other"]:
        assert label in budget_section
    assert "Total" in budget_section and "Per person" in budget_section
    assert str(data["budget"]["total"]) in budget_section
    assert str(data["budget"]["perPerson"]) in budget_section
    # meal 活动英文行格式：**{name}** ({cuisine}) ¥{perPerson}/person
    meal = next(a["meal"] for day in data["days"] for a in day["activities"] if a.get("meal"))
    assert f"**{meal['name']}** ({meal['cuisine']}) ¥{meal['perPerson']}/person" in md
    zh_md = render_markdown(data)
    assert "## Overview" not in zh_md and "## 概览" in zh_md  # 默认 zh 不受影响


# ---- M2b Task 6：人数行透传（不再只取 adults）+ 人均分母用总人数 ----

def test_markdown_party_line_full():
    """人数行拼装含儿童/老人（不再只显示 adults）；有 travelers 串时优先用 travelers。"""
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data.pop("travelers", None)                        # 无 travelers 串 → 由三数值拼装
    data["adults"], data["children"], data["elders"] = 2, 1, 1
    assert "- 人数：2 成人 1 儿童 1 老人" in render_markdown(data)
    data2 = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data2["travelers"] = "2 成人 1 儿童"               # 有串 → 优先使用 travellers
    assert "- 人数：2 成人 1 儿童" in render_markdown(data2)


def test_normalize_per_person_uses_total_party():
    """人均分母 = adults + children + elders：总预算 6000 / 3 人 → 人均 2000；
    三数值缺失时依次回退 total_party → adults → 1。"""
    from trip_agent.assets import generate as g
    data = {"days": [], "adults": 2, "children": 1, "elders": 0,
            "budget": {"transport": {"items": [{"name": "包车", "cost": 6000}],
                                     "subtotal": 6000},
                       "total": 6000, "perPerson": 6000}}
    g.normalize(data, [])
    assert data["budget"]["total"] == 6000
    assert data["budget"]["perPerson"] == 2000         # 6000 ÷ (2+1+0)
    data2 = {"days": [], "total_party": 3,             # 三数值缺失 → 回退 total_party
             "budget": {"transport": {"items": [{"name": "包车", "cost": 6000}],
                                      "subtotal": 6000},
                        "total": 6000, "perPerson": 6000}}
    g.normalize(data2, [])
    assert data2["budget"]["perPerson"] == 2000


# ---- M2b Task 4：逐日温度回填 + 渲染容错（消灭 undefined°） ----

def test_normalize_backfills_weather_temps():
    """days[].weather 缺 high/low 或非数值 → 用传入的逐日温度回填；无回填源 → 删除键。"""
    from trip_agent.assets import generate as g
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data["days"][0]["weather"].pop("high")
    data["days"][0]["weather"].pop("low")            # 完全缺失
    data["days"][1]["weather"]["high"] = "0"         # 非数值（字符串）
    weather_daily = [{"day": i + 1, "condition": "晴", "high": 10 + i, "low": i}
                     for i in range(len(data["days"]))]
    g.normalize(data, [], weather_daily)
    assert data["days"][0]["weather"]["high"] == 10
    assert data["days"][0]["weather"]["low"] == 0
    assert data["days"][1]["weather"]["high"] == 11  # 字符串被数值回填覆盖
    # 无回填源且已缺 → 删除键，绝不留 None/字符串
    data2 = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data2["days"][0]["weather"].pop("high")
    g.normalize(data2, [], [])
    assert "high" not in data2["days"][0]["weather"]
    assert set(data2["days"][0]["weather"]) == {"icon", "low"}  # 无多余键


def test_normalize_default_path_leaves_temps_untouched():
    """文档-实现一致：weather_daily 缺省(None) 时不做任何温度对齐（旧调用方零改动）。"""
    from trip_agent.assets import generate as g
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data["days"][0]["weather"]["high"] = None     # 非数值（None）
    data["days"][0]["weather"]["low"] = "3"       # 非数值（字符串）
    g.normalize(data, [])                          # 缺省 weather_daily → 默认路径
    assert data["days"][0]["weather"]["high"] is None   # 原样保留，未被清理
    assert data["days"][0]["weather"]["low"] == "3"


def test_weather_render_omits_temp_when_missing(tmp_path):
    """缺温度 tripData 用真实 template 渲染后，页面执行 JS 的结果里 undefined 出现 0 次。"""
    from playwright.sync_api import sync_playwright
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    for day in data["days"]:
        day["weather"].pop("high", None)
        day["weather"].pop("low", None)              # 逐日温度整段缺失
    data["weather"]["avgHigh"] = None                # markdown 顶部温度缺失
    data["weather"]["avgLow"] = None
    out = render_html(data, tmp_path / "plan.html")
    assert out.read_text(encoding="utf-8").count("undefined") == 0   # 源文本层兜底
    md = render_markdown(data)
    assert md.count("undefined") == 0 and "None" not in md           # markdown 同步容错
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_context(locale="en-US").new_page()
        page.goto(out.resolve().as_uri())
        page.wait_for_selector(".day-card", timeout=10_000)
        dom = page.content()                         # 真实执行页面 JS 后的 DOM
        browser.close()
    assert dom.count("undefined") == 0


# ---- M2b Task 6 修复轮：英文产物人数不得出现中文（markdown 与 HTML hero 双路径） ----

def test_en_party_lines_and_hero_localized(tmp_path):
    """已校正人数（travelers 为中文串）时，英文 markdown 人数行与英文 HTML hero
    都必须英文化（由三数值确定性拼装，绝不渲染中文）；中文产物保持原行为。"""
    import re
    from playwright.sync_api import sync_playwright
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data["travelers"] = "2 成人 1 儿童"                 # 已校正人数（中文串）
    data["adults"], data["children"], data["elders"] = 2, 1, 0

    # 中文产物：保持正确行为不变
    assert "- 人数：2 成人 1 儿童" in render_markdown(data)

    # 英文 markdown：人数行英文化，不含中文人数
    en_md = render_markdown(data, lang="en")
    party_lines = [l for l in en_md.splitlines()
                   if l.startswith("- Party:") or l.startswith("- Travelers:")]
    assert party_lines == ["- Travelers: 2 adults, 1 child",
                           "- Party: 2 adults, 1 child"], party_lines
    assert "2 成人 1 儿童" not in en_md
    for zh_word in ("成人", "儿童", "老人"):
        assert zh_word not in "\n".join(party_lines)

    # 英文 HTML：静态 hero 占位符英文化
    out = render_html(data, tmp_path / "plan-en.html", lang="en")
    html = out.read_text(encoding="utf-8")
    m = re.search(r'<span id="heroTravelers">(.*?)</span>', html)
    assert m and "2 adults, 1 child" in m.group(1), m.group(1) if m else None

    # 英文 HTML：页面 JS 执行后 hero 仍为英文（JS 从内嵌数据拼装，不取中文串）
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_context(locale="en-US").new_page()
        page.goto(out.resolve().as_uri())
        page.wait_for_selector(".day-card", timeout=10_000)
        hero = page.inner_text("#heroTravelers").strip()
        browser.close()
    assert hero == "2 adults, 1 child", hero

    # 中文 HTML：hero 人数保持中文
    zh_html = render_html(data, tmp_path / "plan-zh.html").read_text(encoding="utf-8")
    assert "2 成人 1 儿童" in zh_html


# ---- 酒店要素：客人已自订住宿的页面语义（已自订 / 不计入预算） ----

def test_render_html_booked_hotel_vs_recommended(tmp_path):
    """已自订：徽章「已自订」、价格行换成不计入预算说明、节标题「住宿安排」；
    未自订（默认 fixture）：仍为「推荐」徽章 + 价格行，旧行为不变。"""
    from playwright.sync_api import sync_playwright
    base = json.loads(FIXTURE.read_text(encoding="utf-8"))
    booked = json.loads(FIXTURE.read_text(encoding="utf-8"))
    booked["hotels"] = [{"name": "北京王府井希尔顿", "area": "", "pricePerNight": 0,
                         "highlights": "", "rating": "", "booked": True}]
    booked["budget"]["accommodation"] = {"items": [], "subtotal": 0}
    booked_out = render_html(booked, tmp_path / "booked.html")
    rec_out = render_html(base, tmp_path / "recommended.html")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_context(locale="en-US").new_page()
        page.goto(booked_out.resolve().as_uri())
        page.wait_for_selector(".hotel-card", timeout=10_000)
        booked_view = {
            "badge": page.inner_text(".hotel-badge").strip(),
            "note": page.inner_text(".hotel-booked-note").strip(),
            "title": page.inner_text("#hotelSectionTitle").strip(),
            "has_price": page.query_selector(".hotel-price") is not None,
        }
        page.goto(rec_out.resolve().as_uri())
        page.wait_for_selector(".hotel-card", timeout=10_000)
        rec_view = {
            "badge": page.inner_text(".hotel-badge").strip(),
            "has_price": page.query_selector(".hotel-price") is not None,
            "title": page.inner_text("#hotelSectionTitle").strip(),
        }
        browser.close()

    assert booked_view["badge"] == "已自订"
    assert "不计入预算" in booked_view["note"]
    assert booked_view["title"] == "住宿安排"
    assert booked_view["has_price"] is False          # 已自订不显示「¥0/晚」
    assert rec_view["badge"] == "推荐"                 # 未自订行为不变
    assert rec_view["has_price"] is True
    assert rec_view["title"] == "住宿推荐"


def test_markdown_booked_hotel_line():
    """已自订住宿：markdown 住宿节不显示「¥0/晚」，改述已自订不计入预算（中英一致）。"""
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data["hotels"] = [{"name": "北京王府井希尔顿", "area": "王府井", "pricePerNight": 0,
                       "highlights": "五星", "rating": "4.8", "booked": True}]
    zh_md = render_markdown(data)
    assert "北京王府井希尔顿" in zh_md and "已自订，费用不计入预算" in zh_md
    assert "¥0/晚" not in zh_md
    en_md = render_markdown(data, lang="en")
    assert "Pre-booked by guest" in en_md and "¥0/night" not in en_md


def test_review_layer_scopes_edit_button_positioning():
    """评审层必须给「可评审单元」建立定位上下文（2026-12-20 按钮错位修复的回归锁）。

    .rv-edit-btn 是 position:absolute; top:8; right:8，依赖所挂单元自己定位。修复前
    .day-header（每日主题）与 .tip-card（贴士）都是 static，祖先链全 static → 10 个按钮
    （days[0..3].theme + tips[0..5]）回落到初始包含块、全挤在整页右上角（实测离卡片
    6000+px）。此规则只声明在评审层，正式页模板不受影响。
    """
    tpl = (pathlib.Path(__file__).resolve().parents[1] / "trip_agent" / "assets"
           / "review-layer.html").read_text(encoding="utf-8")
    assert "[data-rv-target] { position: relative; }" in tpl
    # 必须排在 .rv-edit-btn 的绝对定位之前（同优先级下靠后声明会覆盖，顺序错了就等于没加）
    assert tpl.index("[data-rv-target] { position: relative; }") < tpl.index(
        ".rv-edit-btn {")


def test_review_layer_draft_key_is_scoped_by_dir():
    """评审页草稿键必须带行程目录（2026-12-20 跨单串味的回归锁）。

    只带版本号会让「评审版本号相同的不同行程」共用同一个 localStorage 草稿槽：
    实测 plan-5aef2669 的 v2 草稿（budget 五分类「去掉这段」）被 plan-e8f48b58 的
    v2 页面原样恢复，用户从未写过却被计入「已填写 5 条调整」并随提交发出。
    """
    tpl = (pathlib.Path(__file__).resolve().parents[1] / "trip_agent" / "assets"
           / "review-layer.html").read_text(encoding="utf-8")
    assert "var LS_KEY = 'tripReview:draft:' + DIR + ':v' + VERSION;" in tpl
    # DIR 必须先于 LS_KEY 赋值，否则拼出的键里 DIR 是 undefined（键退化成全局）
    assert tpl.index("var DIR = (function ()") < tpl.index("var LS_KEY = ")


# ---- 深度模式 Task 4：E7 可靠度声明区 + 深度徽章（模板条件渲染；普通页零变化） ----

def test_deep_badge_and_reliability_section(tmp_path):
    """深度页（generationMode="deep" + reliability）：中英页都显示 hero 徽章与声明区，
    等级值是中文键（英文页靠 UI.REL_LEVEL 映射成英文标签），class 按等级映射；
    未知键/未知等级原样显示（class rel-other）；普通页（无两键）两者都不可见；
    三份渲染产物都不得新增字面量 undefined。"""
    from playwright.sync_api import sync_playwright
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data["generationMode"] = "deep"
    data["reliability"] = {"hotels": "参考", "poi_facts": "实查", "weather": "估算", "custom": "神秘"}
    zh = render_html(data, tmp_path / "plan.html")
    en = render_html(data, tmp_path / "plan-en.html", lang="en")
    normal = render_html(json.loads(FIXTURE.read_text(encoding="utf-8")), tmp_path / "normal.html")
    for f in (zh, en, normal):
        assert f.read_text(encoding="utf-8").count("undefined") == 0      # 不得新增字面量
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_context(locale="zh-CN").new_page()
        page.goto(zh.resolve().as_uri()); page.wait_for_selector(".day-card", timeout=10_000)
        assert page.is_visible("#deepBadge") and page.is_visible("#sec-reliability")
        assert page.inner_text("#deepBadge").strip() == "深度思考"
        assert page.inner_text("#sec-reliability .section-title").strip() == "数据可靠度"
        items = page.locator("#reliabilityList .rel-item").all_text_contents()
        chips = " ".join(items)
        assert "住宿" in chips and "网络参考" in chips and "景点" in chips and "实时查询" in chips and "天气" in chips and "估算" in chips
        assert ["住宿" in it for it in items] == [True, False, False, False]   # 插入顺序
        assert "custom" in items[3] and "神秘" in items[3]                     # 未知键/等级原样显示
        assert page.locator("#reliabilityList .rel-chip.rel-ref").count() == 1
        assert page.locator("#reliabilityList .rel-chip.rel-live").count() == 1
        assert page.locator("#reliabilityList .rel-chip.rel-est").count() == 1
        assert page.locator("#reliabilityList .rel-chip.rel-other").count() == 1
        page.goto(en.resolve().as_uri()); page.wait_for_selector(".day-card", timeout=10_000)
        assert page.is_visible("#deepBadge") and page.is_visible("#sec-reliability")
        assert "Live lookup" in page.locator("#reliabilityList").text_content()   # 英文页值仍是中文等级键 → 映射成功
        assert "Hotels" in page.locator("#reliabilityList").text_content() and "Web reference" in page.locator("#reliabilityList").text_content()
        assert page.locator("#reliabilityList .rel-item").count() == 4
        page.goto(normal.resolve().as_uri()); page.wait_for_selector(".day-card", timeout=10_000)
        assert not page.is_visible("#deepBadge") and not page.is_visible("#sec-reliability")
        browser.close()


def test_reliability_range_label_bilingual(tmp_path):
    """深度数据 reliability={"hotels": "实查(区间)"}（飞猪酒店掩码价）→ 中文页芯片含
    「实时查询(价格区间)」，英文页含「Live lookup (price range)」（UI.REL_LEVEL 补键映射）。"""
    from playwright.sync_api import sync_playwright
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data["generationMode"] = "deep"
    data["reliability"] = {"hotels": "实查(区间)"}
    zh = render_html(data, tmp_path / "plan.html")
    en = render_html(data, tmp_path / "plan-en.html", lang="en")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_context(locale="zh-CN").new_page()
        page.goto(zh.resolve().as_uri()); page.wait_for_selector(".day-card", timeout=10_000)
        assert "实时查询(价格区间)" in page.locator("#reliabilityList").text_content()
        page.goto(en.resolve().as_uri()); page.wait_for_selector(".day-card", timeout=10_000)
        assert "Live lookup (price range)" in page.locator("#reliabilityList").text_content()
        browser.close()


# ---- B1 主题化：data-theme 属性 + classic 零变化机器门 + imperial 九变量块 ----

TEMPLATE = pathlib.Path(__file__).parent.parent / "trip_agent" / "assets" / "template.html"

def test_theme_attribute_five_and_fallback(tmp_path):
    for theme in ["classic", "imperial", "seaside", "highland", "snow"]:
        d = json.loads(FIXTURE.read_text(encoding="utf-8")); d["theme"] = theme
        out = render_html(d, tmp_path / ("t_%s.html" % theme))
        assert ('data-theme="%s"' % theme) in out.read_text(encoding="utf-8")
    d = json.loads(FIXTURE.read_text(encoding="utf-8")); d["theme"] = "neon"
    out = render_html(d, tmp_path / "t_neon.html")
    assert 'data-theme="classic"' in out.read_text(encoding="utf-8")
    out = render_html(json.loads(FIXTURE.read_text(encoding="utf-8")), tmp_path / "t_none.html")
    assert 'data-theme="classic"' in out.read_text(encoding="utf-8")

def test_classic_theme_css_unchanged():
    css = TEMPLATE.read_text(encoding="utf-8")
    assert "--grad-end: #8B5CF6;" in css
    assert "--hero-grad: linear-gradient(135deg, #0EA5E9 0%, #6366F1 50%, #8B5CF6 100%);" in css
    assert '[data-theme="classic"]' not in css          # classic 不写覆盖块
    assert "background: var(--hero-grad);" in css       # hero 纳入变量
    assert css.count("var(--primary), var(--grad-end)") == 3  # 日期徽章/酒店卡/页脚线三处

def test_imperial_block_nine_vars():
    css = TEMPLATE.read_text(encoding="utf-8")
    m = re.search(r'\[data-theme="imperial"\]\s*\{(.*?)\}', css, re.S)
    assert m, "缺少 imperial 覆盖块"
    block = m.group(1)
    for token in ["#B91C1C", "#991B1B", "#FEE2E2", "#FEF2F2",
                  "#D97706", "#B45309", "#FEF3C7", "--grad-end", "--hero-grad"]:
        assert token in block
    assert "#0EA5E9" not in block  # 不残留 classic 蓝

def test_imperial_hero_skyline_gated():
    """imperial 皇城头图建筑剪影（2026-12-28 用户口径）：模板含剪影 DOM
    （长城城墙/烽火台/故宫重檐大殿）与门控 CSS——仅 imperial 显示，其余
    主题（含 classic）display:none 不受影响。"""
    html = TEMPLATE.read_text(encoding="utf-8")
    assert 'class="hero-skyline"' in html          # 剪影 DOM 存在
    for token in ["烽火台", "长城", "故宫"]:        # 结构注释可读性（防误删成空壳）
        assert token in html
    assert '[data-theme="imperial"] .hero-skyline' in html   # imperial 门控显示
    assert re.search(r"\.hero-skyline\s*\{\s*display:\s*none", html)  # 缺省隐藏

def test_imperial_hero_moon_independent_circle():
    """月亮独立于剪影 SVG（2026-12-28 用户反馈「月亮不圆」修复）：skyline 用
    preserveAspectRatio=none 随容器宽压缩，SVG 内圆必变形（竖椭圆）；月亮改为
    独立 CSS 正圆元素（border-radius:50% 固定宽高），任何容器宽度下都正圆。"""
    html = TEMPLATE.read_text(encoding="utf-8")
    svg = re.search(r'<svg class="hero-skyline".*?</svg>', html, re.S)
    assert svg, "缺少剪影 SVG"
    assert 'cx="1210"' not in svg.group(0)                  # 月亮（cx1210 大圆）已迁出 SVG
    assert 'class="hero-moon"' in html                      # 独立月亮元素存在
    moon = re.search(r'\[data-theme="imperial"\] \.hero-moon\s*\{(.*?)\}', html, re.S)
    assert moon, "缺少月亮门控样式"
    assert "border-radius: 50%" in moon.group(1)            # 正圆保证
    assert re.search(r"width:\s*\d+px.*?height:\s*\d+px", moon.group(1), re.S)  # 固定宽高

# ---- 批C Task 9：familyNote 机械清理 + .family-tag 渲染 + 声明区「人群适配」 ----

def test_family_note_rendered_and_cleaned(tmp_path):
    from playwright.sync_api import sync_playwright
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data["children"] = 1
    day = next(d for d in data["days"] if len(d.get("activities", [])) >= 2)
    acts = day["activities"]
    acts[0]["familyNote"] = "午门有无障碍坡道，可全程推车"
    acts[1]["familyNote"] = 123                       # 非 str → normalize 删除
    acts[1].setdefault("name", "占位活动")
    long_note = "长" * 130
    acts[-1]["familyNote"] = long_note                # 超 120 → 截断（与 acts[0] 不同条时生效）
    data["reliability"] = {"crowd": "参考"}
    out = render_html(data, tmp_path / "plan.html")
    assert acts[0]["familyNote"] == "午门有无障碍坡道，可全程推车"
    assert "familyNote" not in acts[1]
    if acts[-1] is not acts[0]:
        assert acts[-1]["familyNote"] == long_note[:120]
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_context(locale="en-US").new_page()
        page.goto(out.resolve().as_uri())
        page.wait_for_selector(".family-tag", timeout=10_000)
        dom = page.content()
        tag = page.inner_text(".family-tag").strip()
        browser.close()
    assert tag.startswith("👶") and "午门有无障碍坡道" in tag
    assert "人群适配" in dom

