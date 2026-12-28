# agent/tests/test_api.py
import json
from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient
from trip_agent.api import create_app

def _parse_sse(text):
    events = []
    for block in text.split("\n\n"):
        if not block.strip(): continue
        ev, data = None, None
        for line in block.split("\n"):
            if line.startswith("event: "): ev = line[7:]
            if line.startswith("data: "): data = line[6:]
        if ev: events.append((ev, json.loads(data) if data else None))
    return events

def test_session_id_whitelist_rejects_malicious(tmp_path):
    """审查裁决修复1：session_id 白名单 ^[a-zA-Z0-9]{1,32}$，恶意 sid → 400
    （防 workdir 路径注入：runs_dir / f"plan-{sid[:8]}" 可上跳目录）。"""
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    assert client.post("/api/chat", json={"session_id": "../..", "message": "你好"}).status_code == 400
    assert client.post("/api/plan", json={"session_id": "../.."}).status_code == 400
    assert client.post("/api/chat", json={"session_id": "a"*33, "message": "hi"}).status_code == 400
    assert client.post("/api/chat", json={"session_id": "会话/../", "message": "hi"}).status_code == 400


# ---- 口令登录防护（2026-12-25 部署上线：非 IP 白名单的"只能自己用"方案） ----

def test_auth_disabled_without_passphrase(monkeypatch, tmp_path):
    """未设 TRIP_AGENT_PASSPHRASE → 防护完全关闭，所有端点照常（本地开发零影响）。"""
    import trip_agent.api as api_mod
    monkeypatch.delenv("TRIP_AGENT_PASSPHRASE", raising=False)
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    assert client.get("/").status_code == 200          # 主页照常
    assert client.get("/api/sessions").status_code == 200
    r = client.post("/api/login", json={"passphrase": "x"})
    assert r.status_code == 400                        # 未启用时登录端点明确拒绝


def test_auth_enabled_blocks_anonymous(monkeypatch, tmp_path):
    """设口令后：未登录页面 302 /login、API 401；/login 与 /api/login 放行。"""
    monkeypatch.setenv("TRIP_AGENT_PASSPHRASE", "secret-pass-42")
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    # follow_redirects=False：只看拦截本身（302 → /login；默认会被自动跟随成 200）
    assert client.get("/", follow_redirects=False).status_code == 302
    assert client.get("/", follow_redirects=False).headers["location"] == "/login"
    assert client.get("/api/sessions").status_code == 401
    assert client.post("/api/chat", json={"message": "hi"}).status_code == 401
    assert client.get("/login").status_code == 200     # 登录页放行
    assert "行程管家" in client.get("/login").text
    r = client.get("/api/login")                       # GET 不在路由 → 405 也可（未放行拦截）
    assert r.status_code in (401, 405)


def test_auth_login_flow(monkeypatch, tmp_path):
    """正确口令 → cookie → 已登录访问一切正常；错误口令 401；坏 cookie 拒绝。"""
    monkeypatch.setenv("TRIP_AGENT_PASSPHRASE", "secret-pass-42")
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    # 错误口令
    assert client.post("/api/login", json={"passphrase": "wrong"}).status_code == 401
    # 正确口令 → set-cookie
    r = client.post("/api/login", json={"passphrase": "secret-pass-42"})
    assert r.status_code == 200
    import re as _re
    m = _re.search(r"trip_agent_auth=([^;]+)", r.headers["set-cookie"])
    assert m, "登录响应未带 trip_agent_auth cookie"
    # 手动注入 cookie jar：cookie 带 secure 标志，httpx 在 http://testserver 上
    # 不自动回传（生产走 Cloudflare HTTPS 无此问题），测试手动放置等价凭证
    client.cookies.set("trip_agent_auth", m.group(1))
    # 已登录：页面与 API 全通
    assert client.get("/").status_code == 200
    assert client.get("/api/sessions").status_code == 200
    # 伪造/篡改 cookie → 拒绝
    client.cookies.set("trip_agent_auth", "9999999999.deadbeef")
    assert client.get("/api/sessions").status_code == 401
    assert client.get("/", follow_redirects=False).status_code == 302
    # 过期 cookie → 拒绝
    import time as _t
    import trip_agent.api as api_mod
    exp = str(int(_t.time() - 10))
    client.cookies.set("trip_agent_auth", f"{exp}.{api_mod._sign(exp)}")
    assert client.get("/api/sessions").status_code == 401

def test_chat_full_flow_ready(monkeypatch, tmp_path):
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    # N1 一次提取全要素（destination 明确，不触发 N2）
    import trip_agent.chat as chat_mod, trip_agent.llm as llm_mod
    from types import SimpleNamespace
    def fake_llm_factory():
        llm = llm_mod.LLM(api_key="test")
        seq = iter(['{"reply": "齐了，开始规划？", "patch": {"origin":"成都","destination":"北京","start_date":"2026-12-26","days":2,"adults":2}, "destination_vague": false}'])
        llm._chat = lambda s,u,mt: next(seq)
        return llm
    monkeypatch.setattr(chat_mod, "_default_llm", staticmethod(fake_llm_factory))
    # 审查裁决修复2：is_ready 后自动规划走真实 run_pipeline，其 weather 工具
    # 会真实外呼 wttr.in——注入天气假件恢复测试离线纯度（flyai/search/xhs
    # 无 key/CLI 缺失本就降级不外呼）
    import trip_agent.api as api_mod
    stub_tools = SimpleNamespace(weather=SimpleNamespace(
        get_forecast=lambda city, days: [{"condition": "sunny", "high": 25, "low": 15}]))
    monkeypatch.setattr(api_mod, "_default_tools", lambda: stub_tools)
    r = client.post("/api/chat", json={"message": "12月26号从成都去北京玩两天，两个人"})
    assert r.status_code == 200 and "text/event-stream" in r.headers["content-type"]
    events = _parse_sse(r.text)
    assert any(ev == "message" for ev, _ in events)
    assert any(ev == "state" and data["requirement"]["origin"] == "成都" for ev, data in events)
    sid_events = [data for ev, data in events if ev == "state"]
    assert sid_events  # state 事件含 session 信息

def test_plan_stream_progress_and_error(monkeypatch, tmp_path):
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    sid = app.state.store.create_session()
    # 桥接层 monkeypatch：假 run_pipeline 发两个 progress 后抛异常 → Review Focus #3
    import trip_agent.pipeline as pipe_mod
    def fake_run(req, kb, tools, llm, workdir, events):
        events("n3", "开始采集"); events("n4", "boom")
        raise RuntimeError("boom")
    monkeypatch.setattr(pipe_mod, "run_pipeline", fake_run)
    r = client.post("/api/plan", json={"session_id": sid})
    events = _parse_sse(r.text)
    kinds = [ev for ev, _ in events]
    assert "progress" in kinds and "error" in kinds and "result" not in kinds
    # 失败也透出本次已烧 token 量（fake 路径无真实 usage → 全 0，键存在即可）
    err = next(data for ev, data in events if ev == "error")
    assert err["usage"] == {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

def test_plan_stream_forwards_timing_events(monkeypatch, tmp_path):
    """timing 事件桥接：worker 内 events("timing", json) → SSE `event: timing`
    （data = {"stage", "seconds"}），与 progress 同流保序；前端对未知事件天然忽略。

    会话须预置齐备（_preset_ready_session）：否则 worker 在 state.to_request()
    就抛「核心需求未齐备」，fake_run 不会执行。"""
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    sid = _preset_ready_session(app)
    import trip_agent.pipeline as pipe_mod
    def fake_run(req, kb, tools, llm, workdir, events):
        events("n3", "开始采集")
        events("timing", json.dumps({"stage": "collect", "seconds": 0.5}))
        raise RuntimeError("boom")
    monkeypatch.setattr(pipe_mod, "run_pipeline", fake_run)
    r = client.post("/api/plan", json={"session_id": sid})
    events = _parse_sse(r.text)
    assert ("timing", {"stage": "collect", "seconds": 0.5}) in events
    kinds = [ev for ev, _ in events]
    assert kinds == ["progress", "progress", "timing", "error"]   # 同流保序，timing 不落 error 分支

def test_plan_dir_traversal_blocked(tmp_path):
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    assert client.get("/t/..%2F..%2Fetc").status_code in (400, 404)

def test_index_served(tmp_path):
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    r = client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]

# ---- 以下为实施补充测试（brief 四条逐字之外，守住自动规划桥接与 N2 硬门生产路径） ----

