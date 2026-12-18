# agent/tests/test_api.py
import json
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
    """is_ready 且 destination 确定：chat 流内自动起规划，桥接 progress + result 并落库 plan_dir。"""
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
        return SimpleNamespace(trip_data={"title": "北京两日", "budget": {"total": 6000}})
    monkeypatch.setattr(pipe_mod, "run_pipeline", fake_run)
    r = client.post("/api/chat", json={"message": "12月26号从成都去北京玩两天，两个人"})
    events = _parse_sse(r.text)
    kinds = [ev for ev, _ in events]
    assert "message" in kinds and "progress" in kinds and "result" in kinds and "error" not in kinds
    result = next(data for ev, data in events if ev == "result")
    assert result["plan_url"].startswith("/t/plan-")
    assert "北京两日" in result["summary"] and "6000" in result["summary"]
    sid = next(data["session_id"] for ev, data in events if ev == "state")
    assert app.state.store.get_plan_dir(sid) == result["plan_url"][3:]  # result 已落库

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
    cand = next(data for ev, data in events if ev == "candidates")
    assert cand["candidates"][0]["name"] == "三亚"
    assert cand["candidates"][0]["rain_days"] is not None
    assert any(ev == "state" and "destination" in data["missing"] for ev, data in events)
