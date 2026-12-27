"""E2E 第四层：把回归语料 `tests/corpus/openings-10.md` 里**可自动化的确定性项**落成用例。

对应关系（语料编号 → 本文件用例）：
- A1 首屏 hero + 4 个示例按钮且非空白
- A2 点示例只填入输入框、不自动发送
- A3 点「+ 新任务」清空对话并清掉当前任务
- I3 刷新后仍回到同一个任务
- I5 移除任务的应用内二次确认：取消不删 / 确认才删（且恰好一次）/ 触发那一下不算确认
- J1 知识库抽屉右侧滑出、三页签顺序为 事实 / 偏好规则 / 概览
- K2 纯空格消息不发送、不产生对话轮次
- H3 预览卡「新窗口打开」开到当前语言页（中文态 + 英文态）
- H4 结果卡四入口：打开完整行程页 / 复制文字版 / 复制摘要 / English Version

口径：全部零 token（不调模型），真服务 + 真浏览器 + 真实模板离线渲染产物。需要模型裁决的
语料（B/C/D/E/F 组、G6/G7、H5、K3/K4）不在本层——见 openings-10.md 的自动化标记列。

跑法：`cd agent && ./.venv/bin/python -m pytest -m e2e tests/e2e/test_corpus_frontend.py`
"""
from __future__ import annotations

import pytest

from trip_agent.session_store import SessionStore

pytestmark = pytest.mark.e2e

_SESSION_LS_KEY = "tripAgent:session"
_EXAMPLES = [
    "12月26号从成都去北京玩两天，两个人，预算8000",
    "带爸妈去北京4天，走路别太多，住三环内",
    "寒假带娃去北京5天，想看故宫和长城",
    "找个冬天暖和的地方玩4天，预算1万2",
]


def _replay(page, run: dict) -> None:
    """把当前任务设为 run 的会话并重放（等价于刷新回到该任务）。"""
    page.goto(run["base"] + "/")
    page.evaluate("([k, v]) => localStorage.setItem(k, v)", [_SESSION_LS_KEY, run["sid"]])
    page.reload()


def _records(requests: list, needle: str) -> list:
    return [u for u in requests if needle in u]


# ---------- A. 首屏与发送 ----------

def test_a1_home_shows_hero_and_four_examples(page, e2e_env):
    """A1：首屏不是空白页——hero 标题 + 副标题 + 「试试这样问」与 4 个示例按钮。"""
    page.goto(e2e_env["base"] + "/")
    page.locator(".welcome").wait_for(state="visible")
    # .welcome 与示例按钮同一次渲染提交，但显式等按钮出现更稳（异步渲染类断言的通则）
    page.locator(".welcome-chip").first.wait_for(state="visible")

    assert page.inner_text(".welcome-title").strip()
    assert page.inner_text(".welcome-sub").strip()
    assert page.inner_text(".welcome-hint").strip() == "试试这样问"

    chips = page.eval_on_selector_all(".welcome-chip", "els => els.map(e => e.textContent)")
    assert chips == _EXAMPLES  # 4 个示例按钮，文案固定

    # 「非空白」：主容器里有实际内容
    assert len(page.inner_text("#shell").strip()) > 10


def test_a2_clicking_example_fills_input_without_sending(page, e2e_env):
    """A2：点示例按钮 → 文案填入输入框、可编辑，且**不自动发送**。"""
    page.goto(e2e_env["base"] + "/")
    page.locator(".welcome-chip").first.wait_for(state="visible")

    sent: list[str] = []
    page.on("request", lambda r: sent.append(r.url) if "/api/" in r.url else None)

    page.locator(".welcome-chip").first.click()
    # 示例 chip 是「App.prefill state → Composer useEffect → 写入输入框」，隔了一轮渲染；
    # 直接读 value 会偶发读到空串（实测复现），故等值落定再断言。
    page.wait_for_function(
        "exp => { const i = document.querySelector('#chat-input'); return i && i.value === exp; }",
        arg=_EXAMPLES[0])
    assert page.input_value("#chat-input") == _EXAMPLES[0]
    assert page.is_enabled("#send-btn")  # 有内容 → 可发送

    page.wait_for_timeout(300)  # 给可能的自动发送留出时间窗
    assert _records(sent, "/api/chat") == []
    assert page.locator(".bubble").count() == 0
    assert page.locator(".welcome").is_visible()  # 仍停在首屏

    # 可先编辑再发（改一个字，值随之变化）
    page.fill("#chat-input", _EXAMPLES[0] + "，住三环内")
    assert page.input_value("#chat-input").endswith("住三环内")