def test_chat_auto_plan_bridges_progress_and_result(monkeypatch, tmp_path):
    """is_ready 且消息含确认词：chat 流内起规划，桥接 progress + result 并落库 plan_dir。"""
    from types import SimpleNamespace
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    import trip_agent.chat as chat_mod, trip_agent.llm as llm_mod, trip_agent.pipeline as pipe_mod
    def fake_llm_factory():
        llm = llm_mod.LLM(api_key="test")
        seq = iter(['{"reply": "齐了", "patch": {"origin":"成都","destination":"北京","start_date":"2026-12-26","days":2,"adults":2}, "destination_vague": false}'])
        llm._chat = lambda s,u,mt: next(seq)
        return llm
    monkeypatch.setattr(chat_mod, "_default_llm", staticmethod(fake_llm_factory))
    def fake_run(req, kb, tools, llm, workdir, events):
        assert req.destination == "北京" and req.origin == "成都"
        events("n3", "开始采集")
        return SimpleNamespace(trip_data={
            "title": "北京两日", "dateRange": "2026-12-26 ~ 2026-12-27",
            "days": [{"dayLabel": "D1"}, {"dayLabel": "D2"}],
            "travelers": "2 大人", "budget": {"total": 6000, "perPerson": 3000},
            "weather": {"summary": "晴 -5~3℃"},
        })
    monkeypatch.setattr(pipe_mod, "run_pipeline", fake_run)
    r = client.post("/api/chat", json={"message": "12月26号从成都去北京玩两天，两个人，开始吧"})
    events = _parse_sse(r.text)
    kinds = [ev for ev, _ in events]
    assert "message" in kinds and "progress" in kinds and "result" in kinds and "error" not in kinds
    result = next(data for ev, data in events if ev == "result")
    assert result["plan_url"].startswith("/t/plan-")
    assert "北京两日" in result["summary"] and "6000" in result["summary"]
    # result 事件协议扩展：detail 对象（UI 摘要卡数据源），summary 保留向后兼容
    detail = result["detail"]
    assert detail["title"] == "北京两日"
    assert detail["total"] == 6000
    assert detail["days"] == 2  # len(trip_data.days)
    assert detail["per_person"] == 3000
    assert detail["date_range"] == "2026-12-26 ~ 2026-12-27"
    assert detail["travelers"] == "2 大人"
    assert detail["weather_summary"] == "晴 -5~3℃"
    # usage 透出本次规划 LLM 总消耗（fake llm 不走真实 _chat 解析 → 全 0，键存在即可）
    assert detail["usage"] == {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    sid = next(data["session_id"] for ev, data in events if ev == "state")
    assert app.state.store.get_plan_dir(sid) == result["plan_url"][3:]  # result 已落库

def test_plan_result_detail_omits_missing_fields(monkeypatch, tmp_path):
    """/api/plan result：detail 对 trip_data 各键 .get 兜底——缺字段省略不炸
    （极简 fake trip_data 只有 title/budget.total）。"""
    from types import SimpleNamespace
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    sid = _preset_ready_session(app)
    import trip_agent.pipeline as pipe_mod
    def fake_run(req, kb, tools, llm, workdir, events):
        return SimpleNamespace(trip_data={"title": "北京行", "budget": {"total": 6000}})
    monkeypatch.setattr(pipe_mod, "run_pipeline", fake_run)
    client = TestClient(app)
    r = client.post("/api/plan", json={"session_id": sid})
    events = _parse_sse(r.text)
    result = next(data for ev, data in events if ev == "result")
    assert result["detail"]["title"] == "北京行"
    assert result["detail"]["total"] == 6000
    for absent in ("date_range", "days", "travelers", "per_person", "weather_summary"):
        assert absent not in result["detail"]

def test_result_detail_daily_steps_includes_activities():
    """detail.daily_steps：每天 label（缺 date 省日期段）+ 每个步骤行（时间+名称+时长，
    餐点用 meal.name）；无 theme/坏结构的天静默跳过；无 days 键整体省略
    （2026-12-25 用户要求：复制的摘要要含每天行程的每个步骤）。"""
    from trip_agent.api import _result_detail
    detail = _result_detail({"days": [
        {"date": "12/31", "theme": "抵达休整", "activities": [
            {"time": "10:30", "name": "抵达酒店", "duration": "1小时"},
            {"time": "18:00", "name": "晚餐", "meal": {"name": "京味家常菜晚餐"}},
        ]},
        {"theme": "无日期天", "activities": []},
        {"date": "01/02"},                      # 无 theme → 静默跳过
    ]})
    assert detail["days"] == 3
    assert detail["daily_steps"] == [
        {"label": "第1天 12/31：抵达休整",
         "steps": ["10:30 抵达酒店（1小时）", "18:00 京味家常菜晚餐"]},
        {"label": "第2天：无日期天", "steps": []},
    ]

    no_days = _result_detail({"title": "只有标题"})
    assert "daily_steps" not in no_days and "days" not in no_days

def test_chat_candidates_via_hard_gate(monkeypatch, tmp_path):
    """destination 缺失且 candidates_needed：服务层硬门触发 N2 → candidates 事件，不自动规划。"""
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    import trip_agent.api as api_mod
    import trip_agent.chat as chat_mod, trip_agent.llm as llm_mod
    from types import SimpleNamespace
    responses = iter([
        '{"reply": "想去暖和的地方呀", "patch": {"origin":"成都","start_date":"2026-12-26","days":4,"adults":2}, "destination_vague": true}',
        '{"candidates": [{"name": "三亚", "reason": "12月温暖"}]}',
        '{"estimates": [{"name": "三亚", "transport_est": "直飞约2.5h ≈¥900/人"}]}',
        '{"reply": "推荐三亚", "candidates": [{"name": "三亚", "fit_reason": "晴暖直飞"}]}',
    ])
    def fake_llm_factory():
        llm = llm_mod.LLM(api_key="test")
        llm._chat = lambda s,u,mt: next(responses)
        return llm
    monkeypatch.setattr(chat_mod, "_default_llm", staticmethod(fake_llm_factory))
    stub_tools = SimpleNamespace(weather=SimpleNamespace(
        get_forecast=lambda city, days: [{"condition": "sunny", "high": 25, "low": 15}]))
    monkeypatch.setattr(api_mod, "_default_tools", lambda: stub_tools)
    r = client.post("/api/chat", json={"message": "12月底从成都出发去暖和的地方玩4天，两个人"})
    events = _parse_sse(r.text)
    kinds = [ev for ev, _ in events]
    assert "candidates" in kinds and "result" not in kinds
    # Task 12 回归：candidates 分支顺序未变 —— message → state → candidates
    assert kinds[:3] == ["message", "state", "candidates"]
    cand = next(data for ev, data in events if ev == "candidates")
    assert cand["candidates"][0]["name"] == "三亚"
    assert cand["candidates"][0]["rain_days"] is not None
    assert any(ev == "state" and "destination" in data["missing"] for ev, data in events)

def test_candidates_event_carries_dropped(monkeypatch, tmp_path):
    """B5：SSE candidates 事件透出 dropped（severe 剔除候选及其理由）——
    monkeypatch recommend_destinations 返回带 dropped 的 CandidateCard，事件原样透传。"""
    from types import SimpleNamespace
    from trip_agent.recommend import CandidateCard
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    import trip_agent.api as api_mod
    import trip_agent.chat as chat_mod, trip_agent.llm as llm_mod
    responses = iter([
        '{"reply": "想去暖和的地方呀", "patch": {"origin":"成都","start_date":"2026-12-26","days":4,"adults":2}, "destination_vague": true}',
    ])
    def fake_llm_factory():
        llm = llm_mod.LLM(api_key="test")
        llm._chat = lambda s, u, mt: next(responses)
        return llm
    monkeypatch.setattr(chat_mod, "_default_llm", staticmethod(fake_llm_factory))
    monkeypatch.setattr(api_mod, "_default_tools", lambda: SimpleNamespace())
    dropped = [{"name": "x", "reason": "r"}]
    card = CandidateCard(
        candidates=[{"name": "y", "transport_est": "", "rain_days": None, "weather_note": "",
                     "fit_reason": "", "xhs_note": "", "season_note": ""}],
        reply="推荐y", dropped=dropped)
    monkeypatch.setattr(api_mod, "recommend_destinations", lambda state, llm, tools: card)
    r = client.post("/api/chat", json={"message": "12月底从成都出发去暖和的地方玩4天，两个人"})
    events = _parse_sse(r.text)
    cand = next(data for ev, data in events if ev == "candidates")
    assert cand["dropped"] == dropped  # dropped 键随 candidates 事件透出

# ---- 方案 A（用户验收反馈）：要素齐后须显式确认才起规划，防"追问与自动开工矛盾" ----

def test_chat_ready_with_confirm_word_starts_plan(monkeypatch, tmp_path):
    """is_ready + 确认词（"开始吧"）→ chat 流起规划：SSE 含 progress（READY_MESSAGE 保留）。"""
    from types import SimpleNamespace
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    import trip_agent.chat as chat_mod, trip_agent.llm as llm_mod, trip_agent.pipeline as pipe_mod
    def fake_llm_factory():
        llm = llm_mod.LLM(api_key="test")
        seq = iter(['{"reply": "好的", "patch": {"origin":"成都","destination":"北京","start_date":"2026-12-26","days":2,"adults":2}, "destination_vague": false}'])
        llm._chat = lambda s,u,mt: next(seq)
        return llm
    monkeypatch.setattr(chat_mod, "_default_llm", staticmethod(fake_llm_factory))
    def fake_run(req, kb, tools, llm, workdir, events):
        events("n3", "开始采集")
        return SimpleNamespace(trip_data={"title": "北京两日", "budget": {"total": 6000}})
    monkeypatch.setattr(pipe_mod, "run_pipeline", fake_run)
    r = client.post("/api/chat", json={"message": "12月26号从成都去北京玩两天，两个人，开始吧"})
    events = _parse_sse(r.text)
    kinds = [ev for ev, _ in events]
    assert "progress" in kinds and "result" in kinds
    # Task 12 回归：确认开工分支顺序未变 —— message(回复) → state → message(READY) → progress…
    assert kinds[:3] == ["message", "state", "message"]
    assert any(ev == "message" and "要素齐了" in data["text"] for ev, data in events)

def test_chat_ready_without_confirm_waits(monkeypatch, tmp_path):
    """is_ready + 非确认词 → 不起规划：无 progress，发确认等待文案 + state missing=[]。"""
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    from trip_agent.requirement import RequirementState
    sid = app.state.store.create_session()
    app.state.store.save_state(sid, RequirementState(
        origin="成都", destination="北京", start_date="2026-12-26", days=2, adults=2))
    import trip_agent.chat as chat_mod, trip_agent.llm as llm_mod, trip_agent.pipeline as pipe_mod
    def fake_llm_factory():
        llm = llm_mod.LLM(api_key="test")
        seq = iter(['{"reply": "好的，天数改为 5 天", "patch": {"days": 5}, "destination_vague": false}'])
        llm._chat = lambda s,u,mt: next(seq)
        return llm
    monkeypatch.setattr(chat_mod, "_default_llm", staticmethod(fake_llm_factory))
    def fake_run(req, kb, tools, llm, workdir, events):
        raise AssertionError("非确认词不应起规划")
    monkeypatch.setattr(pipe_mod, "run_pipeline", fake_run)
    r = client.post("/api/chat", json={"session_id": sid, "message": "等等，改成5天"})
    events = _parse_sse(r.text)
    kinds = [ev for ev, _ in events]
    assert "progress" not in kinds and "candidates" not in kinds
    state_data = next(data for ev, data in events if ev == "state")
    assert state_data["missing"] == []
    assert any(ev == "message" and ("舒适档" in data["text"] or "开始" in data["text"])
               for ev, data in events)

def test_chat_confirm_wait_event_order(monkeypatch, tmp_path):
    """Task 12：等待确认分支事件顺序为 message(LLM 回复) → message(CONFIRM_WAIT_MESSAGE)
    → state——确认文案先于 state 发出，前端据 state missing=[] 追加的 CTA 便落在确认
    文案**下方**（文案写「点击下方按钮」，按钮就必须在其下方）。"""
    from trip_agent import api as api_mod
    from trip_agent.requirement import RequirementState
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    sid = app.state.store.create_session()
    app.state.store.save_state(sid, RequirementState(
        origin="成都", destination="北京", start_date="2026-12-26", days=2, adults=2))
    import trip_agent.chat as chat_mod, trip_agent.llm as llm_mod, trip_agent.pipeline as pipe_mod
    def fake_llm_factory():
        llm = llm_mod.LLM(api_key="test")
        seq = iter(['{"reply": "好的，天数改为 5 天", "patch": {"days": 5}, "destination_vague": false}'])
        llm._chat = lambda s,u,mt: next(seq)
        return llm
    monkeypatch.setattr(chat_mod, "_default_llm", staticmethod(fake_llm_factory))
    def fake_run(req, kb, tools, llm, workdir, events):
        raise AssertionError("非确认词不应起规划")
    monkeypatch.setattr(pipe_mod, "run_pipeline", fake_run)
    events = _parse_sse(client.post("/api/chat", json={
        "session_id": sid, "message": "等等，改成5天"}).text)
    kinds = [ev for ev, _ in events]
    # 顺序锁定：LLM 回复 → 确认等待文案 → state（CTA 据 state 追加，落在文案下方）
    assert kinds[:3] == ["message", "message", "state"]
    assert events[1][1]["text"] == api_mod.CONFIRM_WAIT_MESSAGE
    assert events[2][1]["missing"] == []
    assert "progress" not in kinds and "candidates" not in kinds

def test_confirm_wait_message_states_no_auto_start():
    """Task 10：CONFIRM_WAIT_MESSAGE 显式写明暂停语义「不会自动开始」，
    并保留「预算未填按舒适档」说明（两条信息口径一致，不再自相矛盾）。"""
    from trip_agent import api as api_mod
    assert "不会自动开始" in api_mod.CONFIRM_WAIT_MESSAGE
    assert "舒适档" in api_mod.CONFIRM_WAIT_MESSAGE
    assert "开始" in api_mod.CONFIRM_WAIT_MESSAGE

def test_index_has_plan_confirm_button():
    """前端：state 事件 missing=[] 显示「🚀 开始规划」按钮，点击 POST /api/plan；
    UI 升级后新增：步骤时间线「执行进度」标题 + 结果摘要卡「打开完整行程页」CTA；
    结果摘要卡后内嵌「行程预览」iframe 卡（对话流内直接看行程页，loading 占位）。"""
    html = (Path(__file__).resolve().parent.parent / "api" / "static"
            / "index.html").read_text(encoding="utf-8")
    assert "🚀 开始规划" in html
    assert "missing.length === 0" in html
    assert "/api/plan" in html
    assert "执行进度" in html
    assert "打开完整行程页" in html
    assert "选它，开始规划" in html
    assert "出了点问题" in html
    # 内嵌行程预览 iframe：DOM 方式创建 iframe + 预览卡标题文案 + loading 占位
    assert 'createElement("iframe")' in html
    assert "行程预览" in html
    assert "预览加载中" in html

# ---- 确认词收紧（修复"行"/"ok"/"go" 子串误命中："行程改成5天"含"行"被误判确认） ----

def _preset_ready_session(app):
    """预置 is_ready 会话（五要素齐），返回 sid。"""
    from trip_agent.requirement import RequirementState
    sid = app.state.store.create_session()
    app.state.store.save_state(sid, RequirementState(
        origin="成都", destination="北京", start_date="2026-12-26", days=2, adults=2))
    return sid

def _confirm_tighten_env(monkeypatch):
    """统一假件：LLM 固定响应；run_pipeline 假件记录调用次数供断言。"""
    import trip_agent.chat as chat_mod, trip_agent.llm as llm_mod, trip_agent.pipeline as pipe_mod
    from types import SimpleNamespace
    def fake_llm_factory():
        llm = llm_mod.LLM(api_key="test")
        llm._chat = lambda s, u, mt: ('{"reply": "好的，已更新", "patch": {"days": 4}, '
                                      '"destination_vague": false}')
        return llm
    monkeypatch.setattr(chat_mod, "_default_llm", staticmethod(fake_llm_factory))
    calls = []
    def fake_run(req, kb, tools, llm, workdir, events):
        calls.append(req)
        events("n3", "开始采集")
        return SimpleNamespace(trip_data={"title": "北京行", "budget": {"total": 6000}})
    monkeypatch.setattr(pipe_mod, "run_pipeline", fake_run)
    return calls

def test_confirm_tighten_explicit_start_still_triggers(monkeypatch, tmp_path):
    """"行程改成5天再开始"含高置信组合词"再开始"→ 确认触发规划（合理确认不误伤）。"""
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    sid = _preset_ready_session(app)
    calls = _confirm_tighten_env(monkeypatch)
    client = TestClient(app)
    r = client.post("/api/chat", json={"session_id": sid, "message": "行程改成5天再开始"})
    kinds = [ev for ev, _ in _parse_sse(r.text)]
    assert "progress" in kinds and "result" in kinds and len(calls) == 1

def test_confirm_date_phrase_start_not_confirmed(monkeypatch, tmp_path):
    """2026-12-25 实测回归："元旦开始"是回答日期的口语（含裸"开始"），
    词表收紧后不再误判确认 → 不直通开工，走确认等待分支（摘要按钮路径保留）。"""
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    sid = _preset_ready_session(app)
    calls = _confirm_tighten_env(monkeypatch)
    client = TestClient(app)
    r = client.post("/api/chat", json={"session_id": sid, "message": "元旦开始"})
    events = _parse_sse(r.text)
    kinds = [ev for ev, _ in events]
    assert "progress" not in kinds and "result" not in kinds and calls == []
    assert any(ev == "message" and "不会自动开始" in d["text"] for ev, d in events)

def test_confirm_tighten_itinerary_change_not_confirmed(monkeypatch, tmp_path):
    """"行程改成5天"不含任何确认词（旧版误命中"行"）→ 不起规划，走确认等待文案。"""
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    sid = _preset_ready_session(app)
    calls = _confirm_tighten_env(monkeypatch)
    client = TestClient(app)
    r = client.post("/api/chat", json={"session_id": sid, "message": "行程改成5天"})
    events = _parse_sse(r.text)
    kinds = [ev for ev, _ in events]
    assert "progress" not in kinds and "result" not in kinds and calls == []
    assert any(ev == "message" and ("舒适档" in d["text"] or "开始" in d["text"])
               for ev, d in events)

def test_confirm_tighten_reject_word_not_confirmed(monkeypatch, tmp_path):
    """"不行，换个地方"（旧版误命中"行"）→ 否定语义不起规划。"""
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    sid = _preset_ready_session(app)
    calls = _confirm_tighten_env(monkeypatch)
    client = TestClient(app)
    r = client.post("/api/chat", json={"session_id": sid, "message": "不行，换个地方"})
    kinds = [ev for ev, _ in _parse_sse(r.text)]
    assert "progress" not in kinds and "result" not in kinds and calls == []

# ---- 用户实测反馈修复三连（CTA 缓存错位 / /t 链接 cwd 断裂 / 复制文字版内容） ----

def test_plan_md_route_serves_markdown(tmp_path):
    """GET /t/{dir}/plan.md → 200 + text/markdown + 全文内容；原 /t/{dir} 仍出 plan.html。"""
    runs = tmp_path/"runs"/"plan-abc123"
    runs.mkdir(parents=True)
    (runs/"plan.md").write_text("# 北京三日游\n\nDay1 故宫。", encoding="utf-8")
    (runs/"plan.html").write_text("<html>plan</html>", encoding="utf-8")
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    r = client.get("/t/plan-abc123/plan.md")
    assert r.status_code == 200
    assert "text/markdown" in r.headers["content-type"]
    assert r.headers["content-type"].endswith("charset=utf-8")
    assert r.text.startswith("# 北京三日游")
    html = client.get("/t/plan-abc123")
    assert html.status_code == 200 and "text/html" in html.headers["content-type"]

def test_plan_md_route_404_and_400(tmp_path):
    """plan.md 路由 404：目录不存在 / 目录存在但无 plan.md；400：非法目录名。"""
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    (tmp_path/"runs"/"plan-empty999").mkdir(parents=True)
    client = TestClient(app)
    assert client.get("/t/plan-nonexistent/plan.md").status_code == 404
    assert client.get("/t/plan-empty999/plan.md").status_code == 404
    assert client.get("/t/..%2F..%2Fetc/plan.md").status_code in (400, 404)

def test_index_no_cache_header(tmp_path):
    """用户反馈1修复：GET / 带 Cache-Control: no-cache——防浏览器启发式缓存
    旧版前端（无 showPlanCta）与服务端确认文案错位致"没看见开始按钮"。"""
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    r = client.get("/")
    assert r.status_code == 200
    assert r.headers.get("cache-control") == "no-cache"

# ---- M2b Task 8：React 前端挂载 + 回退（零破坏可回退） ----

def test_index_falls_back_to_legacy_when_dist_absent(monkeypatch, tmp_path):
    """dist 不存在 → / 回退旧测试页（agent/api/static/index.html），200 且为旧页标记。"""
    import trip_agent.api as api_mod
    monkeypatch.delenv("TRIP_AGENT_UI", raising=False)  # dist 不存在 → 无论如何回退旧页
    monkeypatch.setattr(api_mod, "WEB_DIST_DIR", tmp_path / "no-such-dist")
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    r = client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert 'id="shell"' in r.text  # 旧页锚点（React 新页用 id="root"）

def test_index_serves_react_dist_when_present(monkeypatch, tmp_path):
    """构造临时 dist（含 index.html）→ / 返回新页，200 且为新页标记。"""
    import trip_agent.api as api_mod
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text(
        '<!DOCTYPE html><html><body><div id="root"></div></body></html>',
        encoding="utf-8")
    monkeypatch.setenv("TRIP_AGENT_UI", "react")  # 显式 react → 新页（未设置时默认也是新页）
    monkeypatch.setattr(api_mod, "WEB_DIST_DIR", dist)
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    r = client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert 'id="root"' in r.text


def test_index_defaults_to_react_when_dist_present(monkeypatch, tmp_path):
    """2026-12-24 默认值翻转：dist 已构建且未设 TRIP_AGENT_UI → 直接返回新页。
    （旧"默认旧页"曾致重启服务漏带开关而整页回退旧壳，用户裁决翻转。）"""
    import trip_agent.api as api_mod
    monkeypatch.delenv("TRIP_AGENT_UI", raising=False)
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text(
        '<!DOCTYPE html><html><body><div id="root"></div></body></html>',
        encoding="utf-8")
    monkeypatch.setattr(api_mod, "WEB_DIST_DIR", dist)
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    r = client.get("/")
    assert r.status_code == 200
    assert 'id="root"' in r.text and 'id="shell"' not in r.text

def test_index_serves_legacy_with_explicit_flag(monkeypatch, tmp_path):
    """可回退开关保留：显式 TRIP_AGENT_UI=legacy → 即便 dist 存在也返回旧测试页。"""
    import trip_agent.api as api_mod
    monkeypatch.setenv("TRIP_AGENT_UI", "legacy")
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text(
        '<!DOCTYPE html><html><body><div id="root"></div></body></html>',
        encoding="utf-8")
    monkeypatch.setattr(api_mod, "WEB_DIST_DIR", dist)
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    r = client.get("/")
    assert r.status_code == 200
    assert 'id="shell"' in r.text and 'id="root"' not in r.text

def test_assets_mounted_when_dist_present(monkeypatch, tmp_path):
    """dist/assets 存在 → 挂载 /assets；不存在 → 不挂载也不抛异常（404）。"""
    import trip_agent.api as api_mod
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "assets" / "app.js").write_text("console.log(1);", encoding="utf-8")
    monkeypatch.setattr(api_mod, "WEB_DIST_DIR", dist)
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    assert client.get("/assets/app.js").status_code == 200

    # 不存在 dist/assets → create_app 不得抛异常，/assets 未挂载（404）
    import trip_agent.api as api_mod2
    monkeypatch.setattr(api_mod2, "WEB_DIST_DIR", tmp_path / "empty-dist")
    app2 = create_app(db_path=tmp_path/"s2.sqlite", runs_dir=tmp_path/"runs2", kb_path=tmp_path/"kb2.sqlite")
    client2 = TestClient(app2)
    assert client2.get("/assets/app.js").status_code == 404

