"""review / 调整 的前端端到端（E2E）夹具。

用户口径（2026-12-21 确认）：
- 覆盖两层：iframe 内的「调整」交互 + 对话侧评审卡片的渲染与替换；
- **全真**：不伪造模型响应（真调模型的链路见 test_review_chain_real.py，受 E2E_REAL 开关约束）；
- 按需跑：默认 `pytest` 不收集本目录，显式 `pytest -m e2e` 才跑（见 pytest.ini）。

三条设计要点：
1. **独立服务**：E2E 自己起一个 uvicorn（临时 runs / 临时 sqlite / 空闲端口），绝不碰开发中的
   8001 与 agent/runs——否则测试会把真实任务列表与产物搅乱。
2. **免费夹具优先**：评审页/正式页用**真实模板离线渲染**（渲染是纯函数，不调模型）造出来，
   UI 交互类用例全部复用这些产物，零 token。
3. **真实链路只跑一次**：真调模型的那条链路（规划 → 提交调整 → 定版）放在会话级夹具里跑一次，
   产出的真实产物再被多条用例复用——一条链路约 35K–45K tokens，逐条用例各跑一遍不可接受。
"""
from __future__ import annotations

import json
import os
import socket
import threading
import time
import urllib.request
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright
from uvicorn import Config, Server

from trip_agent.api import create_app
from trip_agent.assets import generate as gen
from trip_agent.render.markdown import render_markdown
from trip_agent.requirement import RequirementState
from trip_agent.session_store import SessionStore

_REPO_ROOT = Path(__file__).resolve().parents[3]
_FIXTURE_TRIP = _REPO_ROOT / "agent" / "tests" / "fixtures" / "beijing_trip.json"


def _free_port() -> int:
    """向系统要一个空闲端口（bind 0 后立刻释放，供 uvicorn 使用）。"""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def e2e_env(tmp_path_factory):
    """独立服务：临时 runs + 临时库 + 空闲端口；teardown 关服务。"""
    root = tmp_path_factory.mktemp("e2e")
    runs = root / "runs"
    runs.mkdir()
    # 必须显式开启 React 前端：默认返回的是旧页（迁移期开关），E2E 要测的是 React 版。
    os.environ["TRIP_AGENT_UI"] = "react"
    app = create_app(db_path=root / "s.sqlite", runs_dir=runs, kb_path=root / "kb.sqlite")
    port = _free_port()
    server = Server(Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base = "http://127.0.0.1:%d" % port
    deadline = time.time() + 30
    while time.time() < deadline:
        try:
            urllib.request.urlopen(base + "/api/sessions", timeout=1).close()
            break
        except Exception:
            time.sleep(0.2)
    else:
        raise RuntimeError("E2E 服务未就绪（30s 超时）")
    yield {"base": base, "runs": runs, "db": root / "s.sqlite", "kb": root / "kb.sqlite"}
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture(scope="session")
def browser():
    """chromium 家族浏览器实例（内核已在 ~/Library/Caches/ms-playwright，playwright 1.55）。

    - 默认无头；设 E2E_HEADED=1 时开有头窗口，便于肉眼观察执行过程。
    - 设 E2E_BROWSER_CHANNEL=chrome 时改用本机安装的 Google Chrome（多色 logo），
      否则用 Playwright 自带的 Chromium（蓝色 logo）。
    """
    headed = os.environ.get("E2E_HEADED", "").strip().lower() not in ("", "0", "false", "no")
    channel = os.environ.get("E2E_BROWSER_CHANNEL", "").strip() or None
    with sync_playwright() as p:
        b = p.chromium.launch(headless=not headed, channel=channel)
        yield b
        b.close()


@pytest.fixture
def page(browser):
    """每条用例一个全新上下文：localStorage 互不污染（草稿类断言依赖这一点）。"""
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    pg = ctx.new_page()
    yield pg
    ctx.close()


def _render_run(env, dir_name: str, *, review: bool = False, finalized: bool = False) -> dict:
    """在临时 runs 里造一单**真实**产物（模板渲染，不调模型）。

    review=True  → 写 plan-review-v1.html（含真实注入的评审层）
    finalized=True → 另写 plan.html 与 plan-en.html（定版形态）
    同时建会话并绑定 plan_dir，使 /api/sessions 能识别状态、历史重放可用。
    """
    td = json.loads(_FIXTURE_TRIP.read_text(encoding="utf-8"))
    workdir = env["runs"] / dir_name
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / "tripData.json").write_text(json.dumps(td, ensure_ascii=False), encoding="utf-8")
    page_html = gen.render(td, "zh")
    if review:
        gen.emit_review(page_html, str(workdir / "plan-review.html"), "zh",
                        td.get("budget", {}), [], False)
    if finalized:
        (workdir / "plan.html").write_text(page_html, encoding="utf-8")
        (workdir / "plan-en.html").write_text(gen.render(td, "en"), encoding="utf-8")
        # 文字版也是定版产物（/t/{dir}/plan.md 是结果卡「复制文字版」的数据源）；缺失会让
        # 前端退化成 window.prompt，故一并产出，保持与真实定版后的磁盘布局一致。
        (workdir / "plan.md").write_text(render_markdown(td, "zh"), encoding="utf-8")
        (workdir / "plan-en.md").write_text(render_markdown(td, "en"), encoding="utf-8")

    store = SessionStore(env["db"])
    sid = store.create_session()
    store.add_message(sid, "user", "下周六从迪拜去北京玩7天，两个人，预算8000")
    store.add_message(sid, "assistant", "要素齐了，我在等你确认，不会自动开始。")
    store.save_state(sid, RequirementState(origin="迪拜", destination="北京",
                                          start_date="2026-12-26", days=4, adults=2))
    store.set_plan_dir(sid, dir_name)
    return {"sid": sid, "dir": dir_name, "workdir": workdir, "base": env["base"]}


@pytest.fixture(scope="session")
def review_run(e2e_env):
    """评审中的一单（plan-review-v1.html 在盘）：iframe 内「调整」交互类用例的主夹具。"""
    return _render_run(e2e_env, "plan-e2e-review", review=True)


@pytest.fixture(scope="session")
def other_review_run(e2e_env):
    """第二单评审页：专门验「草稿按行程目录隔离」（跨单不得串台）。"""
    return _render_run(e2e_env, "plan-e2e-other", review=True)


@pytest.fixture(scope="session")
def finalized_run(e2e_env):
    """已定版的一单：验对话侧重放出的结果卡 + 预览卡（含中英入口）。"""
    return _render_run(e2e_env, "plan-e2e-final", review=True, finalized=True)


def review_url(run: dict) -> str:
    return "%s/t/%s/review" % (run["base"], run["dir"])