def test_a3_new_task_clears_conversation_and_current_session(page, finalized_run):
    """A3：点「+ 新任务」→ 对话清空回到首屏空态，当前任务记录被清掉。"""
    _replay(page, finalized_run)
    page.locator(".result-card").wait_for(state="visible")
    assert page.evaluate("k => localStorage.getItem(k)", _SESSION_LS_KEY) == finalized_run["sid"]

    page.click("#new-task-btn")
    page.locator(".welcome").wait_for(state="visible")
    assert page.locator(".result-card").count() == 0
    assert page.locator(".preview-card").count() == 0
    assert page.evaluate("k => localStorage.getItem(k)", _SESSION_LS_KEY) is None


# ---------- I. 任务管理 ----------

def test_i3_reload_returns_to_same_task(page, finalized_run):
    """I3：刷新页面仍回到同一个任务（不落回空态）。"""
    _replay(page, finalized_run)
    page.locator(".result-card").wait_for(state="visible")

    page.reload()
    page.locator(".result-card").wait_for(state="visible")
    assert page.locator(".welcome").count() == 0
    assert page.evaluate("k => localStorage.getItem(k)", _SESSION_LS_KEY) == finalized_run["sid"]


def _throwaway_task(env, dir_name: str) -> tuple[str, object]:
    """造一个**只给本用例用**的任务（附一个磁盘目录），避免删到其它用例共享的夹具。"""
    store = SessionStore(env["db"])
    sid = store.create_session()
    store.add_message(sid, "user", "删除确认测试专用会话")
    workdir = env["runs"] / dir_name
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / "keep.txt").write_text("keep", encoding="utf-8")
    store.set_plan_dir(sid, dir_name)
    return sid, workdir


def _open_drawer(page, base):
    page.goto(base + "/")
    page.click("#task-btn")
    page.locator(".task-drawer.open").wait_for(state="visible")


def test_i5_remove_cancel_does_not_delete(page, e2e_env):
    """I5：点垃圾桶只弹**应用内**确认弹层；点「取消」不得发出任何删除请求。"""
    _throwaway_task(e2e_env, "plan-e2e-del-a")
    _open_drawer(page, e2e_env["base"])

    row = page.locator(".task-item").filter(has_text="删除确认测试专用会话").first
    row.wait_for(state="visible")
    before = page.locator(".task-item").count()

    reqs: list[tuple[str, str]] = []
    page.on("request", lambda r: reqs.append((r.method, r.url)))

    row.locator("button[title='从列表移除']").click()
    mask = page.locator("#confirm-mask")
    mask.wait_for(state="visible")
    assert "从任务列表移除" in page.inner_text(".confirm-title")
    assert "磁盘上的行程产物与行程页面会保留" in page.inner_text(".confirm-note")

    page.click(".confirm-cancel")
    mask.wait_for(state="detached")
    page.wait_for_timeout(400)
    assert [u for m, u in reqs if m == "DELETE"] == []
    assert page.locator(".task-item").count() == before  # 行还在


def test_i5_remove_confirm_deletes_once_and_keeps_artifacts(page, e2e_env):
    """I5：点「确认移除」→ 恰好 1 次 DELETE、行消失；磁盘产物仍在（非破坏性）。"""
    sid, workdir = _throwaway_task(e2e_env, "plan-e2e-del-b")
    _open_drawer(page, e2e_env["base"])

    row = page.locator(".task-item").filter(has_text="删除确认测试专用会话").first
    row.wait_for(state="visible")
    before = page.locator(".task-item").count()

    reqs: list[tuple[str, str]] = []
    page.on("request", lambda r: reqs.append((r.method, r.url)))

    row.locator("button[title='从列表移除']").click()
    page.locator("#confirm-mask").wait_for(state="visible")
    page.wait_for_timeout(400)  # 越过弹层「武装」窗口，模拟人真正去点确认
    page.click(".confirm-ok")

    page.wait_for_function("n => document.querySelectorAll('.task-item').length === n",
                           arg=before - 1)
    dels = [u for m, u in reqs if m == "DELETE"]
    assert len(dels) == 1
    assert dels[0].endswith("/api/sessions/%s" % sid)
    assert (workdir / "keep.txt").is_file()  # 软删除：磁盘产物保留


