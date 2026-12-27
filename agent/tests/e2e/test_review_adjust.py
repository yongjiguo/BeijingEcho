"""E2E 第一层：评审页 iframe 内的「调整」交互（零 token、真浏览器 + 真服务 + 真产物）。

覆盖两个历史事故的回归：
- 「调整按钮错位」——按钮是 position:absolute，早期 .day-header / .tip-card 无定位上下文，
  10 个按钮跑到整页右上角叠成一堆；本层用**几何断言**（按钮矩形必须落进自己所属单元）
  把这条锁死，纯查 DOM 存在性是锁不住的。
- 「评审草稿跨单串台」——localStorage 草稿键早期只带版本号，同名 v1 的两单共用一格；
  本层用两单（review_run / other_review_run）验键按行程目录隔离。

全真口径：不伪造任何 HTTP 响应。需要模型的路径（提交修订成功、定版）不在本层——本层
只跑确定性路径，其中「只删门票不改景点」的 422 是服务端**调用模型之前**的静态预检
（review.infeasible_ticket_removal），故真实可复现且零 token。

跑法：`cd agent && ./.venv/bin/python -m pytest -m e2e tests/e2e/test_review_adjust.py`
"""
from __future__ import annotations

import json

import pytest

pytestmark = pytest.mark.e2e


# ---------- 小工具 ----------

def review_url(run: dict) -> str:
    """评审页 URL（与 conftest 同口径，就地实现避免重复导入 conftest 模块）。"""
    return "%s/t/%s/review" % (run["base"], run["dir"])


def _adjust_count(page) -> int:
    """评审页底部计数「已填写 N 条调整」里的 N。"""
    return int(page.eval_on_selector("#rvCount", "el => el.querySelector('b').textContent"))


def _wait_count(page, n: int) -> None:
    page.wait_for_function(
        "n => document.querySelector('#rvCount b').textContent === String(n)", arg=n)


def _wait_toast(page, needle: str, timeout: int = 15000) -> str:
    """等 toast 出现且包含 needle，返回其全文。"""
    page.wait_for_function(
        "t => { const el = document.querySelector('#rvToast');"
        " return el && el.classList.contains('rv-show') && el.textContent.indexOf(t) >= 0; }",
        arg=needle, timeout=timeout)
    return page.inner_text("#rvToast")


# ---------- 挂载与几何 ----------

def test_review_page_mounts_one_adjust_button_per_unit(page, review_run):
    """每个可评审单元都恰好挂一枚「调整」按钮（数量一一对应）。"""
    page.goto(review_url(review_run))
    # 等挂载完成：`#rvCount` 是静态标记，boot() 在 DOMContentLoaded 才给单元挂「调整」按钮，
    # 只等 #rvCount 可能在按钮挂上之前就返回。故等一枚真实按钮出现再数。
    page.wait_for_selector("[data-rv-target] .rv-edit-btn")

    units = page.eval_on_selector_all("[data-rv-target]", "els => els.length")
    btns = page.eval_on_selector_all(
        ".rv-edit-btn, .rv-edit-inline", "els => els.length")
    assert units > 0
    assert units == btns, "可评审单元与「调整」按钮数量不等：有单元漏挂或重复挂"

    # 挂载映射（夹具固定：7 天主题 / 1 家酒店 / 5 类预算 / 8 条贴士）
    assert page.eval_on_selector_all(
        '[data-rv-target$=".theme"]', "els => els.length") == 7
    assert page.eval_on_selector_all(
        '[data-rv-target^="hotels["]', "els => els.length") == 1
    assert page.eval_on_selector_all(
        '[data-rv-target^="budget."]', "els => els.length") == 5
    assert page.eval_on_selector_all(
        '[data-rv-target^="tips["]', "els => els.length") == 9

    assert _adjust_count(page) == 0