def test_module_app_paths_absolute():
    """用户反馈2修复：模块级 app 的 runs/db/kb 路径基于 __file__ 绝对化，
    任意 cwd（含 README 的 cd agent && uvicorn）启动 /t/* 均可达。"""
    import trip_agent.api as api_mod
    assert api_mod.app.state.runs_dir.is_absolute()
    assert api_mod.app.state.db_path.is_absolute()
    assert api_mod.app.state.kb_path.is_absolute()

def test_index_copy_md_content_button():
    """用户反馈3修复：前端按钮改「复制文字版」（copyMdContent fetch 全文进剪贴板），
    旧「复制文字版链接」（仅复制 URL）逻辑移除。"""
    html = (Path(__file__).resolve().parent.parent / "api" / "static"
            / "index.html").read_text(encoding="utf-8")
    assert "复制文字版" in html
    assert "copyMdContent" in html
    assert "clipboard.writeText(md)" in html
    assert "复制文字版链接" not in html
    assert "copyMdLink" not in html

# ---- 英文版共生成（M2a）：result detail en_plan_url + /t/{dir}/{filename} 路由 ----

def test_result_detail_contains_en_plan_url(monkeypatch, tmp_path):
    """fake_run 返回 en_html_path 非 None → result.detail 含 en_plan_url（/t/<dir>/plan-en.html）。"""
    from types import SimpleNamespace
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    sid = _preset_ready_session(app)
    import trip_agent.pipeline as pipe_mod
    def fake_run(req, kb, tools, llm, workdir, events):
        return SimpleNamespace(trip_data={"title": "北京行", "budget": {"total": 6000}},
                               en_html_path=workdir / "plan-en.html",
                               en_md_path=workdir / "plan-en.md")
    monkeypatch.setattr(pipe_mod, "run_pipeline", fake_run)
    client = TestClient(app)
    r = client.post("/api/plan", json={"session_id": sid})
    result = next(data for ev, data in _parse_sse(r.text) if ev == "result")
    assert result["detail"]["en_plan_url"] == f"{result['plan_url']}/plan-en.html"
    assert result["detail"]["en_plan_url"].endswith("/plan-en.html")

def test_result_detail_omits_en_plan_url_when_none(monkeypatch, tmp_path):
    """en_html_path 为 None（英文版失败降级）→ result.detail 不含 en_plan_url 字段；
    fake 无 en_html_path 属性（旧版 SimpleNamespace）同样省略不炸。"""
    from types import SimpleNamespace
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    sid = _preset_ready_session(app)
    import trip_agent.pipeline as pipe_mod
    def fake_run(req, kb, tools, llm, workdir, events):
        return SimpleNamespace(trip_data={"title": "北京行", "budget": {"total": 6000}},
                               en_html_path=None, en_md_path=None)
    monkeypatch.setattr(pipe_mod, "run_pipeline", fake_run)
    client = TestClient(app)
    r = client.post("/api/plan", json={"session_id": sid})
    result = next(data for ev, data in _parse_sse(r.text) if ev == "result")
    assert "en_plan_url" not in result["detail"]

def test_plan_file_route_serves_en_html_and_en_md(tmp_path):
    """GET /t/{dir}/plan-en.html → 200 text/html；GET /t/{dir}/plan-en.md → 200 text/markdown；
    旧 /t/{dir}（默认 plan.html）与 /t/{dir}/plan.md 兼容不变。"""
    runs = tmp_path/"runs"/"plan-abc123"
    runs.mkdir(parents=True)
    (runs/"plan.html").write_text("<html>plan</html>", encoding="utf-8")
    (runs/"plan.md").write_text("# 北京三日游", encoding="utf-8")
    (runs/"plan-en.html").write_text('<html lang="en">plan en</html>', encoding="utf-8")
    (runs/"plan-en.md").write_text("# Beijing in 3 days", encoding="utf-8")
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    en_html = client.get("/t/plan-abc123/plan-en.html")
    assert en_html.status_code == 200 and "text/html" in en_html.headers["content-type"]
    assert 'lang="en"' in en_html.text
    en_md = client.get("/t/plan-abc123/plan-en.md")
    assert en_md.status_code == 200
    assert "text/markdown" in en_md.headers["content-type"]
    assert en_md.headers["content-type"].endswith("charset=utf-8")
    assert en_md.text.startswith("# Beijing in 3 days")
    # 旧路由兼容：/t/{dir} 默认 plan.html；/t/{dir}/plan.md 原样
    assert client.get("/t/plan-abc123").status_code == 200
    assert client.get("/t/plan-abc123/plan.md").status_code == 200

def test_plan_file_route_404_400(tmp_path):
    """/t/{dir}/{filename}：文件缺失/目录缺失 → 404；非法目录名或非法文件名 → 400/404。"""
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    (tmp_path/"runs"/"plan-empty999").mkdir(parents=True)
    (tmp_path/"runs"/"plan-empty999"/"plan.html").write_text("<html></html>", encoding="utf-8")
    client = TestClient(app)
    assert client.get("/t/plan-nonexistent/plan-en.html").status_code == 404
    assert client.get("/t/plan-nonexistent/plan-en.md").status_code == 404
    assert client.get("/t/plan-empty999/plan-en.html").status_code == 404   # 目录有但文件无
    assert client.get("/t/..%2F..%2Fetc/plan-en.html").status_code in (400, 404)
    assert client.get("/t/plan-empty999/secret.html").status_code in (400, 404)   # 白名单外文件名
    assert client.get("/t/plan-empty999/..%2F..%2Fsecret.md").status_code in (400, 404)

def test_index_has_english_version_button():
    """前端：result.detail.en_plan_url 存在时摘要卡按钮区渲染「English Version」第三按钮
    （btn-secondary 新窗口打开英文页）。"""
    html = (Path(__file__).resolve().parent.parent / "api" / "static"
            / "index.html").read_text(encoding="utf-8")
    assert "English Version" in html
    assert "en_plan_url" in html

# ---- /api/kb 路由组（知识库设置面板）：overview / facts / insights / import ----

def _preset_kb(tmp_path):
    """预置 tmp kb：curated×1 + fact×2（北京/poi、北京/parking、上海/poi）+ insight×1。"""
    from trip_agent.kb import KB
    kb = KB(tmp_path / "kb.sqlite")
    kb.put_fact("北京", "poi", "palace", {"ticket": 60}, layer="curated",
                verified_at="2026-01-01", ttl_days=None)
    kb.put_fact("北京", "parking", "lot-a", {"fee": 10}, layer="fact",
                verified_at="2026-02-01", ttl_days=30)
    kb.put_fact("上海", "poi", "bund", {"free": True}, layer="fact",
                verified_at="2026-03-01", ttl_days=30)
    kb.put_insight("全局", "全家不吃辣", source="manual", tags=["diet"])
    return kb

def test_kb_overview_counts(tmp_path):
    """overview：counts 四层 SQL COUNT 精确；sample_dests 取 facts DISTINCT dest。"""
    _preset_kb(tmp_path)
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    data = TestClient(app).get("/api/kb/overview").json()
    assert data["counts"] == {"curated": 1, "fact": 2, "insight": 1, "pricing": 0}
    assert set(data["sample_dests"]) == {"北京", "上海"}