def test_i5_remove_confirm_ignores_the_triggering_click(page, e2e_env):
    """I5：弹层刚出现的那一下连击（<武装窗口）不算确认——这是原「一碰就删」的防线。"""
    _throwaway_task(e2e_env, "plan-e2e-del-c")
    _open_drawer(page, e2e_env["base"])

    reqs: list[tuple[str, str]] = []
    page.on("request", lambda r: reqs.append((r.method, r.url)))

    # 同一动画帧内：点垃圾桶 → 弹层一出现立刻点「确认移除」（模拟双击第二下/回车余波）
    page.evaluate(
        """() => new Promise((resolve) => {
             const obs = new MutationObserver(() => {
               const ok = document.querySelector('.confirm-ok');
               if (ok) { obs.disconnect(); ok.click(); resolve(); }
             });
             obs.observe(document.body, { childList: true, subtree: true });
             document.querySelector('.task-acts button[title="从列表移除"]').click();
           })""")
    page.wait_for_timeout(500)

    assert [u for m, u in reqs if m == "DELETE"] == []      # 未被误确认
    assert page.locator("#confirm-mask").is_visible()        # 弹层仍在等真正的人工确认


# ---------- J. 知识库抽屉 ----------

def test_j1_kb_drawer_tabs_and_right_side(page, e2e_env):
    """J1：设置图标 → 抽屉从右侧滑出；三页签顺序为 事实 / 偏好规则 / 概览 且可切换。"""
    page.goto(e2e_env["base"] + "/")
    page.click("#kb-btn")
    page.locator(".kb-drawer.open").wait_for(state="visible")

    tabs = page.eval_on_selector_all(".kb-tab", "els => els.map(e => e.textContent.trim())")
    assert tabs == ["事实", "偏好规则", "概览"]
    assert "active" in (page.get_attribute("#kb-tab-facts", "class") or "")

    # 抽屉贴在视口右缘（等动画结束再量）
    page.wait_for_function(
        "() => { const r = document.querySelector('#kb-drawer').getBoundingClientRect();"
        " return Math.abs(r.right - window.innerWidth) < 2; }")

    page.click("#kb-tab-overview")
    # 页签切换是 React state 更新（异步），等渲染提交后再读 class
    page.wait_for_function(
        "() => !document.querySelector('#kb-pane-overview').classList.contains('hidden')")
    assert "hidden" not in (page.get_attribute("#kb-pane-overview", "class") or "")
    assert "hidden" in (page.get_attribute("#kb-pane-facts", "class") or "")


# ---------- K. 边界与鲁棒性 ----------

def test_k2_whitespace_message_is_not_sent(page, e2e_env):
    """K2：只发空格 → 发送禁用、按 Enter 也不发送、不产生对话轮次。"""
    page.goto(e2e_env["base"] + "/")
    page.locator(".welcome").wait_for(state="visible")

    sent: list[str] = []
    page.on("request", lambda r: sent.append(r.url) if "/api/" in r.url else None)

    page.fill("#chat-input", "   ")
    # 发送钮的可用性由 React 据输入值计算（异步渲染），等它落到 disabled 再断言
    page.wait_for_function("() => document.querySelector('#send-btn').disabled")
    assert page.is_disabled("#send-btn")

    page.press("#chat-input", "Enter")
    page.wait_for_timeout(300)
    assert _records(sent, "/api/chat") == []
    assert page.locator(".bubble").count() == 0
    assert page.locator(".welcome").is_visible()


# ---------- H. 产物与多语言 ----------

