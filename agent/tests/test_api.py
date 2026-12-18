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
