"""Task 7 测试：会话归属过滤、生成配额接入、深度门控、分享签发归属。"""
import json

import pytest
from fastapi.testclient import TestClient

from trip_agent import pipeline as pipe_mod
from trip_agent.api import create_app
from trip_agent.requirement import RequirementState as _RS
from trip_agent.session_store import SessionStore


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIP_AGENT_ADMIN_PASSWORD", "adminpw8")
    return tmp_path


@pytest.fixture
def client(env):
    return TestClient(create_app(db_path=env / "s.sqlite",
                                 runs_dir=env / "runs", kb_path=env / "kb.sqlite"))


def _anon_client(env):
    """独立的匿名客户端（独立 cookie jar = 独立游客身份）。"""
    return TestClient(create_app(db_path=env / "s.sqlite",
                                 runs_dir=env / "runs", kb_path=env / "kb.sqlite"))


def _register(client, username="alice", password="password8"):
    r = client.post("/api/auth/register",
                    json={"username": username, "password": password})
    assert r.status_code == 201, r.text
    return r


def _fake_pipeline(monkeypatch, behavior="ok"):
    """注入假 pipeline：ok=正常返回 / fail=抛异常 / cancel=抛取消。"""
    def _run(req, **kwargs):
        if behavior == "fail":
            raise RuntimeError("fake llm down")
        if behavior == "cancel":
            raise pipe_mod.__dict__.get("PipelineCancelled", Exception)("cancelled")
        class R:
            trip_data = {"title": "t", "days": []}
            verify = None
            en_html_path = None
        return R()
    monkeypatch.setattr(pipe_mod, "run_pipeline", _run)


def _ready_session(store):
    """建一个要素齐备的会话（pipeline 验证门通过）。"""
    sid = store.create_session()
    st = _RS()
    st.apply_patch({"destination": "北京", "days": 2,
                    "start_date": "2027-01-01", "adults": 2})
    store.save_state(sid, st)
    return sid


def _prep_run_dir(env, sid):
    runs = env / "runs"
    runs.mkdir(exist_ok=True)


# ---------- 会话归属 ----------

def test_guest_a_cannot_see_guest_b_sessions(env):
    ca = _anon_client(env)   # 游客 A
    cb = _anon_client(env)   # 游客 B
    r0 = ca.get("/")         # 拿游客 cookie
    assert r0.status_code == 200
    r = cb.get("/")
    assert r.status_code == 200
    import re
    from trip_agent import auth as auth_mod
    set_cookie_a = r0.headers.get("set-cookie", "")
    assert "trip_agent_guest=" in set_cookie_a, set_cookie_a
    tok_a = re.search(r"trip_agent_guest=([^;]+)", set_cookie_a).group(1)
    gid_a = auth_mod.parse_guest_token(tok_a, auth_mod.cookie_secret())["guest_id"]
    store = SessionStore(env / "s.sqlite")
    store.create_session(f"g:{gid_a}")
    seen_b = cb.get("/api/sessions").json()["sessions"]
    assert seen_b == []  # B 看不到 A 的会话
    seen_a = ca.get("/api/sessions").json()["sessions"]
    assert len(seen_a) == 1


def test_user_cannot_read_or_delete_others_session(env, client):
    _register(client, "owner1")
    store = SessionStore(env / "s.sqlite")
    u1 = store.get_user_by_username("owner1")
    sid = store.create_session(f"u:{u1['id']}")
    # 另一用户
    other = _anon_client(env)
    _register(other, "owner2")
    assert other.get(f"/api/sessions/{sid}").status_code == 404
    assert other.delete(f"/api/sessions/{sid}").status_code == 404
    assert other.post(f"/api/sessions/{sid}/title", json={"title": "x"}).status_code == 404
    # 所有者正常
    assert client.get(f"/api/sessions/{sid}").status_code == 200
    assert client.get("/api/sessions").json()["sessions"][0]["session_id"] == sid


# ---------- 生成配额 ----------

def test_plan_quota_guest_fourth_429(env, client, monkeypatch):
    _fake_pipeline(monkeypatch, "ok")
    assert client.get("/").status_code == 200  # 先取游客 cookie（稳定 guest 身份）
    store = SessionStore(env / "s.sqlite")
    sid = _ready_session(store)
    for i in range(3):
        r = client.post("/api/plan", json={"session_id": sid})
        assert r.status_code == 200, r.text
    r = client.post("/api/plan", json={"session_id": sid})
    assert r.status_code == 429
    body = r.json()
    assert body["detail"] and "used" in body and body["limit"] == 3