def test_every_adjust_button_sits_inside_its_own_unit(page, review_run):
    """几何断言：绝对定位的「调整」按钮必须落在其所属单元矩形内（锁「按钮错位」）。"""
    page.goto(review_url(review_run))
    page.wait_for_selector(".rv-edit-btn")

    offenders = page.evaluate(
        """() => {
          const out = [];
          document.querySelectorAll('.rv-edit-btn').forEach(btn => {
            const unit = btn.closest('[data-rv-target]');
            if (!unit) { out.push({target: null, reason: 'no-unit'}); return; }
            const b = btn.getBoundingClientRect(), u = unit.getBoundingClientRect();
            const inside = b.left >= u.left - 1 && b.right <= u.right + 1
                        && b.top >= u.top - 1 && b.bottom <= u.bottom + 1;
            if (!inside) {
              out.push({target: unit.dataset.rvTarget,
                        btn: [b.left, b.top, b.right, b.bottom],
                        unit: [u.left, u.top, u.right, u.bottom]});
            }
          });
          return out;
        }"""
    )
    assert offenders == [], "「调整」按钮跑出了自己的单元（错位回归）：%s" % offenders


# ---------- 填写 / 保存 / 计数 ----------

def test_click_tip_adjust_opens_box_and_fills_count(page, review_run):
    """点贴士的「调整」→ 出输入框；写入文本 → 计数变 1、单元高亮、按钮变「保存」。"""
    page.goto(review_url(review_run))
    page.wait_for_selector('[data-rv-target="tips[0]"] .rv-edit-btn')

    page.click('[data-rv-target="tips[0]"] .rv-edit-btn')
    box = page.locator('.rv-box[data-for="tips[0]"]')
    box.wait_for(state="visible")
    assert "调整：" in box.locator(".rv-box-head").inner_text()

    page.fill('.rv-box[data-for="tips[0]"] textarea', "这条贴士精简到一句话")
    _wait_count(page, 1)

    unit = page.locator('[data-rv-target="tips[0]"]')
    assert "rv-filled" in (unit.get_attribute("class") or "")
    assert page.inner_text('[data-rv-target="tips[0]"] .rv-edit-btn') == "保存"


def test_save_box_shows_persisted_note_and_clear_resets(page, review_run):
    """填完点单元上的「保存」→ 出现「已保存调整：…」回显；点「清除」回显与计数一起归零。"""
    page.goto(review_url(review_run))
    page.click('[data-rv-target="tips[1]"] .rv-edit-btn')
    page.fill('.rv-box[data-for="tips[1]"] textarea', "补一句预约提醒")
    _wait_count(page, 1)

    page.click('[data-rv-target="tips[1]"] .rv-edit-btn')  # 此时按钮已是「保存」
    saved = page.locator('.rv-saved[data-for="tips[1]"]')
    saved.wait_for(state="visible")
    assert "已保存调整：" in saved.inner_text()
    assert "补一句预约提醒" in saved.inner_text()
    assert _adjust_count(page) == 1

    page.click('.rv-saved[data-for="tips[1]"] .rv-saved-clear')
    page.wait_for_function(
        "() => !document.querySelector('.rv-saved[data-for=\"tips[1]\"]')")
    _wait_count(page, 0)


def test_draft_persists_in_localstorage_and_restores_on_reload(page, review_run):
    """草稿落到按目录隔离的 localStorage 键；刷新后计数与文本一起恢复。"""
    page.goto(review_url(review_run))
    page.click('[data-rv-target="tips[2]"] .rv-edit-btn')
    page.fill('.rv-box[data-for="tips[2]"] textarea', "把这条改成预约提醒")
    _wait_count(page, 1)

    key = "tripReview:draft:%s:v1" % review_run["dir"]
    raw = page.evaluate("k => localStorage.getItem(k)", key)
    assert raw, "草稿未写入 localStorage（键 %s）" % key
    assert "把这条改成预约提醒" in json.loads(raw)["items"]["tips[2]"]

    page.reload()
    page.wait_for_selector("[data-rv-target] .rv-edit-btn")
    _wait_count(page, 1)  # 恢复后仍算 1 条


