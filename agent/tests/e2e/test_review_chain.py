"""E2E 第二层：对话侧「评审卡 → 结果卡 + 预览卡」的重放链路（零 token、真服务 + 真浏览器）。

走的是真实历史重放路径：GET /api/sessions/{id} 补给 detail / en_plan_url（方案 A 修的
那条链路），前端 useChat.loadSession 据此把产物卡重建出来。锁两个历史事故：
- 重放出来的结果卡是空壳（六字段全空、只剩「｜预估 ¥0」）——detail 曾写死 null；
- 重放出来的预览卡 English 永远灰禁——en_plan_url 曾写死 null，而英文页其实在磁盘上。

全真口径：不伪造响应；产物用真实模板离线渲染（渲染是纯函数，不调模型），重放走真 HTTP。

跑法：`cd agent && ./.venv/bin/python -m pytest -m e2e tests/e2e/test_review_chain.py`
"""
from __future__ import annotations

import pytest

pytestmark = pytest.mark.e2e

_FIXTURE_TITLE = "北京·明朝史迹与艺术 7 日之旅"
_SESSION_LS_KEY = "tripAgent:session"


def _review_path(run: dict) -> str:
    """评审页的相对路径（前端 href / iframe src 用的就是这个相对形式）。"""
    return "/t/%s/review" % run["dir"]


def _replay(page, run: dict) -> None:
    """把当前任务设为 run 的会话并重放（等价于刷新回到该任务）。"""
    page.goto(run["base"] + "/")
    page.evaluate("([k, v]) => localStorage.setItem(k, v)", [_SESSION_LS_KEY, run["sid"]])
    page.reload()


def test_replay_finalized_run_renders_full_result_card(page, finalized_run):
    """已定版任务重放：结果卡出现，六字段齐全且非空。"""
    _replay(page, finalized_run)

    card = page.locator(".result-card")
    card.wait_for(state="visible")
    assert page.inner_text(".result-title") == _FIXTURE_TITLE

    labels = page.eval_on_selector_all(
        ".result-card .r-item .r-label", "els => els.map(e => e.textContent.trim())")
    values = page.eval_on_selector_all(
        ".result-card .r-item b", "els => els.map(e => e.textContent.trim())")

    assert labels == ["出发日期", "行程", "出行", "总预算", "人均", "天气"]
    assert all(values), "结果卡有字段为空：%s" % values
    assert values[3].startswith("¥") and values[4].startswith("¥")

    # 预览卡（中文页）也在：src 是产物目录 /t/<dir>（服务端按目录返回 plan.html）
    preview = page.locator(".preview-card")
    preview.wait_for(state="visible")
    assert page.get_attribute(".preview-card iframe", "src").endswith(
        "/t/%s" % finalized_run["dir"])


def test_replay_enables_english_and_switches_iframe(page, finalized_run):
    """重放后 English 入口可用：预览卡 English 钮不灰、页内切到 plan-en.html。"""
    _replay(page, finalized_run)
    page.locator(".preview-card").wait_for(state="visible")

    en_btn = page.locator(".preview-card .lang-btn").nth(1)
    assert en_btn.inner_text().strip() == "English"
    assert en_btn.is_enabled(), "English 钮被禁用（en_plan_url 未补给）"

    # 结果卡也有独立入口（en_plan_url 为空时该按钮不渲染——历史事故点）
    assert page.locator(".result-card button", has_text="English Version").count() == 1

    en_btn.click()
    page.wait_for_function(
        "dir => { const f = document.querySelector('.preview-card iframe');"
        " return f && f.getAttribute('src').endsWith('/t/' + dir + '/plan-en.html'); }",
        arg=finalized_run["dir"])


def test_replay_review_stage_shows_live_review_card(page, review_run):
    """未定版任务重放：出评审卡，iframe 指向评审页，且评审页上报 rv-ready 后收起 loading。"""
    _replay(page, review_run)

    card = page.locator(".review-card")
    card.wait_for(state="visible")
    assert page.get_attribute(".review-open", "href") == _review_path(review_run)
    assert page.get_attribute(".review-card iframe", "src") == _review_path(review_run)

    # 评审页 boot 后向父窗口 postMessage(rv-ready) → 父窗口写 note、撤 loading
    page.wait_for_function(
        "() => { const n = document.querySelector('.review-note');"
        " return n && n.textContent.indexOf('在下方评审页逐项调整') >= 0; }")


