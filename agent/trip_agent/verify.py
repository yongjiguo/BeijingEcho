# agent/trip_agent/verify.py
"""Playwright headless page verification: console errors + DOM assertions (N5 自动验收).

打开本地 file:// 渲染页，收集 console/pageerror，并对五个选择器做数量/文本断言：
passed = console 0 错误 且 全部 DOM 断言通过。
"""
import pathlib
from dataclasses import dataclass, field

from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright


@dataclass
class VerifyReport:
    console_errors: list[str] = field(default_factory=list)
    dom: dict = field(default_factory=dict)
    passed: bool = False


_MONEY_TOLERANCE = 0.01


def _parse_money(text) -> float | None:
    """页面金额文本 → float：剥 ¥/千分位逗号/空白后 float；不可解析返回 None。"""
    cleaned = str(text).replace("¥", "").replace(",", "").replace(" ", "")
    try:
        return float(cleaned)
    except ValueError:
        return None


def verify_page(html_path: pathlib.Path, trip_data: dict) -> VerifyReport:
    """用 headless Chromium 打开渲染页，返回 VerifyReport（console_errors / dom / passed）。"""
    report = VerifyReport()
    days = trip_data.get("days", [])
    # 预算合计按数值断言（Task 9 修复裁决）：页面由 JS toLocaleString 渲染，
    # en-US 下非整数无尾零（"19,404.5"），文本逐字比对会对合法页面假阴性。
    expected_total = round(float((trip_data.get("budget") or {}).get("total", 0)), 2)
    expected = {
        "days": len(days),
        "acts": sum(len(d.get("activities", [])) for d in days),
        "meals": sum(1 for d in days for a in d.get("activities", []) if a.get("meal")),
        "tips": len(trip_data.get("tips", [])),
        "budget_total": expected_total,
    }

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            # locale 锁 en-US：保证 toLocaleString 千分位格式与 _parse_money 断言确定性一致
            page = browser.new_context(locale="en-US").new_page()
            page.on("console", lambda m: report.console_errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: report.console_errors.append(str(e)))
            page.goto(pathlib.Path(html_path).resolve().as_uri())
            try:
                page.wait_for_selector(".day-card", timeout=10_000)
            except PlaywrightTimeout:
                pass  # 页面完全未渲染：evaluate 的 0 计数会让断言失败并反映在报告中
            report.dom = page.evaluate("""() => ({
                days: document.querySelectorAll('.day-card').length,
                acts: document.querySelectorAll('.tl-item').length,
                meals: document.querySelectorAll('.meal-card').length,
                tips: document.querySelectorAll('.tip-card').length,
                budget_total: (document.querySelector('.budget-total-amount') || {}).textContent || '',
            })""")
        finally:
            browser.close()

    page_total = _parse_money(report.dom.get("budget_total") or "")
    checks = (
        report.dom.get("days") == expected["days"],
        report.dom.get("acts") == expected["acts"],
        report.dom.get("meals") == expected["meals"],
        report.dom.get("tips") == expected["tips"],
        page_total is not None
        and abs(page_total - expected["budget_total"]) <= _MONEY_TOLERANCE,
    )
    report.passed = not report.console_errors and all(checks)
    return report
