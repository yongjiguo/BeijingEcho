# agent/tests/test_verify.py
import json, pathlib
from trip_agent.render.html import render_html
from trip_agent.verify import verify_page

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "beijing_trip.json"

def test_passes_on_good_render(tmp_path):
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    out = render_html(data, tmp_path / "plan.html")
    report = verify_page(out, data)
    assert report.passed, report.console_errors + [str(report.dom)]
    assert report.dom["days"] == len(data["days"])

def test_fails_on_broken_page(tmp_path):
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    out = render_html(data, tmp_path / "plan.html")
    text = out.read_text(encoding="utf-8").replace("tl-item", "tl-xxx")
    out.write_text(text, encoding="utf-8")
    report = verify_page(out, data)
    assert not report.passed

def test_fails_on_missing_tip_card(tmp_path):
    # broken 变体：JS 渲染时丢弃第一条 tip → tips 数量断言失败，其余断言仍过
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    out = render_html(data, tmp_path / "plan.html")
    text = out.read_text(encoding="utf-8").replace(
        "renderTips(tripData.tips);", "renderTips(tripData.tips.slice(1));")
    assert text != out.read_text(encoding="utf-8")
    out.write_text(text, encoding="utf-8")
    report = verify_page(out, data)
    assert not report.passed
    assert report.dom["tips"] == len(data["tips"]) - 1
