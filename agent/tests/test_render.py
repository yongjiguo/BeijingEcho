# agent/tests/test_render.py
import json, pathlib, subprocess, sys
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
    assert '<html lang="zh-CN">' in zh_out.read_text(encoding="utf-8")
    en_out = render_html(data, tmp_path / "plan_en.html", lang="en")
    assert '<html lang="en">' in en_out.read_text(encoding="utf-8")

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