def test_replay_restores_requirement_bar_and_cta(page, finalized_run):
    """重放要还原「已识别要素」栏与「开始规划」按钮（2026-12-24 修）。

    背景：这两块原先只活在 SSE 的 state 事件里，刷新后整块丢失（用户实测反馈）。
    修复：详情接口补 requirement/missing，前端在消息之后重建 requirement 块，
    要素齐（missing 为空）时再追加 cta 块。夹具的要素是齐的，故两样都该出现。
    """
    _replay(page, finalized_run)

    page.locator(".pill-groups").wait_for(state="visible")
    pills = page.eval_on_selector_all(".pill.ok", "els => els.map(e => e.textContent.trim())")
    assert any("目的地 北京" in p for p in pills)
    assert any("出发地 迪拜" in p for p in pills)
    # 日期 chip 显示起止两个完整日期（4 天：12-26 起 → 12-29 止）
    assert any("日期 2026-12-26 ~ 2026-12-29" in p for p in pills)

    page.locator("#plan-cta").wait_for(state="visible")
    # 两阶段（2026-12-24 口径）：这单还没出过文字摘要 → CTA 停在第一阶段「文字摘要」
    assert "文字摘要" in page.inner_text("#plan-cta")


def test_replay_cta_stage_two_after_text_summary(page, e2e_env):
    """已出过文字摘要的任务重放：CTA 直接进第二阶段「开始规划」，摘要本身也还原成气泡。"""
    from trip_agent.requirement import RequirementState
    from trip_agent.session_store import SessionStore

    store = SessionStore(e2e_env["db"])
    sid = store.create_session()
    store.add_message(sid, "user", "12月26号从成都去北京玩两天，两个人，预算8000")
    store.add_message(sid, "summary",
                      "第 1 天：落地后逛前门大街；第 2 天：慕田峪长城。"
                      "住宿建议前门一带。")
    store.save_state(sid, RequirementState(origin="成都", destination="北京",
                                           start_date="2026-12-26", days=2,
                                           adults=2, budget=8000))

    page.goto(e2e_env["base"] + "/")
    page.evaluate("([k, v]) => localStorage.setItem(k, v)", [_SESSION_LS_KEY, sid])
    page.reload()

    page.locator("#plan-cta").wait_for(state="visible")
    assert "开始规划" in page.inner_text("#plan-cta")      # 阶段二
    assert "文字摘要" not in page.inner_text("#plan-cta")  # 阶段一的按钮已换掉

    # 摘要（role=summary）也作为助手气泡被还原 → 刷新不丢
    bubbles = page.eval_on_selector_all(".bubble", "els => els.map(e => e.textContent)")
    assert any("慕田峪" in t for t in bubbles)


def test_task_drawer_lists_states_and_switches_task(page, e2e_env, review_run, finalized_run):
    """任务抽屉：列出各单状态徽章；点「已定版」那条 → 重放出结果卡。"""
    page.goto(e2e_env["base"] + "/")
    page.click("#task-btn")
    page.locator(".task-drawer.open").wait_for(state="visible")
    # 抽屉容器先出现、列表是异步 fetchSessions() 拉回来的；直接读徽章会偶发读到空集合
    # （实测复现：整套连跑时 assert ('已定版' in set()) 失败）。故等列表项渲染出来再断言。
    page.locator(".task-badge").first.wait_for(state="visible")

    badges = set(page.eval_on_selector_all(
        ".task-badge", "els => els.map(e => e.textContent.trim())"))
    assert badges <= {"对话中", "规划中", "评审中", "已定版"}
    assert "已定版" in badges and "评审中" in badges

    page.locator(".task-item").filter(has_text="已定版").first.click()
    page.locator(".result-card").wait_for(state="visible")