def test_kb_facts_list_filter(tmp_path):
    """GET /api/kb/facts：无参数全量；dest/category/layer 筛选组合生效。"""
    _preset_kb(tmp_path)
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    assert len(client.get("/api/kb/facts").json()) == 3
    rows = client.get("/api/kb/facts", params={"dest": "北京", "category": "poi"}).json()
    assert [r["key"] for r in rows] == ["palace"]
    assert rows[0]["payload"] == {"ticket": 60}  # payload 已解析
    assert rows[0]["layer"] == "curated"
    assert {r["key"] for r in client.get("/api/kb/facts", params={"layer": "fact"}).json()} == {"lot-a", "bund"}

def test_kb_fact_put_update_roundtrip_and_curated_403(tmp_path):
    """PUT fact 层：UPSERT 后 get_facts 回读 payload/ttl 一致；curated 层 403 拒绝。"""
    from datetime import date
    kb = _preset_kb(tmp_path)
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    today = date.today().isoformat()
    r = client.put("/api/kb/facts", json={
        "dest": "北京", "category": "parking", "key": "lot-a",
        "payload": {"fee": 15, "hours": "07:00-22:00"}, "ttl_days": 7,
        "verified_at": today})
    assert r.status_code == 200 and r.json() == {"ok": True, "layer": "fact"}
    got = kb.get_facts("北京", "parking", ["lot-a"])["lot-a"]
    assert got.payload == {"fee": 15, "hours": "07:00-22:00"}
    assert got.ttl_days == 7 and got.verified_at == today
    r403 = client.put("/api/kb/facts", json={
        "dest": "北京", "category": "poi", "key": "palace", "payload": {"ticket": 1}})
    assert r403.status_code == 403
    assert "tour-operator" in r403.json()["detail"]
    assert kb.get_facts("北京", "poi", ["palace"])["palace"].payload == {"ticket": 60}  # 未被改

def test_kb_fact_delete_and_curated_403(tmp_path):
    """DELETE：fact 层真删（再查 404/不存在）；curated 层 403；不存在 404。"""
    kb = _preset_kb(tmp_path)
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    assert client.delete("/api/kb/facts/北京/parking/lot-a").json() == {"ok": True}
    assert kb.get_facts("北京", "parking", ["lot-a"]) == {}
    assert client.delete("/api/kb/facts/北京/parking/lot-a").status_code == 404
    r403 = client.delete("/api/kb/facts/北京/poi/palace")
    assert r403.status_code == 403 and "重新导入" in r403.json()["detail"]
    assert kb.get_facts("北京", "poi", ["palace"])  # curated 仍在

def test_kb_insights_add_list_delete(tmp_path):
    """POST insights（dest 缺省落「全局」）→ GET 列表含 → DELETE → 列表空；删不存在 404。"""
    _preset_kb(tmp_path)
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    assert client.post("/api/kb/insights", json={
        "text": "偏好历史古迹与烤鸭", "tags": ["preference"]}).json() == {"ok": True}
    rows = client.get("/api/kb/insights").json()
    assert len(rows) == 2
    newest = rows[0]  # id DESC 最新在前
    assert newest["dest"] == "全局" and newest["source"] == "manual"
    assert newest["text"] == "偏好历史古迹与烤鸭" and newest["tags"] == ["preference"]
    assert client.delete(f"/api/kb/insights/{newest['id']}").json() == {"ok": True}
    assert len(client.get("/api/kb/insights").json()) == 1
    assert client.delete("/api/kb/insights/99999").status_code == 404

def test_kb_insight_text_validation(tmp_path):
    """POST insights：text 非空校验（空串/纯空白 → 400）。"""
    _preset_kb(tmp_path)
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    assert client.post("/api/kb/insights", json={"text": ""}).status_code == 400
    assert client.post("/api/kb/insights", json={"text": "   "}).status_code == 400

def test_kb_fact_put_payload_validation(tmp_path):
    """PUT facts：payload 非 dict → 422（pydantic 类型校验），非法 JSON 值 → 400。"""
    _preset_kb(tmp_path)
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    assert client.put("/api/kb/facts", json={
        "dest": "北京", "category": "poi", "key": "x", "payload": "不是dict"}).status_code == 422

def test_kb_import_param_validation(tmp_path):
    """POST /api/kb/import：空路径/不存在路径 → 400 参数校验拒绝。"""
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    assert client.post("/api/kb/import", json={"source_path": "  "}).status_code == 400
    r = client.post("/api/kb/import", json={"source_path": "/tmp/不存在目录xyz"})
    assert r.status_code == 400 and "不存在" in r.json()["detail"]

def test_kb_import_real_tour_operator(tmp_path):
    """POST /api/kb/import 真实导入（本机 tour-operator 路径存在）：subprocess 跑通，
    返回 imported=27，数据真落 tmp kb（curated 层可查）。"""
    src = Path("/Users/mac/.agents/skills/tour-operator/knowledge")
    if not src.is_dir():
        return  # 机器无 tour-operator 资产时跳过断言
    from trip_agent.kb import KB
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    r = client.post("/api/kb/import", json={"source_path": str(src)})
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True and data["imported"] == 27
    assert "imported 27 records" in data["output"]
    kb = KB(tmp_path / "kb.sqlite")
    got = kb.get_facts("北京", "poi", ["forbidden-city"])
    assert got["forbidden-city"].layer == "curated"

def test_index_has_kb_settings_panel():
    """前端：顶栏 ⚙️ 按钮 + 右侧抽屉（事实/偏好规则/概览三 tab）+ 遮罩 + 编辑弹层；
    既有「行程预览」等特征不回归。"""
    html = (Path(__file__).resolve().parent.parent / "api" / "static"
            / "index.html").read_text(encoding="utf-8")
    assert "⚙️" in html
    assert "偏好规则" in html
    assert "行程预览" in html          # 既有特征
    assert "kb-drawer" in html         # 抽屉容器
    assert "kb-mask" in html           # 遮罩点击关闭
    assert "/api/kb/overview" in html
    assert "/api/kb/facts" in html
    assert "/api/kb/insights" in html
    assert "/api/kb/import" in html
    assert "从 tour-operator 导入精选层" in html
    assert "源自 tour-operator 档案" in html  # curated 行禁用提示

# ---- M2b-1：对话中的偏好规则沉淀（POST /api/chat → KB source="dialog"）+ 前端目的地输入 ----

def test_api_persists_insight_patch(monkeypatch, tmp_path):
    """走 /api/chat 后：用户话语含否定偏好 → KB 新增 source="dialog" 规则，
    dest 取 state.destination（本条 patch 已填北京）。"""
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    import trip_agent.chat as chat_mod, trip_agent.llm as llm_mod
    def fake_llm_factory():
        llm = llm_mod.LLM(api_key="test")
        seq = iter(['{"reply": "好的，记下了", "patch": {"destination": "北京"}, '
                    '"destination_vague": false}'])
        llm._chat = lambda s, u, mt: next(seq)
        return llm
    monkeypatch.setattr(chat_mod, "_default_llm", staticmethod(fake_llm_factory))
    r = client.post("/api/chat", json={"message": "我不吃辣，别推荐川菜"})
    assert r.status_code == 200
    from trip_agent.kb import KB
    kb = KB(tmp_path / "kb.sqlite")
    rows = kb.list_insights(dest="北京")
    assert rows and rows[0]["source"] == "dialog"
    assert any("辣" in row["text"] for row in rows)


def test_chat_insight_dedup_across_turns(monkeypatch, tmp_path):
    """Task 9 端到端：连续两轮对话产生同一条偏好 → KB 中只有 1 条（写入去重）。
    dest 缺省（state.destination 为空）落「全局」。"""
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    import trip_agent.chat as chat_mod, trip_agent.llm as llm_mod
    def fake_llm_factory():
        llm = llm_mod.LLM(api_key="test")
        llm._chat = lambda s, u, mt: '{"reply": "记下了", "patch": {}, "destination_vague": false}'
        return llm
    monkeypatch.setattr(chat_mod, "_default_llm", staticmethod(fake_llm_factory))
    for _ in range(2):
        assert client.post("/api/chat", json={"message": "全家不吃辣"}).status_code == 200
    rows = client.get("/api/kb/insights", params={"dest": "全局"}).json()
    assert [r["text"] for r in rows] == ["全家不吃辣"]


def test_chat_insight_dest_is_stripped(monkeypatch, tmp_path):
    """Task 9 审查补漏：对话通道写入的 dest 必须 strip。

    LLM 抽取的目的地可能带前后空白（如 " 北京 "）；面板通道（api_kb_post_insight）
    会 strip，若对话通道不 strip，同一规则经两通道写入时 dest 不等 → 去重失效。
    """
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    import trip_agent.chat as chat_mod, trip_agent.llm as llm_mod

    def fake_llm_factory():
        llm = llm_mod.LLM(api_key="test")
        llm._chat = lambda s, u, mt: ('{"reply": "记下了", '
                                      '"patch": {"destination": " 北京 "}, '
                                      '"destination_vague": false}')
        return llm

    monkeypatch.setattr(chat_mod, "_default_llm", staticmethod(fake_llm_factory))
    assert client.post("/api/chat", json={"message": "不吃辣"}).status_code == 200
    rows = client.get("/api/kb/insights", params={"dest": "北京"}).json()
    assert [r["text"] for r in rows] == ["不吃辣"]  # dest 已归一（非 " 北京 "）

    # 面板通道写入同一规则（dest 已 strip）→ 不产生重复行
    assert client.post("/api/kb/insights",
                       json={"dest": "北京", "text": "不吃辣"}).status_code == 200
    rows2 = client.get("/api/kb/insights", params={"dest": "北京"}).json()
    assert [r["text"] for r in rows2] == ["不吃辣"]


def test_index_insight_panel_has_dest_input():
    """偏好规则面板新增「目的地」输入（留空 = 全局）；addInsight 读取该输入，
    不再硬编码 dest:"全局"（POST /api/kb/insights 契约不变）。"""
    html = (Path(__file__).resolve().parent.parent / "api" / "static"
            / "index.html").read_text(encoding="utf-8")
    assert 'id="kb-insight-dest"' in html
    assert "kb-insight-dest" in html          # addInsight 读取该输入
    assert 'dest: "全局"' not in html          # 硬编码已移除（留空由后端兜底为全局）
    assert "/api/kb/insights" in html          # 契约端点不变


# ---- M2b Task 2 → 深度模式 Task 9 改写：SSE 断开保活（R1，2026-12-25 用户裁决） ----

def test_api_disconnect_keeps_worker_running(monkeypatch, tmp_path):
    """httpx 直连真 uvicorn 消费 /api/plan SSE：读到首帧「开始规划」且 worker 已进入
    首个 LLM 调用后主动断开 → uvicorn 上报 http.disconnect → starlette 收尾流任务 →
    生成器 finally **不再**取消：token.cancelled 保持 False；放行栅栏后 worker 把
    真实管线跑完（评审模式 = 1 次 N4 编排 LLM 调用 + 评审页落盘，无英文翻译）并落库
    plan_dir——用户刷新/重进会话经 /api/sessions/{sid} 的 review_url 恢复。
    观测手段：token 暴露于 app.state.active_tokens[sid]。

    改写自 test_api_disconnect_cancels_worker（原断言「断开即取消」与 2026-12-25
    「断开不再取消」裁决相反；深度请求走同一路径天然继承——2026-12-27 对账）。

    为何不用 TestClient：starlette 0.52 的 TestClient 传输层等 ASGI 应用整个跑完才
    返回响应（无真流式），「流中途断开」根本无法表达。"""
    import socket, threading, time
    import httpx, uvicorn
    from types import SimpleNamespace
    import trip_agent.chat as chat_mod, trip_agent.llm as llm_mod
    from trip_agent.session_store import SessionStore

    fixture = Path(__file__).resolve().parent / "fixtures" / "beijing_trip.json"
    calls = {"n": 0}
    entered = threading.Event()   # worker 已进入首个 N4 LLM 调用
    gate = threading.Event()      # 阻塞首个 LLM 调用，制造"断开发生在规划中途"

    def fake_llm_factory():
        llm = llm_mod.LLM(api_key="test")

        def _chat(s, u, m):
            calls["n"] += 1
            entered.set()
            gate.wait(timeout=25)         # 停在首个（N4）LLM 调用内，直到测试放行
            return fixture.read_text(encoding="utf-8")

        llm._chat = _chat
        return llm

    monkeypatch.setattr(chat_mod, "_default_llm", staticmethod(fake_llm_factory))
    import trip_agent.api as api_mod
    stub_tools = SimpleNamespace(weather=SimpleNamespace(
        get_forecast=lambda city, days: [{"condition": "sunny", "high": 25, "low": 15}]))
    monkeypatch.setattr(api_mod, "_default_tools", lambda: stub_tools)

    db_path = tmp_path / "s.sqlite"
    app = create_app(db_path=db_path, runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    sid = _preset_ready_session(app)

    # 随机空闲端口起真 uvicorn（线程内运行；非主线程自动跳过信号 handler 安装）
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_config=None, access_log=False))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 5
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn 5 秒内未启动"

    try:
        with httpx.Client(timeout=httpx.Timeout(10.0)) as client:
            with client.stream("POST", f"http://127.0.0.1:{port}/api/plan",
                               json={"session_id": sid}) as resp:
                line_iter = resp.iter_lines()
                for line in line_iter:
                    if "开始规划" in line:
                        break              # 立即关流 = 真断开
                # 真流式下连接仍活跃，token 观测点必在（伪流式时此处必 KeyError）
                token = app.state.active_tokens[sid]
                if not entered.wait(timeout=20):  # worker 确已进入首个 LLM 调用（负载高时冷启动可超10s）
                    import sys, traceback
                    print("\n######## WORKER STUCK DUMP ########", flush=True)
                    for tid, fr in sys._current_frames().items():
                        name = next((th.name for th in threading.enumerate()
                                     if th.ident == tid), str(tid))
                        print(f"=== STACK {name} ===", flush=True)
                        traceback.print_stack(fr)
                    print("######## END DUMP ########", flush=True)
                    for line in line_iter:  # 续读剩余帧：worker 若崩了会在此透出 error
                        if line:
                            print(f"[dbg-line] {line[:300]}", flush=True)
                    assert False, "worker 未进入首个 LLM 调用"
        # 连接已断 → http.disconnect → 流任务收尾（生成器被遗弃在 q.get，待 worker
        # 推进一格后由 starlette 关闭）；保活口径下这条收尾路径**不得**触碰取消
        # 令牌。等 2s 覆盖流收尾窗口后仍为 False，即证「断开不取消」。
        time.sleep(2.0)
        assert token.cancelled is False
        gate.set()                             # 放行首个 LLM 调用：worker 继续跑完真实管线
        deadline = time.time() + 25
        while SessionStore(db_path).get_plan_dir(sid) is None and time.time() < deadline:
            time.sleep(0.2)
        # 断开 + result 从未消费，worker 仍跑完并落库 plan_dir → 刷新可恢复评审卡
        assert SessionStore(db_path).get_plan_dir(sid) == f"plan-{sid[:8]}"
        assert token.cancelled is False        # 全程未取消
        assert calls["n"] >= 1                 # 首个 N4 调用已发生（评审模式本就只 1 次，不卡上限）
    finally:
        gate.set()                             # 无论如何放行，避免 worker 线程悬挂
        server.should_exit = True
        thread.join(timeout=10)