def test_h3_preview_open_in_new_window(page, finalized_run):
    """H3：预览卡「新窗口打开」→ 新窗口打开**当前语言**正式页（中文页 / 英文页各测一次）。"""
    _replay(page, finalized_run)
    page.locator(".preview-card").wait_for(state="visible")
    dir_name = finalized_run["dir"]

    # 中文态：指向产物目录（服务端按目录出 plan.html）
    assert page.get_attribute(".preview-card .preview-open", "href") == "/t/%s" % dir_name
    with page.expect_popup() as pop_zh:
        page.click(".preview-card .preview-open")
    plan_zh = pop_zh.value
    plan_zh.wait_for_load_state()
    assert plan_zh.url.endswith("/t/%s" % dir_name)
    plan_zh.locator(".day-card").first.wait_for(state="visible")  # 真是行程页，不是 404 空壳

    # 英文态：链接随语言切到英文页
    page.click(".preview-card .lang-btn >> nth=1")
    page.wait_for_function(
        "dir => { const f = document.querySelector('.preview-card iframe');"
        " return f && f.getAttribute('src').endsWith('/t/' + dir + '/plan-en.html'); }",
        arg=dir_name)
    assert page.get_attribute(".preview-card .preview-open", "href").endswith(
        "/t/%s/plan-en.html" % dir_name)
    with page.expect_popup() as pop_en:
        page.click(".preview-card .preview-open")
    plan_en = pop_en.value
    plan_en.wait_for_load_state()
    assert plan_en.url.endswith("/t/%s/plan-en.html" % dir_name)
    plan_en.locator(".day-card").first.wait_for(state="visible")


def test_h4_result_card_four_entries(page, finalized_run):
    """H4：结果卡四入口——①打开完整行程页 ②复制文字版 ③复制摘要 ④English Version。"""
    _replay(page, finalized_run)
    page.locator(".result-card").wait_for(state="visible")
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    page.on("dialog", lambda d: d.accept())  # 剪贴板成功后有 window.alert

    # ① 打开完整行程页（指向产物目录）
    assert page.get_attribute(".result-card .result-actions a.btn-primary", "href") == \
        "/t/%s" % finalized_run["dir"]

    # ② 复制文字版：内容 = /t/<dir>/plan.md 全文（2026-12-25 拆中英半钮，点中文半钮）
    expected_md = (finalized_run["workdir"] / "plan.md").read_text(encoding="utf-8")
    page.click(".result-card button:has-text('复制文字版 中文')")
    page.wait_for_function(
        "exp => navigator.clipboard.readText().then(t => t.trim() === exp.trim())"
        ".catch(() => false)", arg=expected_md)
    clip_md = page.evaluate("() => navigator.clipboard.readText()")
    assert clip_md.strip() == expected_md.strip()

    # ②' 复制文字版 EN：内容 = /t/<dir>/plan-en.md 全文（EN 半钮文案恒为英文）
    expected_md_en = (finalized_run["workdir"] / "plan-en.md").read_text(encoding="utf-8")
    page.click(".result-card button:has-text('Copy text · EN')")
    page.wait_for_function(
        "exp => navigator.clipboard.readText().then(t => t.trim() === exp.trim())"
        ".catch(() => false)", arg=expected_md_en)

    # ③ 复制摘要：六字段文本（以标题开头）——中文半钮
    page.click(".result-card button:has-text('复制摘要 中文')")
    page.wait_for_function(
        "t => navigator.clipboard.readText().then(v => v.indexOf(t) === 0)"
        ".catch(() => false)", arg="北京·明朝史迹与艺术 7 日之旅")
    clip_sum = page.evaluate("() => navigator.clipboard.readText()")
    for label in ("出发日期", "行程", "出行", "总预算", "人均", "天气"):
        assert label + "：" in clip_sum

    # ③' 复制摘要 EN：plan-en.md 头部 + 每日天标题（2026-12-25 起中英摘要都含每天行程；
    # 天标题行剥掉 ### 前缀，以日期行形态存在，如 "12/22 D3 …"；EN 半钮文案恒为英文）
    page.click(".result-card button:has-text('Copy summary · EN')")
    page.wait_for_function(
        "() => navigator.clipboard.readText().then(v => v.length > 0 &&"
        " v.indexOf('## Overview') !== -1 && /^12\\/\\d{2}/m.test(v))"
        ".catch(() => false)")
    clip_sum_en = page.evaluate("() => navigator.clipboard.readText()")
    assert "## Overview" in clip_sum_en
    import re as _re
    assert _re.search(r"^### 12/\d{2}", clip_sum_en, _re.M)   # 每日天标题行
    assert _re.search(r"^- ", clip_sum_en, _re.M)             # 活动步骤行（每天每个步骤）

    # ④ English Version：切到英文页
    page.click(".result-card button:has-text('English Version')")
    page.wait_for_function(
        "dir => { const f = document.querySelector('.preview-card iframe');"
        " return f && f.getAttribute('src').endsWith('/t/' + dir + '/plan-en.html'); }",
        arg=finalized_run["dir"])


