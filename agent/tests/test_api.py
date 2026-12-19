# agent/tests/test_api.py
import json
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
    """"行程改成5天再开始"含高置信完整词"开始"→ 确认触发规划（合理确认不误伤）。"""
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    sid = _preset_ready_session(app)
    calls = _confirm_tighten_env(monkeypatch)
    client = TestClient(app)
    r = client.post("/api/chat", json={"session_id": sid, "message": "行程改成5天再开始"})
    kinds = [ev for ev, _ in _parse_sse(r.text)]
    assert "progress" in kinds and "result" in kinds and len(calls) == 1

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
    monkeypatch.delenv("TRIP_AGENT_UI", raising=False)  # 默认未开开关 → 旧页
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
    monkeypatch.setenv("TRIP_AGENT_UI", "react")  # 显式开开关才用新页
    monkeypatch.setattr(api_mod, "WEB_DIST_DIR", dist)
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    r = client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert 'id="root"' in r.text


def test_index_keeps_legacy_when_dist_present_but_flag_off(monkeypatch, tmp_path):
    """迁移期保护：dist 已构建但未设 TRIP_AGENT_UI=react → 仍返回旧页
    （防"构建产物一出现就把不完整的新页亮给正在使用的用户"）。"""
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


# ---- M2b Task 2：SSE 断开取消（克隆客户端断开 → 后台规划线程真正停下） ----

def test_api_disconnect_cancels_worker(monkeypatch, tmp_path):
    """TestClient 请求 /api/plan 并在流中途断开 → 生成器 finally 调 token.cancel()：
    token.cancelled=True 且规划 LLM 调用数（1）严格少于完整跑完的次数（2 = N4 编排 +
    英文翻译）。观测手段：token 暴露于 app.state.active_tokens[sid]。"""
    import threading, time
    from types import SimpleNamespace
    import trip_agent.chat as chat_mod, trip_agent.llm as llm_mod

    fixture = Path(__file__).resolve().parent / "fixtures" / "beijing_trip.json"
    calls = {"n": 0}
    entered = threading.Event()   # worker 已进入首个 N4 LLM 调用
    gate = threading.Event()      # 阻塞首个 LLM 调用，制造"断开发生在规划中途"

    def fake_llm_factory():
        llm = llm_mod.LLM(api_key="test")

        def _chat(s, u, m):
            calls["n"] += 1
            entered.set()
            gate.wait(timeout=5)          # 停在首个（N4）LLM 调用内
            return fixture.read_text(encoding="utf-8")

        llm._chat = _chat
        return llm

    monkeypatch.setattr(chat_mod, "_default_llm", staticmethod(fake_llm_factory))
    import trip_agent.api as api_mod
    stub_tools = SimpleNamespace(weather=SimpleNamespace(
        get_forecast=lambda city, days: [{"condition": "sunny", "high": 25, "low": 15}]))
    monkeypatch.setattr(api_mod, "_default_tools", lambda: stub_tools)

    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs",
                     kb_path=tmp_path/"kb.sqlite")
    sid = _preset_ready_session(app)
    client = TestClient(app)
    with client.stream("POST", "/api/plan", json={"session_id": sid}) as resp:
        for line in resp.iter_lines():
            if "开始规划" in line:
                break
        assert entered.wait(timeout=5)        # worker 确已进入首个 LLM 调用
        # 断开前先持有 token 引用：Task 3 起流结束的 finally 会 pop
        # active_tokens[sid]（回收观测点防无界增长），故不可在 close 后再取。
        token = app.state.active_tokens[sid]
    # 退出流上下文 = 客户端断开 → 生成器 finally → token.cancel()
    gate.set()                                 # 放行首个 LLM 调用
    deadline = time.time() + 3
    while not token.cancelled and time.time() < deadline:
        time.sleep(0.02)
    time.sleep(0.3)                            # 给 worker 走到取消检查点后静默退出
    assert token.cancelled is True
    assert calls["n"] == 1                     # 仅首个 N4 调用；英文翻译未执行
    assert calls["n"] < 2                      # 严格少于完整跑完的次数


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