def test_plan_registers_plan_dir_even_when_stream_abandoned(monkeypatch, tmp_path):
    """孤儿评审页修复（2026-12-25）：客户端在规划中途断开、result 事件从未被消费时，
    worker 完成后仍须落库 plan_dir——磁盘上已生成的评审页不再"孤儿化"，刷新后可恢复。

    生产事故还原：第一次规划已落盘评审页（worker 跑完），但页面刷新掐断 SSE，
    result 永不送达 → plan_dir 永不落库 → 刷新后看不到评审卡 → 反复点击撞互斥锁。

    手段：复用断连用例的真 uvicorn + httpx 真流式脚手架。fake 管线不接 cancel
    参数（模拟"断开时管线已越过最后一个取消检查点、仍正常跑完"，与生产时序一致），
    并用 Event 栅栏保证 result 消费前连接必已断开。"""
    import socket, threading, time
    import httpx, uvicorn
    from types import SimpleNamespace
    import trip_agent.chat as chat_mod, trip_agent.llm as llm_mod
    import trip_agent.pipeline as pipe_mod
    import trip_agent.api as api_mod

    release = threading.Event()   # 放行 worker 收尾（此时连接必已断开）

    def fake_run(req, kb, tools, llm, workdir, events):
        events("n3", "开始采集")
        assert release.wait(timeout=20)
        return SimpleNamespace(trip_data={"title": "北京行", "budget": {"total": 6000}})

    monkeypatch.setattr(pipe_mod, "run_pipeline", fake_run)

    def fake_llm_factory():
        llm = llm_mod.LLM(api_key="test")
        llm._chat = lambda s, u, mt: "{}"
        return llm

    monkeypatch.setattr(chat_mod, "_default_llm", staticmethod(fake_llm_factory))
    stub_tools = SimpleNamespace(weather=SimpleNamespace(
        get_forecast=lambda city, days: [{"condition": "sunny", "high": 25, "low": 15}]))
    monkeypatch.setattr(api_mod, "_default_tools", lambda: stub_tools)

    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    sid = _preset_ready_session(app)

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_config=None, access_log=False))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 5
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn 5 秒内未启动"

    try:
        with httpx.Client(timeout=httpx.Timeout(10.0)) as client:
            with client.stream("POST", f"http://127.0.0.1:{port}/api/plan",
                               json={"session_id": sid}) as resp:
                for line in resp.iter_lines():
                    if "开始规划" in line:
                        break              # 读到首帧立即关流 = 真断开（result 必未消费）
        # worker 被 release 栅栏卡住尚未完成 → 必未落库
        assert app.state.store.get_plan_dir(sid) is None
        release.set()                          # 放行：run_pipeline 正常返回（无视断开）
        deadline = time.time() + 10
        while app.state.store.get_plan_dir(sid) is None and time.time() < deadline:
            time.sleep(0.1)
        # 断开 + result 未消费，plan_dir 仍已登记 → 刷新可恢复评审卡
        assert app.state.store.get_plan_dir(sid) == f"plan-{sid[:8]}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


# ---- 深度模式 Task 9：POST /api/plan depth 接口 + R1 保活对账 ----

def test_plan_depth_deep_passes_enhancements(monkeypatch, tmp_path):
    """POST /api/plan {"depth": "deep"} → worker 以 enhancements=deep_preset() 调
    run_pipeline（真实签名含该关键字，经 _accepts_param 探测后传入）；tripData 带
    generationMode="deep"（E7 declare_mode 写入）时 result.detail 透出 generation_mode，
    前端 ResultCard/ReviewCard 据此挂「深度思考」徽章。"""
    from types import SimpleNamespace
    import trip_agent.pipeline as pipe_mod
    from trip_agent.enhancements import Enhancements, deep_preset
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    sid = _preset_ready_session(app)
    seen = {}
    def fake_run(req, kb, tools, llm, workdir, events, enhancements=None):
        seen["e"] = enhancements; events("n3", "开始采集")
        return SimpleNamespace(trip_data={"title": "北京行", "budget": {"total": 6000},
                                          "generationMode": "deep"})
    monkeypatch.setattr(pipe_mod, "run_pipeline", fake_run)
    r = client.post("/api/plan", json={"session_id": sid, "depth": "deep"})
    events = _parse_sse(r.text)
    kinds = [ev for ev, _ in events]
    assert kinds == ["progress", "progress", "result"]       # 深度路径不落 error
    assert isinstance(seen["e"], Enhancements) and seen["e"] == deep_preset()
    result = next(data for ev, data in events if ev == "result")
    assert result["detail"]["generation_mode"] == "deep"

def test_plan_theme_selection_flows(monkeypatch, tmp_path):
    """2026-12-28 模板可选：深度请求 theme="seaside" → worker 收到 req.theme="seaside"；
    深度无 theme → req.theme 为 None（跟随智能推荐/目的地兜底）；普通请求带 theme 也
    锁 "classic" 原版；theme 非枚举 → 422 且 worker 不启动。每例独立会话（规划锁互斥）。"""
    from types import SimpleNamespace
    import trip_agent.pipeline as pipe_mod
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    seen = []
    def fake_run(req, kb, tools, llm, workdir, events, enhancements=None):
        seen.append((req.theme, enhancements is not None)); events("n3", "开始采集")
        return SimpleNamespace(trip_data={"title": "北京行", "budget": {"total": 6000}})
    monkeypatch.setattr(pipe_mod, "run_pipeline", fake_run)
    sids = [_preset_ready_session(app) for _ in range(4)]
    r1 = client.post("/api/plan", json={"session_id": sids[0], "depth": "deep", "theme": "seaside"})
    r2 = client.post("/api/plan", json={"session_id": sids[1], "depth": "deep"})
    r3 = client.post("/api/plan", json={"session_id": sids[2], "theme": "imperial"})
    assert seen[0] == ("seaside", True)                       # 深度 + 色卡选择
    assert seen[1] == (None, True)                            # 深度 + 未选 → 跟随智能
    assert seen[2] == ("classic", False)                      # 普通恒锁 classic
    r4 = client.post("/api/plan", json={"session_id": sids[3], "depth": "deep", "theme": "neon"})
    assert r4.status_code == 422 and len(seen) == 3           # 非枚举拒收、worker 不启动

def test_plan_depth_invalid_falls_back_to_normal(monkeypatch, tmp_path):
    """depth 非 "deep" 的任何值一律回退普通模式、正常出稿（不得 500）："DEEP"/""/
    null 原样进路由但 worker 收不到 enhancements（None）；123 被 pydantic 拒收 →
    422（worker 不启动）；缺省同普通。每例独立会话，避免同 sid 规划锁相互干扰。"""
    from types import SimpleNamespace
    import trip_agent.pipeline as pipe_mod
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    seen = []
    def fake_run(req, kb, tools, llm, workdir, events, enhancements=None):
        seen.append(enhancements); events("n3", "开始采集")
        return SimpleNamespace(trip_data={"title": "北京行", "budget": {"total": 6000}})
    monkeypatch.setattr(pipe_mod, "run_pipeline", fake_run)

    def post(body):
        sid = _preset_ready_session(app)
        return client.post("/api/plan", json={"session_id": sid, **body})

    for depth in ("DEEP", "", None):
        r = post({"depth": depth})
        assert r.status_code == 200
        kinds = [ev for ev, _ in _parse_sse(r.text)]
        assert "result" in kinds and "error" not in kinds     # 回退后照常出稿
    assert seen == [None, None, None]                          # worker 收不到 enhancements

    n_before = len(seen)
    r = post({"depth": 123})
    assert r.status_code in (200, 422)                         # pydantic 2.x int→str 不宽松转换 → 422
    assert seen[n_before:] == ([None] if r.status_code == 200 else [])   # 422 时 worker 不启动

    r = post({})                                               # 缺省：普通模式
    assert r.status_code == 200 and "result" in [ev for ev, _ in _parse_sse(r.text)]
    assert seen[-1] is None

def test_plan_depth_deep_tolerates_stub_without_enhancements(monkeypatch, tmp_path):
    """_accepts_param 守卫：深度请求遇到不含 enhancements 关键字的 run_pipeline 替身
    （既有 6 参签名）时跳过传参——不得 TypeError 打成 error 事件（与 _accepts_cancel/
    review/history 同款兼容）。"""
    from types import SimpleNamespace
    import trip_agent.api as api_mod
    import trip_agent.pipeline as pipe_mod
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    sid = _preset_ready_session(app)
    def legacy_run(req, kb, tools, llm, workdir, events):
        events("n3", "开始采集")
        return SimpleNamespace(trip_data={"title": "北京行"})
    monkeypatch.setattr(pipe_mod, "run_pipeline", legacy_run)
    assert api_mod._accepts_param(legacy_run, "enhancements") is False
    assert api_mod._accepts_param(lambda *, enhancements=None: None, "enhancements") is True
    r = client.post("/api/plan", json={"session_id": sid, "depth": "deep"})
    kinds = [ev for ev, _ in _parse_sse(r.text)]
    assert "result" in kinds and "error" not in kinds

def test_plan_depth_cleared_when_construction_fails(monkeypatch, tmp_path):
    """抢锁成功但装配失败（_default_llm 构造即抛）的深度请求：深度标志须随锁一并回滚，
    否则 GET /api/sessions/{sid} 在没有任何规划在跑时仍透出 planning_depth="deep"。
    复用 test_plan_lock_released_when_construction_fails 手法。"""
    from types import SimpleNamespace
    import trip_agent.chat as chat_mod
    import trip_agent.pipeline as pipe_mod

    monkeypatch.setattr(pipe_mod, "run_pipeline",
                        lambda req, kb, tools, llm, workdir, events:
                        SimpleNamespace(trip_data={"title": "北京行"}))
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    sid = _preset_ready_session(app)
    client = TestClient(app)
    calls = {"n": 0}

    def flaky_llm():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("llm 构造失败")   # 抢锁成功后、产出生成器前炸
        return SimpleNamespace(total_usage={})

    monkeypatch.setattr(chat_mod, "_default_llm", staticmethod(flaky_llm))

    try:
        client.post("/api/plan", json={"session_id": sid, "depth": "deep"})
    except RuntimeError:
        pass
    assert sid not in app.state.plan_depth                       # 标志已回滚
    detail = client.get(f"/api/sessions/{sid}").json()
    assert detail["planning"] is False and detail["planning_depth"] is None

    r2 = client.post("/api/plan", json={"session_id": sid, "depth": "deep"})   # 锁已释放 → 再进管线
    kinds = [ev for ev, _ in _parse_sse(r2.text)]
    assert "progress" in kinds and "result" in kinds and "error" not in kinds
    assert calls["n"] == 2

def test_plan_normal_mode_omits_enhancements_kwarg(monkeypatch, tmp_path):
    """普通模式零行为变化：depth 缺省时 worker 构造的 kwargs 不含 enhancements
    （与引入前逐字一致）——用 **extra 替身捕获所有可选关键字。"""
    from types import SimpleNamespace
    import trip_agent.pipeline as pipe_mod
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    sid = _preset_ready_session(app)
    extras = []
    def spy_run(req, kb, tools, llm, workdir, events, **extra):
        extras.append(extra); events("n3", "开始采集")
        return SimpleNamespace(trip_data={"title": "北京行"})
    monkeypatch.setattr(pipe_mod, "run_pipeline", spy_run)
    r = client.post("/api/plan", json={"session_id": sid})
    assert "result" in [ev for ev, _ in _parse_sse(r.text)]
    assert len(extras) == 1 and "enhancements" not in extras[0]