def test_plan_page_copy_footer(page, finalized_run):
    """定稿正式页（plan.html）底部四钮（2026-12-25）：plan*.md 兄弟文件在 → 复制区可见；
    文字版=md 全文、摘要=md 头部+每天一行天标题（中英同口径）。"""
    page.goto(finalized_run["base"] + "/t/" + finalized_run["dir"] + "/plan.html")
    page.wait_for_selector("#copyActionsWrap:not([hidden])")
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])

    # 文字版中文：plan.md 全文
    expected_md = (finalized_run["workdir"] / "plan.md").read_text(encoding="utf-8")
    page.click("#copyMdZh")
    page.wait_for_function(
        "exp => navigator.clipboard.readText().then(t => t.trim() === exp.trim())"
        ".catch(() => false)", arg=expected_md)

    # 文字版 EN：plan-en.md 全文
    expected_md_en = (finalized_run["workdir"] / "plan-en.md").read_text(encoding="utf-8")
    page.click("#copyMdEn")
    page.wait_for_function(
        "exp => navigator.clipboard.readText().then(t => t.trim() === exp.trim())"
        ".catch(() => false)", arg=expected_md_en)

    # 摘要中文：md 头部（概览+天气）+ 每日行程整段（含 ### 天标题与活动步骤行，
    # 截到住宿段之前）
    page.click("#copySumZh")
    page.wait_for_function(
        "() => navigator.clipboard.readText().then(v => v.indexOf('## 概览') !== -1"
        " && v.indexOf('## 每日行程') !== -1 && v.indexOf('- ') !== -1"
        " && v.indexOf('## 住宿') === -1)"
        ".catch(() => false)")

    # 摘要 EN：头部（Overview+Weather）+ Daily Itinerary 整段（含步骤行）
    page.click("#copySumEn")
    page.wait_for_function(
        "() => navigator.clipboard.readText().then(v => v.indexOf('## Overview') !== -1"
        " && v.indexOf('## Daily Itinerary') !== -1 && v.indexOf('- ') !== -1"
        " && v.indexOf('## Accommodation') === -1)"
        ".catch(() => false)")


def test_plan_page_lang_tabs(page, finalized_run, review_run):
    """定稿页顶部中英 Tab（2026-12-25）：/t/{dir} 与 plan.html / plan-en.html 三种
    URL 形态都显示、active 随当前语言、点击切换跳转；评审页（/review）不显示。"""
    base, dir_name = finalized_run["base"], finalized_run["dir"]
    page.goto(base + "/t/" + dir_name)
    page.wait_for_selector("#langTabZh:not([hidden])")
    assert "active" in (page.get_attribute("#langTabZh", "class") or "")
    page.click("#langTabEn")
    page.wait_for_url("**/plan-en.html")
    page.wait_for_selector("#langTabEn.active")
    assert "active" not in (page.get_attribute("#langTabZh", "class") or "")
    page.click("#langTabZh")
    page.wait_for_url("**/plan.html")
    page.wait_for_selector("#langTabZh.active")

    # 评审页不显示语言 Tab（plan-en.html HEAD 探测失败的路径 /t/{dir}/review/...）
    page.goto(base + "/t/" + review_run["dir"] + "/review")
    page.wait_for_timeout(800)              # 给探测 IIFE 足够时间（结果应为保持 hidden）
    assert page.get_attribute("#langTabZh", "hidden") is not None
    assert page.get_attribute("#langTabEn", "hidden") is not None