def test_plan_quota_deep_guest_403(env, client, monkeypatch):
    _fake_pipeline(monkeypatch, "ok")
    store = SessionStore(env / "s.sqlite")
    sid = store.create_session()
    r = client.post("/api/plan", json={"session_id": sid, "depth": "deep"})
    assert r.status_code == 403  # 游客深度被门控（配额之前）


def test_plan_quota_user_std_and_deep_split(env, client, monkeypatch):
    _fake_pipeline(monkeypatch, "ok")
    _register(client, "userq")
    store = SessionStore(env / "s.sqlite")
    sid = _ready_session(store)
    for _ in range(3):
        assert client.post("/api/plan", json={"session_id": sid}).status_code == 200
    assert client.post("/api/plan", json={"session_id": sid}).status_code == 429
    # 深度额度独立：标准用完不影响深度（各有 3 次）
    for _ in range(3):
        assert client.post("/api/plan",
                           json={"session_id": sid, "depth": "deep"}).status_code == 200
    assert client.post("/api/plan",
                       json={"session_id": sid, "depth": "deep"}).status_code == 429


def test_plan_fail_refunds_quota(env, client, monkeypatch):
    _fake_pipeline(monkeypatch, "fail")
    _register(client, "userf")
    store = SessionStore(env / "s.sqlite")
    sid = store.create_session()
    r = client.post("/api/plan", json={"session_id": sid})
    # SSE 流内 error 事件；HTTP 200。异常 → 退回 → 计数 0
    assert r.status_code == 200
    assert "error" in r.text
    # 精确断言：失败退回后，该用户当日 std 计数为 0（无行或归零）
    rows = store._conn.execute(
        "SELECT std_count FROM daily_quota WHERE subject LIKE 'u:%'").fetchall()
    assert rows == [] or all(r[0] == 0 for r in rows)  # 已退回


def test_plan_cancel_does_not_refund(env, client, monkeypatch):
    import trip_agent.api as api_mod
    from trip_agent.cancel import PipelineCancelled
    # worker 取消后静默 return（不发事件）→ SSE 生成器等满超时才收尾；
    # 测试把 600s 超时缩短为 1s，避免真实等待。
    monkeypatch.setattr(api_mod, "PIPELINE_QUEUE_TIMEOUT", 1.0)
    monkeypatch.setattr(api_mod, "HEARTBEAT_INTERVAL", 0.2)
    def _run(req, **kw):
        raise PipelineCancelled("cancelled")
    monkeypatch.setattr(pipe_mod, "run_pipeline", _run)
    _register(client, "userc")
    store = SessionStore(env / "s.sqlite")
    sid = _ready_session(store)
    client.post("/api/plan", json={"session_id": sid})
    rows = store._conn.execute(
        "SELECT std_count FROM daily_quota WHERE subject LIKE 'u:%'").fetchall()
    assert rows and rows[0][0] == 1  # 取消不退回（防刷）


def test_asr_consumes_same_std_pool(env, client, monkeypatch):
    # asr 消耗 1 次标准额度（拍板②A）：游客 2 次 plan + 1 次 asr = 3 → 第 4 次拒
    _fake_pipeline(monkeypatch, "ok")
    assert client.get("/").status_code == 200  # 稳定游客身份
    store = SessionStore(env / "s.sqlite")
    sid = _ready_session(store)
    for _ in range(2):
        assert client.post("/api/plan", json={"session_id": sid}).status_code == 200

    async def _fake_recognize(pcm):
        return "你好"
    monkeypatch.setattr("trip_agent.xfyun_asr.recognize", _fake_recognize)
    r = client.post("/api/asr", content=b"\x00\x00")
    assert r.status_code == 200
    r = client.post("/api/plan", json={"session_id": sid})
    assert r.status_code == 429  # asr 吃掉了第 3 次


# ---------- 分享签发 ----------

def test_share_link_owner_check(env, client):
    _register(client, "share1")
    store = SessionStore(env / "s.sqlite")
    u = store.get_user_by_username("share1")
    sid = store.create_session(f"u:{u['id']}")
    store.set_plan_dir(sid, "plan-abc123")
    runs = env / "runs" / "plan-abc123"
    runs.mkdir(parents=True, exist_ok=True)
    (runs / "plan.html").write_text("<html>ok</html>", encoding="utf-8")
    # 他人目录 → 404
    assert client.post("/api/share-link", json={"dir": "plan-other999"}).status_code == 404
    # 自己目录 → 200 带签名
    r = client.post("/api/share-link", json={"dir": "plan-abc123"})
    assert r.status_code == 200 and "/plan.html?e=" in r.json()["path"]