def test_result_detail_generation_mode():
    """result.detail.generation_mode：tripData.generationMode=="deep"（E7 declare_mode
    写入）→ 透出 "deep"；普通模式不写该键。/api/sessions/{id} 历史重建的 detail 与
    定版响应同源复用 _result_detail，故历史重放的结果卡同样带徽章。"""
    from trip_agent.api import _result_detail
    assert _result_detail({"generationMode": "deep"}).get("generation_mode") == "deep"
    assert "generation_mode" not in _result_detail({"title": "x"})
    assert "generation_mode" not in _result_detail({"generationMode": "normal"})

def test_deep_plan_survives_stream_abandon(monkeypatch, tmp_path):
    """深度请求的断连保活（R1 对账，2026-12-27）：深度请求与普通请求走同一条
    _plan_events 路径——断开后 worker 同样跑完落库，且 enhancements 确已到达管线
    （深度不只是文案切换）。复用 test_plan_registers_plan_dir_even_when_stream_abandoned
    的真 uvicorn + httpx 脚手架：读首帧即断开，Event 栅栏保证断开发生在规划中途。
    断开期间 GET /api/sessions/{sid}（模拟刷新）应见 planning=true 且
    planning_depth="deep"——前端据此还原「深度思考中」占位。"""
    import socket, threading, time
    import httpx, uvicorn
    from types import SimpleNamespace
    import trip_agent.chat as chat_mod, trip_agent.llm as llm_mod
    import trip_agent.pipeline as pipe_mod
    import trip_agent.api as api_mod
    from trip_agent.enhancements import deep_preset

    seen = {}
    entered = threading.Event()   # worker 已进 fake_run（enhancements 已到手）
    release = threading.Event()   # 放行 worker 收尾（此时连接必已断开）

    def fake_run(req, kb, tools, llm, workdir, events, enhancements=None):
        seen["e"] = enhancements
        events("n3", "开始采集")
        entered.set()
        assert release.wait(timeout=20)
        return SimpleNamespace(trip_data={"title": "北京行", "budget": {"total": 6000},
                                          "generationMode": "deep"})

    monkeypatch.setattr(pipe_mod, "run_pipeline", fake_run)

    def fake_llm_factory():
        llm = llm_mod.LLM(api_key="test")
        llm._chat = lambda s, u, mt: "{}"
        return llm

    monkeypatch.setattr(chat_mod, "_default_llm", staticmethod(fake_llm_factory))
    stub_tools = SimpleNamespace(weather=SimpleNamespace(
        get_forecast=lambda city, days: [{"condition": "sunny", "high": 25, "low": 15}]))
    monkeypatch.setattr(api_mod, "_default_tools", lambda: stub_tools)

    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    sid = _preset_ready_session(app)

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_config=None, access_log=False))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 5
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn 5 秒内未启动"

    try:
        with httpx.Client(timeout=httpx.Timeout(10.0)) as client:
            with client.stream("POST", f"http://127.0.0.1:{port}/api/plan",
                               json={"session_id": sid, "depth": "deep"}) as resp:
                for line in resp.iter_lines():
                    if "开始规划" in line:
                        break              # 读到首帧立即关流 = 真断开（result 必未消费）
            assert entered.wait(timeout=10)   # 深度增强已到达管线（worker 已进 fake_run）
            assert seen["e"] == deep_preset()
            # 断开后刷新会话：worker 仍被 release 卡住 → planning=true 且深度口径
            view = client.get(f"http://127.0.0.1:{port}/api/sessions/{sid}").json()
            assert view["planning"] is True and view["planning_depth"] == "deep"
        # worker 被 release 栅栏卡住尚未完成 → 必未落库
        assert app.state.store.get_plan_dir(sid) is None
        release.set()                          # 放行：run_pipeline 正常返回（无视断开）
        deadline = time.time() + 25
        while app.state.store.get_plan_dir(sid) is None and time.time() < deadline:
            time.sleep(0.1)
        # 断开 + result 未消费，plan_dir 仍已登记 → 刷新可恢复评审卡
        assert app.state.store.get_plan_dir(sid) == f"plan-{sid[:8]}"
    finally:
        release.set()                          # 无论如何放行，避免 worker 线程悬挂
        server.should_exit = True
        thread.join(timeout=10)


# ---- M2b Task 3：同会话规划互斥（真并发 → 仅一个进管线，其余立即被拒） ----

def test_plan_concurrent_same_session_rejected(monkeypatch, tmp_path):
    """同一 sid 并发的两个 /api/plan：用阻塞栅栏（worker 进入管线后停在 Event）
    确保两请求真的重叠——恰好一个进管线（progress/result），另一个只收一条 error
    （message 含"已有规划"），且被拒请求 HTTP 仍 200 + SSE（不破坏前端流解析）。

    "真并发"手段：TestClient 不在 `with` 上下文时每次请求各自起一个 blocking
    portal / 事件循环（starlette/testclient.py:486-491），故在两个线程里各发一次
    请求即为真并发；再用 threading.Event 卡住先到的 worker，制造稳定的重叠窗口。
    """
    import threading
    from types import SimpleNamespace
    import trip_agent.pipeline as pipe_mod

    entered = threading.Event()   # 请求 A 的 worker 已进管线（此时 A 已持锁）
    release = threading.Event()   # 放行 A 的 worker 收尾

    def fake_run(req, kb, tools, llm, workdir, events):
        events("n3", "开始采集")
        entered.set()
        assert release.wait(timeout=5)   # 停住，打开请求重叠窗口
        return SimpleNamespace(trip_data={"title": "北京行", "budget": {"total": 6000}})

    monkeypatch.setattr(pipe_mod, "run_pipeline", fake_run)

    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    sid = _preset_ready_session(app)
    client = TestClient(app)   # 不用 with：每次请求独立 portal → 跨线程真并发

    first = {}

    def run_first():
        first["resp"] = client.post("/api/plan", json={"session_id": sid})

    t = threading.Thread(target=run_first)
    t.start()
    try:
        assert entered.wait(timeout=5)          # A 进管线并持锁：重叠窗口已打开
        second = client.post("/api/plan", json={"session_id": sid})   # 主线程发 B
        # B 立即被拒：HTTP 200 + 单条 error，无 progress/result（不启动 worker）
        assert second.status_code == 200
        ev_b = _parse_sse(second.text)
        assert [ev for ev, _ in ev_b] == ["error"]
        assert "已有规划" in ev_b[0][1]["message"]
    finally:
        release.set()                            # 无论如何放行 A，避免线程悬挂
    t.join(timeout=5)
    assert not t.is_alive()
    # A 侧正常进管线并收尾：progress + result，无 error
    ev_a = _parse_sse(first["resp"].text)
    kinds_a = [ev for ev, _ in ev_a]
    assert "progress" in kinds_a and "result" in kinds_a and "error" not in kinds_a


def test_plan_lock_released_after_finish(monkeypatch, tmp_path):
    """第一次规划跑完后锁被释放：同 sid 再次 /api/plan 能正常进管线（progress+result）；
    且流结束后 active_tokens 中该 sid 已回收（Task 2 审查 P3-2）。"""
    from types import SimpleNamespace
    import trip_agent.pipeline as pipe_mod

    calls = {"n": 0}

    def fake_run(req, kb, tools, llm, workdir, events):
        calls["n"] += 1
        events("n3", "开始采集")
        return SimpleNamespace(trip_data={"title": "北京行", "budget": {"total": 6000}})

    monkeypatch.setattr(pipe_mod, "run_pipeline", fake_run)
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    sid = _preset_ready_session(app)
    client = TestClient(app)

    r1 = client.post("/api/plan", json={"session_id": sid})
    k1 = [ev for ev, _ in _parse_sse(r1.text)]
    assert "progress" in k1 and "result" in k1
    assert sid not in app.state.active_tokens          # token 已回收（P3-2 修复）

    r2 = client.post("/api/plan", json={"session_id": sid})
    k2 = [ev for ev, _ in _parse_sse(r2.text)]
    assert "progress" in k2 and "result" in k2         # 锁已释放 → 再次进管线
    assert calls["n"] == 2


def test_session_detail_planning_flag(monkeypatch, tmp_path):
    """刷新恢复的 planning 标志（2026-12-25 修"刷新后误显示开始规划按钮"）：

    worker 在跑（栅栏卡住）→ GET /api/sessions/{id} planning=true；worker 收尾
    （finally 放锁）→ planning=false。前端据此显示「规划进行中」占位并轮询，
    而不是还原出点击必然撞 BUSY 锁的开工按钮。沿用真并发手法（TestClient 非
    with 上下文 + 阻塞栅栏）。"""
    import threading
    from types import SimpleNamespace
    import trip_agent.pipeline as pipe_mod

    entered = threading.Event()   # worker 已进管线（锁已持有）
    release = threading.Event()   # 放行 worker 收尾

    def fake_run(req, kb, tools, llm, workdir, events):
        events("n3", "开始采集")
        entered.set()
        assert release.wait(timeout=5)
        return SimpleNamespace(trip_data={"title": "北京行", "budget": {"total": 6000}})

    monkeypatch.setattr(pipe_mod, "run_pipeline", fake_run)
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    sid = _preset_ready_session(app)
    client = TestClient(app)   # 非 with：跨线程真并发

    first = {}

    def run_first():
        first["resp"] = client.post("/api/plan", json={"session_id": sid})

    t = threading.Thread(target=run_first)
    t.start()
    try:
        assert entered.wait(timeout=5)          # worker 在跑：锁被持有
        detail = client.get(f"/api/sessions/{sid}").json()
        assert detail["planning"] is True       # 前端应显示「规划进行中」占位
    finally:
        release.set()
    t.join(timeout=5)
    assert not t.is_alive()
    detail = client.get(f"/api/sessions/{sid}").json()
    assert detail["planning"] is False          # worker 收尾放锁 → 轮询可停
    assert detail["plan_dir"] == f"plan-{sid[:8]}"   # 产物已登记，重放能拿到


def test_session_detail_planning_depth(monkeypatch, tmp_path):
    """深度规划的刷新恢复（深度模式 Task 9）：planning_depth 随锁走——worker 在跑期间
    GET /api/sessions/{id} 透出 "deep"（前端据此还原「深度思考中」文案而非普通占位）；
    普通请求进行中为 None；worker 收尾（放锁同处 pop）后回到 None、不残留。
    复用 test_session_detail_planning_flag 脚手架（TestClient 非 with + 阻塞栅栏）。"""
    import threading, time
    from types import SimpleNamespace
    import trip_agent.pipeline as pipe_mod
    from trip_agent.enhancements import deep_preset

    entered = threading.Event()   # worker 已进管线（锁已持有）
    release = threading.Event()   # 放行 worker 收尾
    seen = {}

    def fake_run(req, kb, tools, llm, workdir, events, enhancements=None):
        seen["e"] = enhancements
        events("n3", "开始采集")
        entered.set()
        assert release.wait(timeout=5)
        return SimpleNamespace(trip_data={"title": "北京行", "budget": {"total": 6000}})

    monkeypatch.setattr(pipe_mod, "run_pipeline", fake_run)
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    sid = _preset_ready_session(app)
    client = TestClient(app)   # 非 with：跨线程真并发

    def wait_idle():
        """等 worker finally 放锁（planning=false）——下一轮才拿得到同一会话的锁。"""
        deadline = time.time() + 5
        while client.get(f"/api/sessions/{sid}").json()["planning"] and time.time() < deadline:
            time.sleep(0.05)
        assert client.get(f"/api/sessions/{sid}").json()["planning"] is False

    def run_round(body):
        """起一轮规划：worker 被栅栏卡住时取会话视图，放行并等流结束。"""
        entered.clear(); release.clear()
        t = threading.Thread(target=lambda: client.post("/api/plan", json=body))
        t.start()
        try:
            assert entered.wait(timeout=5)
            view = client.get(f"/api/sessions/{sid}").json()
        finally:
            release.set()
        t.join(timeout=5)
        assert not t.is_alive()
        return view

    deep_view = run_round({"session_id": sid, "depth": "deep"})
    assert deep_view["planning"] is True and deep_view["planning_depth"] == "deep"
    assert seen["e"] == deep_preset()
    wait_idle()
    assert client.get(f"/api/sessions/{sid}").json()["planning_depth"] is None   # 收尾 pop，不残留

    normal_view = run_round({"session_id": sid})           # 同会话再来一轮普通规划
    assert normal_view["planning"] is True and normal_view["planning_depth"] is None
    assert seen["e"] is None
    wait_idle()


def test_plan_stream_heartbeat_frames(monkeypatch, tmp_path):
    """SSE 心跳帧（2026-12-25 修"断开不释放锁"）：

    worker 沉默期间（栅栏卡住）流必须持续出帧——": ping" 注释帧（无 "event: " 行，
    前端 handleBlock 对其返回 null 天然丢弃，不影响事件序列）。断开的感知从此
    不再依赖 worker 事件：下次心跳 send 即暴露死连接。HEARTBEAT_INTERVAL patch
    到 0.2s 让断言秒级完成。"""
    import threading
    import time
    from types import SimpleNamespace
    import trip_agent.pipeline as pipe_mod
    import trip_agent.api as api_mod

    entered = threading.Event()
    release = threading.Event()

    def fake_run(req, kb, tools, llm, workdir, events):
        events("n3", "开始采集")
        entered.set()
        assert release.wait(timeout=5)          # 沉默 1s：覆盖多个心跳间隔
        return SimpleNamespace(trip_data={"title": "北京行", "budget": {"total": 6000}})

    monkeypatch.setattr(pipe_mod, "run_pipeline", fake_run)
    monkeypatch.setattr(api_mod, "HEARTBEAT_INTERVAL", 0.2)

    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    sid = _preset_ready_session(app)
    client = TestClient(app)

    first = {}

    def run_first():
        first["lines"] = client.post(
            "/api/plan", json={"session_id": sid}).text.splitlines()

    t = threading.Thread(target=run_first)
    t.start()
    try:
        assert entered.wait(timeout=5)
        time.sleep(0.7)                          # 沉默 >3 个心跳间隔（0.2s）→ 必出 ping
        release.set()                            # 放行 worker 收尾 → result
    finally:
        release.set()
    t.join(timeout=5)
    assert not t.is_alive()
    pings = [ln for ln in first["lines"] if ln.strip() == ": ping"]
    assert pings, "流中未出现任何 ': ping' 心跳注释帧"
    # 心跳不破坏事件序列：解析后仍是 progress.../result，无幽灵事件
    kinds = [ev for ev, _ in _parse_sse("\n".join(first["lines"]))]
    assert "progress" in kinds and "result" in kinds and "error" not in kinds


