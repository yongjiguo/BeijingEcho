"""E2E 第三层：真调模型的完整链路（规划 → 提交一次调整 → 最终定版）。

**默认不跑**：整条链路要真调模型，一次约 35K–45K tokens。显式打开开关才收集：
    cd agent && E2E_REAL=1 ./.venv/bin/python -m pytest -m e2e tests/e2e/test_review_chain_real.py

口径（2026-12-21 用户确认「全真」）：本层不伪造任何响应或模型输出。规划走真 POST
/api/plan（SSE），提交/定版都点评审页上的真按钮、走真 HTTP。故本层只在需要「真实模型
行为」时才跑；确定性路径全部由 test_review_adjust.py / test_review_chain.py 覆盖。

规划那一步用会话级夹具只跑一次（1 次模型调用），产出的真实评审页被两条用例复用；
提交与定版各 1 次模型调用，且两条用例互相独立（可单独 -k 跑）。
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

import pytest

from trip_agent.requirement import RequirementState
from trip_agent.session_store import SessionStore

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(not os.environ.get("E2E_REAL"),
                       reason="需 E2E_REAL=1 才跑真模型链路（每条约 35K–45K tokens）"),
]


def _post_sse(url: str, payload: dict, timeout: int = 900) -> list[tuple[str, dict]]:
    """POST 一个 SSE 接口并收全事件（四路径里的规划流）。"""
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    events: list[tuple[str, dict]] = []
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        ev = None
        for raw in resp:
            line = raw.decode("utf-8").rstrip("\n")
            if line.startswith("event: "):
                ev = line[7:]
            elif line.startswith("data: "):
                try:
                    events.append((ev, json.loads(line[6:] or "{}")))
                except ValueError:
                    events.append((ev, {}))
    return events


def _http_status(url: str) -> int:
    try:
        with urllib.request.urlopen(url, timeout=30) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code


@pytest.fixture(scope="session")
def real_review_run(e2e_env):
    """真跑一次规划（1 次模型调用），产出真实评审页供提交/定版复用。"""
    store = SessionStore(e2e_env["db"])
    sid = store.create_session()
    store.add_message(sid, "user", "下周六从迪拜去北京玩 4 天，两个人，预算 8000")
    store.save_state(sid, RequirementState(origin="迪拜", destination="北京",
                                           start_date="2026-12-26", days=4, adults=2))

    events = _post_sse(e2e_env["base"] + "/api/plan", {"session_id": sid})
    result = next((d for e, d in events if e == "result"), None)
    assert result and result.get("review_url"), \
        "真模型规划未返回评审页；最后事件：%s" % events[-3:]

    dir_name = result["review_url"].split("/")[2]
    return {"sid": sid, "dir": dir_name, "base": e2e_env["base"],
            "review_url": e2e_env["base"] + result["review_url"]}


def test_real_submit_adjustment_bumps_review_version(page, real_review_run):
    """在真评审页上改一条贴士并「提交修订」→ 模型真改 → 版本升到 v2。"""
    page.goto(real_review_run["review_url"])
    page.wait_for_selector(".rv-edit-btn", timeout=30000)
    page.wait_for_selector('[data-rv-target="tips[0]"] .rv-edit-btn')

    page.click('[data-rv-target="tips[0]"] .rv-edit-btn')
    page.fill('.rv-box[data-for="tips[0]"] textarea', "把这条贴士精简到一句话")

    with page.expect_response(
            lambda r: r.url.endswith("/api/review/submit") and r.request.method == "POST",
            timeout=900000) as ri:
        page.click("#rvSubmitBtn")
    assert ri.value.status == 200, "提交修订未成功：HTTP %d" % ri.value.status

    # 前端据返回版本号跳到新一轮评审页
    page.wait_for_function(
        "() => { const v = document.querySelector('.rv-ver');"
        " return v && v.textContent.indexOf('v2') >= 0; }", timeout=60000)


def test_real_finalize_writes_bilingual_pages(page, real_review_run):
    """「最终定版」→ 模型真定稿 → 中英正式页都在磁盘上可取（HTTP 200）。"""
    page.goto(real_review_run["review_url"])
    page.wait_for_selector("#rvFinalBtn")

    with page.expect_response(
            lambda r: r.url.endswith("/api/review/finalize") and r.request.method == "POST",
            timeout=900000) as ri:
        page.click("#rvFinalBtn")
    assert ri.value.status == 200, "定版未成功：HTTP %d" % ri.value.status

    page.wait_for_function(
        "() => { const t = document.querySelector('#rvBusyTitle');"
        " return t && t.textContent.indexOf('已定版') >= 0; }", timeout=30000)

    base = real_review_run["base"]
    assert _http_status("%s/t/%s/plan.html" % (base, real_review_run["dir"])) == 200
    assert _http_status("%s/t/%s/plan-en.html" % (base, real_review_run["dir"])) == 200