def test_draft_is_scoped_per_trip_dir(page, review_run, other_review_run):
    """同一浏览器里两单各写各的草稿：键含目录名，跨单不串台。"""
    page.goto(review_url(review_run))
    page.click('[data-rv-target="tips[0]"] .rv-edit-btn')
    page.fill('.rv-box[data-for="tips[0]"] textarea', "第一单的意见")
    _wait_count(page, 1)

    k1 = "tripReview:draft:%s:v1" % review_run["dir"]
    k2 = "tripReview:draft:%s:v1" % other_review_run["dir"]
    assert page.evaluate("k => localStorage.getItem(k)", k1)
    assert page.evaluate("k => localStorage.getItem(k)", k2) is None

    # 换到第二单：不得看到第一单的草稿残留
    page.goto(review_url(other_review_run))
    page.wait_for_selector("[data-rv-target] .rv-edit-btn")  # 等新页挂载完成再判定
    assert _adjust_count(page) == 0
    assert page.locator(".rv-saved").count() == 0


# ---------- 整体意见 / 本版改动 面板 ----------

def test_overall_and_changes_panels_toggle(page, review_run):
    """顶栏两个面板钮各自开合（「整体意见」「本版改动」）。"""
    page.goto(review_url(review_run))
    page.wait_for_selector("#rvOverallBtn")

    assert "rv-open" not in (page.get_attribute("#rvOverallPanel", "class") or "")
    page.click("#rvOverallBtn")
    assert "rv-open" in (page.get_attribute("#rvOverallPanel", "class") or "")
    page.click("#rvOverallBtn")
    assert "rv-open" not in (page.get_attribute("#rvOverallPanel", "class") or "")

    page.click("#rvChangesBtn")
    assert "rv-open" in (page.get_attribute("#rvChangesPanel", "class") or "")


# ---------- 服务端往返（真 HTTP） ----------

def test_save_posts_draft_to_server(page, review_run):
    """「保存」真发 POST /api/review/save：服务端落盘 review-draft-v1.json。"""
    page.goto(review_url(review_run))
    page.click("#rvOverallBtn")
    page.fill("#rvOverallText", "整体节奏再放慢一点")

    with page.expect_response(
            lambda r: r.url.endswith("/api/review/save") and r.request.method == "POST"
    ) as ri:
        page.click("#rvSaveBtn")
    assert ri.value.status == 200
    _wait_toast(page, "草稿已保存")

    path = review_run["workdir"] / "review-draft-v1.json"
    assert path.is_file(), "服务端未落盘草稿 %s" % path
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["dir"] == review_run["dir"]
    assert saved["overall"] == "整体节奏再放慢一点"


def test_submit_without_any_edit_is_blocked_client_side(page, review_run):
    """没填任何调整就「提交修订」→ 前端就地提示，不发请求。"""
    page.goto(review_url(review_run))
    page.wait_for_selector("#rvSubmitBtn")

    sent = []
    page.on("request",
            lambda r: sent.append(r.url) if "/api/review/submit" in r.url else None)
    page.click("#rvSubmitBtn")
    _wait_toast(page, "还没有填写任何调整")
    assert sent == [], "空提交不应发出请求"


def test_submit_ticket_only_removal_gets_real_422(page, review_run):
    """只删门票、不动景点 → 服务端真 422（调用模型前的静态预检），toast 出人话提示。"""
    page.goto(review_url(review_run))
    page.wait_for_selector('[data-rv-target="budget.tickets"] .rv-edit-inline')

    page.click('[data-rv-target="budget.tickets"] .rv-edit-inline')
    page.fill('.rv-box[data-for="budget.tickets"] textarea', "删掉这段")
    _wait_count(page, 1)

    with page.expect_response(
            lambda r: r.url.endswith("/api/review/submit") and r.request.method == "POST"
    ) as ri:
        page.click("#rvSubmitBtn")
    resp = ri.value
    assert resp.status == 422

    text = _wait_toast(page, "提交失败")
    assert "门票金额与行程景点硬绑定" in text
    assert "删门票必须同时调整对应景点" in text

    # 422 不得产出新版本评审页
    assert not (review_run["workdir"] / "plan-review-v2.html").exists()