# ---- 修复轮：锁粒度对齐共享资源 + 抢锁后构造异常兜底释放 ----

def test_plan_lock_keyed_by_workdir_prefix(monkeypatch, tmp_path):
    """修复轮 P3-1：锁键须与实际共享资源 workdir = plan-{sid[:8]} 同粒度。

    两个**不同但前 8 位相同**的 sid 并发触发 /api/plan → 恰好一个进管线
    （progress+result），另一个收到含"已有规划"的 error。若锁仍按完整 sid 建键，
    二者各持各的锁、同时进管线并发写同一 plan-{sid[:8]} 目录 → 竞态未消除。
    沿用既有真并发手法：TestClient 非 with 上下文 + 阻塞栅栏。
    """
    import threading
    from types import SimpleNamespace
    import trip_agent.pipeline as pipe_mod
    from trip_agent.requirement import RequirementState

    entered = threading.Event()   # sid_a 的 worker 已进管线（此时锁已被持有）
    release = threading.Event()   # 放行 sid_a 的 worker 收尾

    def fake_run(req, kb, tools, llm, workdir, events):
        events("n3", "开始采集")
        entered.set()
        assert release.wait(timeout=5)   # 停住，打开请求重叠窗口
        return SimpleNamespace(trip_data={"title": "北京行", "budget": {"total": 6000}})

    monkeypatch.setattr(pipe_mod, "run_pipeline", fake_run)

    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    sid_a, sid_b = "abcdefghAAAA", "abcdefghBBBB"   # 不同 sid，前 8 位相同
    ready = dict(origin="成都", destination="北京",
                 start_date="2026-12-26", days=2, adults=2)
    app.state.store.save_state(sid_a, RequirementState(**ready))
    app.state.store.save_state(sid_b, RequirementState(**ready))

    client = TestClient(app)   # 不用 with：每次请求独立 portal → 跨线程真并发

    first = {}

    def run_first():
        first["resp"] = client.post("/api/plan", json={"session_id": sid_a})

    t = threading.Thread(target=run_first)
    t.start()
    try:
        assert entered.wait(timeout=5)   # A 已进管线并持锁：重叠窗口已打开
        second = client.post("/api/plan", json={"session_id": sid_b})   # 主线程发 B
        assert second.status_code == 200
        ev_b = _parse_sse(second.text)
        assert [ev for ev, _ in ev_b] == ["error"]   # B 被拒，未启动 worker
        assert "已有规划" in ev_b[0][1]["message"]
    finally:
        release.set()   # 无论如何放行 A，避免线程悬挂
    t.join(timeout=5)
    assert not t.is_alive()
    ev_a = _parse_sse(first["resp"].text)
    kinds_a = [ev for ev, _ in ev_a]
    assert "progress" in kinds_a and "result" in kinds_a and "error" not in kinds_a


def test_plan_lock_released_when_construction_fails(monkeypatch, tmp_path):
    """修复轮 P3-2：抢锁成功后、返回生成器前的构造阶段抛异常须释放锁。

    令 _default_llm 首次构造即抛异常 → 该请求失败；若锁未被释放，下一次同 sid
    请求会被误拒（只收 error）；修复后应能正常进管线（progress+result）。"""
    from types import SimpleNamespace
    import trip_agent.chat as chat_mod
    import trip_agent.pipeline as pipe_mod

    monkeypatch.setattr(pipe_mod, "run_pipeline",
                        lambda req, kb, tools, llm, workdir, events:
                        SimpleNamespace(trip_data={"title": "北京行"}))

    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    sid = _preset_ready_session(app)
    client = TestClient(app)

    calls = {"n": 0}

    def flaky_llm():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("llm 构造失败")   # 抢锁成功后、产出生成器前炸
        return SimpleNamespace(total_usage={})

    monkeypatch.setattr(chat_mod, "_default_llm", staticmethod(flaky_llm))

    try:
        client.post("/api/plan", json={"session_id": sid})   # 构造阶段抛异常
    except RuntimeError:
        pass

    r2 = client.post("/api/plan", json={"session_id": sid})
    kinds = [ev for ev, _ in _parse_sse(r2.text)]
    assert "progress" in kinds and "result" in kinds and "error" not in kinds
    assert calls["n"] == 2   # 第二次确实重新执行了构造（锁已释放 → 重新进管线）


def test_review_submit_rejects_infeasible_ticket_removal(monkeypatch, tmp_path):
    """评审提交入口的指令可行性预检（P0，2026-12-19 线上复现的失败单同款反馈）。

    五类预算全填「去掉这段」（含门票）且没给任何景点调整 → 门票预算与景点硬绑定，
    指令自相矛盾：直接 422 + 人话提示，且**不调用模型**（省一次 ~16K token 的注定
    无解调用）。前端评审页既有 toast 会把 detail 展示成「提交失败：<提示>」。
    """
    runs = tmp_path / "runs"
    workdir = runs / "plan-x"
    workdir.mkdir(parents=True)
    fixture = json.loads((Path(__file__).parent / "fixtures" /
                          "beijing_trip.json").read_text(encoding="utf-8"))
    (workdir / "tripData.json").write_text(
        json.dumps(fixture, ensure_ascii=False), encoding="utf-8")
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=runs, kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)

    import trip_agent.chat as chat_mod

    def boom():
        raise AssertionError("预检就该拦下，不应调用模型")

    monkeypatch.setattr(chat_mod, "_default_llm", staticmethod(boom))

    body = {"dir": "plan-x", "version": 1, "overall": "",
            "edits": [{"target": "budget.%s" % c, "instruction": "去掉这段"}
                      for c in ("transport", "accommodation", "food", "tickets", "other")]}
    r = client.post("/api/review/submit", json=body)
    assert r.status_code == 422
    assert "硬绑定" in r.json()["detail"]
    # 未改写产物：tripData.json 原样（预检发生在写文件之前）
    assert json.loads((workdir / "tripData.json").read_text(encoding="utf-8")) == fixture


def test_review_submit_precheck_skips_when_tickets_untouched(monkeypatch, tmp_path):
    """预检只针对"删门票"：其它分类的删除指令放行（交给模型正常改）。"""
    runs = tmp_path / "runs"
    workdir = runs / "plan-x"
    workdir.mkdir(parents=True)
    fixture = json.loads((Path(__file__).parent / "fixtures" /
                          "beijing_trip.json").read_text(encoding="utf-8"))
    (workdir / "tripData.json").write_text(
        json.dumps(fixture, ensure_ascii=False), encoding="utf-8")
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=runs, kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)

    import trip_agent.chat as chat_mod

    called = {"n": 0}

    def spy_llm():
        called["n"] += 1
        raise AssertionError("到了模型这一步即说明预检已放行（用异常标记，避免真实外呼）")

    monkeypatch.setattr(chat_mod, "_default_llm", staticmethod(spy_llm))

    body = {"dir": "plan-x", "version": 1, "overall": "",
            "edits": [{"target": "budget.food", "instruction": "去掉这段"}]}
    try:
        client.post("/api/review/submit", json=body)
    except AssertionError:
        pass
    assert called["n"] == 1  # 预检没拦，确实走到了构造模型


def test_review_submit_deep_uses_enrichment(monkeypatch, tmp_path):
    """深度初稿（generationMode=="deep"）评审提交走 apply_feedback_deep，enrich 接 collect_entities。

    dest 由任务列表里 plan_dir == body.dir 的行取 destination；工具集经 api._default_tools
    惰性构造。普通初稿（无 generationMode）→ apply_feedback_deep 不被调用，原路径照旧。
    """
    runs = tmp_path / "runs"
    workdir = runs / "plan-x"
    workdir.mkdir(parents=True)
    fixture = json.loads((Path(__file__).parent / "fixtures" /
                          "beijing_trip.json").read_text(encoding="utf-8"))
    deep = json.loads(json.dumps(fixture))
    deep["generationMode"] = "deep"
    (workdir / "tripData.json").write_text(
        json.dumps(deep, ensure_ascii=False), encoding="utf-8")
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=runs, kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    # 预置会话：目的地北京、计划目录 plan-x → 深度分支据此取 dest
    from trip_agent.requirement import RequirementState
    sid = app.state.store.create_session()
    app.state.store.save_state(sid, RequirementState(destination="北京"))
    app.state.store.set_plan_dir(sid, "plan-x")

    import trip_agent.api as api_mod
    import trip_agent.chat as chat_mod
    import trip_agent.collect as collect_mod
    import trip_agent.review as review_mod

    sentinel_tools = object()
    monkeypatch.setattr(api_mod, "_default_tools", lambda: sentinel_tools)
    llm_stub = object()
    monkeypatch.setattr(chat_mod, "_default_llm", staticmethod(lambda: llm_stub))
    collected = {}

    def fake_collect(dest, ents, tools):
        collected["args"] = (dest, ents, tools)
        return {"context": "", "reliability": {}}

    monkeypatch.setattr(collect_mod, "collect_entities", fake_collect)
    deep_calls = []

    def fake_deep(old, fb, llm, enrich, max_retries=1):
        deep_calls.append((old, fb, llm, enrich))
        enrich([{"kind": "poi", "name": "司马台长城（夜游）"}])   # 模拟有新增实体 → 触发采集
        return old

    monkeypatch.setattr(review_mod, "apply_feedback_deep", fake_deep)
    normal_calls = []
    monkeypatch.setattr(review_mod, "apply_feedback",
                        lambda old, fb, llm, *a, **k: normal_calls.append(old) or old)

    body = {"dir": "plan-x", "version": 1, "overall": "", "edits": []}
    r = client.post("/api/review/submit", json=body)
    assert r.status_code == 200 and r.json()["ok"]
    assert r.json()["review_file"] == "plan-review-v1.html"
    assert len(deep_calls) == 1
    old_arg, fb_arg, llm_arg, _ = deep_calls[0]
    assert old_arg == deep and llm_arg is llm_stub
    assert fb_arg["dir"] == "plan-x" and fb_arg["edits"] == []
    assert collected["args"] == ("北京", [{"kind": "poi", "name": "司马台长城（夜游）"}], sentinel_tools)
    assert normal_calls == []

    # 普通初稿（无 generationMode）→ apply_feedback_deep 不被调用、不采集，apply_feedback 照旧
    deep_calls.clear(); collected.clear()
    (workdir / "tripData.json").write_text(
        json.dumps(fixture, ensure_ascii=False), encoding="utf-8")
    r2 = client.post("/api/review/submit", json={**body, "version": 2})
    assert r2.status_code == 200 and r2.json()["review_file"] == "plan-review-v2.html"
    assert deep_calls == [] and collected == {}
    assert normal_calls == [fixture]


def test_review_submit_deep_without_destination_skips_collection(monkeypatch, tmp_path):
    """深度初稿但任务列表里找不到对应 plan_dir（或目的地为空）→ enrich 返回空资料，不采集。"""
    runs = tmp_path / "runs"
    workdir = runs / "plan-x"
    workdir.mkdir(parents=True)
    fixture = json.loads((Path(__file__).parent / "fixtures" /
                          "beijing_trip.json").read_text(encoding="utf-8"))
    deep = json.loads(json.dumps(fixture))
    deep["generationMode"] = "deep"
    (workdir / "tripData.json").write_text(
        json.dumps(deep, ensure_ascii=False), encoding="utf-8")
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=runs, kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)

    import trip_agent.api as api_mod
    import trip_agent.chat as chat_mod
    import trip_agent.collect as collect_mod
    import trip_agent.review as review_mod

    def no_tools():
        raise AssertionError("无目的地不应构造工具集")

    monkeypatch.setattr(api_mod, "_default_tools", no_tools)
    monkeypatch.setattr(chat_mod, "_default_llm", staticmethod(lambda: object()))

    def boom(*a, **k):
        raise AssertionError("无目的地不应采集")

    monkeypatch.setattr(collect_mod, "collect_entities", boom)
    seen = {}

    def fake_deep(old, fb, llm, enrich, max_retries=1):
        seen["enrich"] = enrich
        return old

    monkeypatch.setattr(review_mod, "apply_feedback_deep", fake_deep)
    r = client.post("/api/review/submit", json={"dir": "plan-x", "version": 1, "overall": "", "edits": []})
    assert r.status_code == 200
    assert seen["enrich"]([{"kind": "poi", "name": "X"}]) == {"context": "", "reliability": {}}


# ---- 任务列表（会话 = 一个任务，2026-12-20 用户确认口径） ----


def _seed_task(app, runs, sid_hint=None):
    """造一个任务：会话 + 目的地 + 两条消息 + 行程目录与评审页 → 返回 (sid, workdir)。"""
    from trip_agent.requirement import RequirementState
    store = app.state.store
    sid = sid_hint or store.create_session()
    st = RequirementState()
    st.apply_patch({"destination": "北京"})
    store.save_state(sid, st)
    store.add_message(sid, "user", "去北京玩三天")
    store.add_message(sid, "assistant", "好的，我来安排")
    workdir = runs / ("plan-%s" % sid[:8])
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / "plan-review-v2.html").write_text("<html></html>", encoding="utf-8")
    store.set_plan_dir(sid, workdir.name)
    return sid, workdir


def _expected_default_title(created_at: str) -> str:
    """默认标题期望值：「Plan:YYMMDD-HH:MM」，时间取会话创建时刻（2026-12-26 用户定稿）。"""
    dt = datetime.fromisoformat(created_at)
    return "Plan:%s-%s" % (dt.strftime("%y%m%d"), dt.strftime("%H:%M"))


def test_sessions_list_detail_rename_and_soft_delete(tmp_path):
    """任务列表四能力：列表（含状态/自动标题）、详情（历史重放）、重命名、软删除。"""
    runs = tmp_path / "runs"
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=runs, kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    sid, workdir = _seed_task(app, runs)

    r = client.get("/api/sessions")
    assert r.status_code == 200
    tasks = r.json()["sessions"]
    assert len(tasks) == 1
    t = tasks[0]
    assert t["session_id"] == sid
    # 无自定义标题 → 默认标题「Plan:YYMMDD-HH:MM」（会话创建时刻）；目的地不参与标题，单独给
    assert t["title"] == _expected_default_title(t["created_at"])
    assert t["destination"] == "北京"
    assert t["status"] == "review" and t["status_label"] == "评审中"
    assert t["last_message"] == "去北京玩三天"
    assert t["review_version"] == 2 and t["finalized"] is False

    d = client.get("/api/sessions/%s" % sid).json()
    assert [m["content"] for m in d["messages"]] == ["去北京玩三天", "好的，我来安排"]
    assert d["review_url"] == "/t/%s/review" % workdir.name
    assert d["plan_url"] is None                # 未定版 → 正式页门禁，不给 URL

    # 重命名：自定义标题优先于默认标题；空串则回到默认标题
    assert client.post("/api/sessions/%s/title" % sid,
                       json={"title": "北京亲子三日"}).status_code == 200
    assert client.get("/api/sessions").json()["sessions"][0]["title"] == "北京亲子三日"
    client.post("/api/sessions/%s/title" % sid, json={"title": ""})
    t2 = client.get("/api/sessions").json()["sessions"][0]
    assert t2["title"] == _expected_default_title(t2["created_at"])

    # 定版后：状态 → 已定版，正式页 URL 出现
    (workdir / "plan.html").write_text("<html></html>", encoding="utf-8")
    d2 = client.get("/api/sessions/%s" % sid).json()
    assert d2["status"] == "finalized" and d2["status_label"] == "已定版"
    assert d2["plan_url"] == "/t/%s" % workdir.name

    # 软删除：从列表消失，但详情仍可取（非破坏性，磁盘产物保留）
    assert client.delete("/api/sessions/%s" % sid).status_code == 200
    assert client.get("/api/sessions").json()["sessions"] == []
    assert client.get("/api/sessions/%s" % sid).status_code == 200
    assert (workdir / "plan-review-v2.html").is_file()   # 磁盘产物未被动过


def test_sessions_rejects_bad_or_unknown_id(tmp_path):
    """非法 session_id 不得被接受；不存在的 → 404（列表/详情/删除/重命名同口径）。"""
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    # 路径遍历：路由层直接不匹配（404）或落到白名单被拒（400），都属安全
    assert client.get("/api/sessions/..%2F..").status_code in (400, 404)
    # 能路由到处理函数、但含白名单外的字符（连字符）→ 白名单拒绝
    assert client.get("/api/sessions/abc-def").status_code == 400
    assert client.post("/api/sessions/abc-def/title", json={"title": "x"}).status_code == 400
    assert client.get("/api/sessions/0123456789ab").status_code == 404
    assert client.delete("/api/sessions/0123456789ab").status_code == 404
    assert client.post("/api/sessions/0123456789ab/title",
                       json={"title": "x"}).status_code == 404


def test_sessions_list_title_defaults_to_plan_timestamp(tmp_path):
    """没有目的地也没有自定义标题 → 标题取默认「Plan:YYMMDD-HH:MM」（会话创建时刻）；
    首条消息前 16 字只在 created_at 解析失败时兜底，正常会话走不到。状态为「对话中」。"""
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    sid = app.state.store.create_session()
    app.state.store.add_message(sid, "user", "帮我看看下个月去哪玩比较好呢")
    t = client.get("/api/sessions").json()["sessions"][0]
    assert t["title"] == _expected_default_title(t["created_at"])
    assert t["status"] == "chatting" and t["plan_dir"] is None


def test_session_detail_rebuilds_result_card_and_english_url(tmp_path):
    """重放详情要能还原结果卡六字段与 English 入口（2026-12-21 修）。

    背景：detail 只活在实时 SSE 流里、历史没存；英文页是渲染时固化的静态文件。修复前
    重放出来的结果卡是空壳、预览卡的 English 永远灰禁——实测 plan-d334f593 的
    plan-en.html 在磁盘上却切不了英文。故详情接口按 tripData.json 重建 detail，
    并按 plan-en.html 是否存在给出 en_plan_url。
    """
    runs = tmp_path / "runs"
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=runs, kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    sid, workdir = _seed_task(app, runs)
    td = json.loads((Path(__file__).parent / "fixtures" /
                     "beijing_trip.json").read_text(encoding="utf-8"))
    (workdir / "tripData.json").write_text(json.dumps(td, ensure_ascii=False),
                                           encoding="utf-8")
    (workdir / "plan.html").write_text("<html></html>", encoding="utf-8")

    d = client.get("/api/sessions/%s" % sid).json()
    assert d["status"] == "finalized"
    assert d["plan_url"] == "/t/%s" % workdir.name
    assert d["en_plan_url"] is None            # 尚无英文页 → 不给出入口
    assert d["detail"]["title"] == td["title"]
    assert d["detail"]["date_range"] == td["dateRange"]
    assert d["detail"]["days"] == len(td["days"])
    assert d["detail"]["travelers"] == td["travelers"]
    assert d["detail"]["total"] == td["budget"]["total"]
    assert d["detail"]["per_person"] == td["budget"]["perPerson"]
    assert d["detail"]["weather_summary"] == td["weather"]["summary"]
    assert td["title"] in d["summary"]

    # 英文页出现后 → 入口给出（前端据此启用 English 切换）
    (workdir / "plan-en.html").write_text("<html></html>", encoding="utf-8")
    d2 = client.get("/api/sessions/%s" % sid).json()
    assert d2["en_plan_url"] == "/t/%s/plan-en.html" % workdir.name


def test_session_detail_survives_broken_tripdata(tmp_path):
    """tripData.json 坏掉/缺失时详情不炸：detail 置空、其余字段照常返回。"""
    runs = tmp_path / "runs"
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=runs, kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    sid, workdir = _seed_task(app, runs)
    (workdir / "tripData.json").write_text("{ 坏 JSON", encoding="utf-8")
    d = client.get("/api/sessions/%s" % sid)
    assert d.status_code == 200
    assert d.json()["detail"] is None and d.json()["summary"] == ""


def test_session_detail_returns_requirement_state(tmp_path):
    """详情接口要吐需求状态（requirement + missing）：前端据此重建要素栏与开工按钮。

    背景（2026-12-24 用户实测）：刷新后「已识别要素」栏与「开始规划」按钮整块消失——
    它们只活在 SSE 的 state 事件里，而详情接口原先不返回需求状态（状态本身一直落库）。
    """
    runs = tmp_path / "runs"
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=runs, kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    sid, _ = _seed_task(app, runs)  # 只填了目的地「北京」

    d = client.get("/api/sessions/%s" % sid).json()
    assert d["requirement"]["destination"] == "北京"
    # 核心四要素缺三 → 缺失清单按 missing_core() 的固定顺序给出
    assert d["missing"] == ["start_date", "days", "party"]

    # 要素补齐 → missing 清空（前端据此重建「开始规划」按钮）
    st = app.state.store.get_state(sid)
    st.apply_patch({"start_date": "2026-12-26", "days": 2, "adults": 2})
    app.state.store.save_state(sid, st)
    d2 = client.get("/api/sessions/%s" % sid).json()
    assert d2["missing"] == []
    assert d2["requirement"]["start_date"] == "2026-12-26"
    assert d2["requirement"]["days"] == 2


# ---- 文字摘要（要素齐后 CTA 第一阶段）：POST /api/summary ----

def _seed_ready_session(app):
    """建一个核心要素齐备（is_ready）的会话，返回 sid。"""
    from trip_agent.requirement import RequirementState
    store = app.state.store
    sid = store.create_session()
    store.save_state(sid, RequirementState(origin="成都", destination="北京",
                                           start_date="2026-12-26", days=2,
                                           adults=2, budget=8000))
    store.add_message(sid, "user", "12月26号从成都去北京玩两天，两个人，预算8000")
    return sid


def test_api_summary_generates_text_and_marks_done(tmp_path, monkeypatch):
    """要素齐 → 返回文字摘要；落一条 role="summary" 消息；详情给出 text_summary_done。"""
    import trip_agent.chat as chat_mod, trip_agent.llm as llm_mod
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    sid = _seed_ready_session(app)
    assert client.get("/api/sessions/%s" % sid).json()["text_summary_done"] is False

    def fake_llm_factory():
        llm = llm_mod.LLM(api_key="test")
        llm._chat = lambda s, u, mt: "第 1 天：落地后逛前门大街；第 2 天：慕田峪长城。"
        return llm
    monkeypatch.setattr(chat_mod, "_default_llm", staticmethod(fake_llm_factory))

    r = client.post("/api/summary", json={"session_id": sid})
    assert r.status_code == 200
    assert r.json()["text"].startswith("第 1 天")

    # 摘要存进历史（role=summary）→ 刷新/重放不丢，且详情据此把 CTA 切到第二阶段
    msgs = app.state.store.get_messages(sid)
    assert msgs[-1]["role"] == "summary" and "慕田峪" in msgs[-1]["content"]
    d = client.get("/api/sessions/%s" % sid).json()
    assert d["text_summary_done"] is True
    assert d["messages"][-1]["role"] == "summary"


def test_api_summary_prompt_includes_recent_corrections(tmp_path, monkeypatch):
    """摘要生成必须看到最近对话：行程级修正（换景点）不落在要素字段里、只活在
    对话中——不传历史就会"改了但新摘要照旧"（2026-12-24 用户实测：改长陵后
    新摘要仍写长城）。"""
    import trip_agent.chat as chat_mod, trip_agent.llm as llm_mod
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    sid = _seed_ready_session(app)
    app.state.store.add_message(sid, "user", "将长城改为长陵")

    captured = {}

    def fake_llm_factory():
        llm = llm_mod.LLM(api_key="test")

        def _chat(s, u, mt):
            captured["system"], captured["user"] = s, u
            return "【行程安排】第 2 天：长陵。"
        llm._chat = _chat
        return llm
    monkeypatch.setattr(chat_mod, "_default_llm", staticmethod(fake_llm_factory))

    r = client.post("/api/summary", json={"session_id": sid})
    assert r.status_code == 200
    # 修正消息进入摘要提示词，且带有"以最近对话为准"的指令；系统提示词含修正要求
    assert "将长城改为长陵" in captured["user"]
    assert "最近对话" in captured["user"]
    assert "修正" in captured["system"]


def test_api_summary_requires_ready_state(tmp_path, monkeypatch):
    """要素未齐 → 422 人话提示，且**不调用模型**（按钮本不该出现，防越权调用）。"""
    import trip_agent.chat as chat_mod, trip_agent.llm as llm_mod
    from trip_agent.requirement import RequirementState
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    store = app.state.store
    sid = store.create_session()
    store.save_state(sid, RequirementState(destination="北京"))

    factory_calls = []

    def fake_llm_factory():
        factory_calls.append(1)
        return llm_mod.LLM(api_key="test")
    monkeypatch.setattr(chat_mod, "_default_llm", staticmethod(fake_llm_factory))

    r = client.post("/api/summary", json={"session_id": sid})
    assert r.status_code == 422
    assert "核心要素还没齐" in r.json()["detail"]
    assert factory_calls == []
    assert len(store.get_messages(sid)) == 0


def test_api_summary_maps_llm_failure_to_503(tmp_path, monkeypatch):
    """模型失败 → 503 人话提示，且不落任何摘要消息（不让用户看到空白摘要）。"""
    import trip_agent.chat as chat_mod, trip_agent.llm as llm_mod
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    sid = _seed_ready_session(app)

    def fake_llm_factory():
        llm = llm_mod.LLM(api_key="test")

        def boom(s, u, mt):
            raise llm_mod.LLMError("429 用量上限")
        llm._chat = boom
        return llm
    monkeypatch.setattr(chat_mod, "_default_llm", staticmethod(fake_llm_factory))

    r = client.post("/api/summary", json={"session_id": sid})
    assert r.status_code == 503
    assert "模型" in r.json()["detail"]
    assert [m["role"] for m in app.state.store.get_messages(sid)] == ["user"]

