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


def _guest_id(client):
    """从 set-cookie 解析当前客户端的游客 guest_id（归属校验后 plan 需按身份建会话）。"""
    import re
    from trip_agent import auth as auth_mod
    r = client.get("/")
    assert r.status_code == 200
    set_cookie = r.headers.get("set-cookie", "")
    assert "trip_agent_guest=" in set_cookie, set_cookie
    tok = re.search(r"trip_agent_guest=([^;]+)", set_cookie).group(1)
    return auth_mod.parse_guest_token(tok, auth_mod.cookie_secret())["guest_id"]


def _ready_session(store, owner=None):
    """建一个要素齐备的会话（pipeline 验证门通过）；owner=归属键——M1 归属校验
    （最终审查）要求发起者与会话 owner 一致，否则 404。"""
    sid = store.create_session(owner)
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
    gid = _guest_id(client)
    store = SessionStore(env / "s.sqlite")
    sid = _ready_session(store, f"g:{gid}")  # 会话归属该游客（M1 归属校验）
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
    u = store.get_user_by_username("userq")
    sid = _ready_session(store, f"u:{u['id']}")  # 归属该用户（M1）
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
    u = store.get_user_by_username("userf")
    sid = store.create_session(f"u:{u['id']}")  # 归属该用户（M1）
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
    u = store.get_user_by_username("userc")
    sid = _ready_session(store, f"u:{u['id']}")  # 归属该用户（M1）
    client.post("/api/plan", json={"session_id": sid})
    rows = store._conn.execute(
        "SELECT std_count FROM daily_quota WHERE subject LIKE 'u:%'").fetchall()
    assert rows and rows[0][0] == 1  # 取消不退回（防刷）


def test_asr_consumes_same_std_pool(env, client, monkeypatch):
    # asr 消耗 1 次标准额度（拍板②A）：游客 2 次 plan + 1 次 asr = 3 → 第 4 次拒
    _fake_pipeline(monkeypatch, "ok")
    gid = _guest_id(client)  # 稳定游客身份 + 会话归属（M1）
    store = SessionStore(env / "s.sqlite")
    sid = _ready_session(store, f"g:{gid}")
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


# ---------- 最终审查修复回归（2026-12-28 Ruling：修全部 major+minor） ----------

def test_chat_other_session_404(env, client):
    """M1：游客传他人 sid 对话 → 404（原先可读他人消息并写入污染会话）。"""
    _register(client, "chatowner")
    store = SessionStore(env / "s.sqlite")
    u = store.get_user_by_username("chatowner")
    sid = store.create_session(f"u:{u['id']}")
    other = _anon_client(env)
    assert other.get("/").status_code == 200
    assert other.post("/api/chat",
                      json={"session_id": sid, "message": "hello"}).status_code == 404


def test_summary_other_session_404(env, client):
    """M1：游客对他人要素齐会话要摘要 → 404（原先 200 泄露他人行程要素）。"""
    _register(client, "sumowner")
    store = SessionStore(env / "s.sqlite")
    u = store.get_user_by_username("sumowner")
    sid = _ready_session(store, f"u:{u['id']}")
    other = _anon_client(env)
    assert other.get("/").status_code == 200
    assert other.post("/api/summary", json={"session_id": sid}).status_code == 404


def test_plan_other_session_404_no_quota_charge(env, client, monkeypatch):
    """M1：非本人 sid 起规划 → 404，且不扣发起者配额（越权不得消耗额度）。"""
    import trip_agent.quota as quota_mod
    _fake_pipeline(monkeypatch, "ok")
    gid = _guest_id(client)
    store = SessionStore(env / "s.sqlite")
    other_sid = store.create_session("g:someoneelse")
    assert client.post("/api/plan", json={"session_id": other_sid}).status_code == 404
    assert store.get_quota(f"g:{gid}", quota_mod._today())[0] == 0  # 未扣


def test_asr_quota_fourth_429(env, client, monkeypatch):
    """M3：asr 超限 → 429（原先未捕获 QuotaExceeded → 500）。"""
    _fake_pipeline(monkeypatch, "ok")
    gid = _guest_id(client)
    store = SessionStore(env / "s.sqlite")
    sid = _ready_session(store, f"g:{gid}")
    for _ in range(3):
        assert client.post("/api/plan", json={"session_id": sid}).status_code == 200

    async def _fake_recognize(pcm):
        return "x"
    monkeypatch.setattr("trip_agent.xfyun_asr.recognize", _fake_recognize)
    r = client.post("/api/asr", content=b"\x00\x00")
    assert r.status_code == 429
    body = r.json()
    assert body["detail"] and "used" in body and body["limit"] == 3


def test_busy_rejects_refund_quota(env, client, monkeypatch):
    """M4：BUSY 拒绝不消耗配额（原先先扣后拒白扣 1 次）。"""
    import threading
    import trip_agent.api as api_mod
    import trip_agent.quota as quota_mod
    started = threading.Event()
    release = threading.Event()

    def _run(req, **kw):
        started.set()
        release.wait(30)  # 阻塞 worker 保住会话锁（由测试显式放行）
        class R:
            trip_data = {"title": "t", "days": []}
            verify = None
            en_html_path = None
        return R()
    monkeypatch.setattr(pipe_mod, "run_pipeline", _run)
    gid = _guest_id(client)
    store = SessionStore(env / "s.sqlite")
    sid = _ready_session(store, f"g:{gid}")
    # 第一个规划在后台线程发起（TestClient.post 会消费完整 SSE 流，须并发才能
    # 让流保持"进行中"——同步发第二个请求时锁必须仍被 worker 持有）
    holder = {}

    def _first():
        holder["r1"] = client.post("/api/plan", json={"session_id": sid})
    t = threading.Thread(target=_first, daemon=True)
    t.start()
    assert started.wait(10)
    # 流进行中发第二个 → BUSY error 事件，已扣的 1 次即时退回
    r2 = client.post("/api/plan", json={"session_id": sid})
    assert r2.status_code == 200
    assert api_mod.PLAN_BUSY_MESSAGE in r2.text
    # 净计数 == 1：第一次（进行中）未退 + 第二次（BUSY）已退回
    assert store.get_quota(f"g:{gid}", quota_mod._today())[0] == 1
    release.set()
    t.join(30)
    assert holder["r1"].status_code == 200


def test_theme_invalid_422_no_quota_charge(env, client, monkeypatch):
    """M4：theme 非法 422 不扣配额（原先扣费之后才校验，白扣 1 次）。"""
    import trip_agent.quota as quota_mod
    gid = _guest_id(client)
    store = SessionStore(env / "s.sqlite")
    sid = _ready_session(store, f"g:{gid}")
    r = client.post("/api/plan", json={"session_id": sid, "theme": "nope"})
    assert r.status_code == 422
    assert store.get_quota(f"g:{gid}", quota_mod._today())[0] == 0  # 未扣


def test_review_endpoints_owner_check(env, client):
    """M1：review 四入口对他人 dir → 404（dir 可从公开分享链接 URL 获得）。"""
    _register(client, "revowner")
    store = SessionStore(env / "s.sqlite")
    u = store.get_user_by_username("revowner")
    sid = store.create_session(f"u:{u['id']}")
    store.set_plan_dir(sid, "plan-revown1")
    runs = env / "runs" / "plan-revown1"
    runs.mkdir(parents=True, exist_ok=True)
    (runs / "tripData.json").write_text("{}", encoding="utf-8")
    (runs / "plan-review-v1.html").write_text("<html>r</html>", encoding="utf-8")
    other = _anon_client(env)
    assert other.get("/").status_code == 200
    body = {"dir": "plan-revown1", "version": 1, "edits": []}
    assert other.post("/api/review/save", json=body).status_code == 404
    assert other.post("/api/review/submit", json=body).status_code == 404
    assert other.post("/api/review/finalize", json=body).status_code == 404
    assert other.get("/t/plan-revown1/review").status_code == 404
    # owner 正常（归属校验不误伤）
    assert client.post("/api/review/save", json=body).status_code == 200


def test_chat_confirm_quota_429_event_has_status(env, client, monkeypatch):
    """m1：chat 确认分支配额超限的 error 事件带 status=429——前端 quota-guide
    以 b.status===429 判定渲染注册引导（与 /api/plan 的 HTTP 429 口径一致）。"""
    import json as _json
    from types import SimpleNamespace
    import trip_agent.chat as chat_mod

    def _fake_turn(state, history, message, llm):
        return SimpleNamespace(reply="好的，马上开始", patch={}, insight_patch=[],
                               candidates_needed=False, is_modification=False)
    monkeypatch.setattr(chat_mod, "chat_turn", _fake_turn)
    _fake_pipeline(monkeypatch, "ok")
    gid = _guest_id(client)
    store = SessionStore(env / "s.sqlite")
    sid = _ready_session(store, f"g:{gid}")
    for _ in range(3):  # 用满游客 3 次标准额度
        assert client.post("/api/plan", json={"session_id": sid}).status_code == 200
    r = client.post("/api/chat", json={"session_id": sid, "message": "确认"})
    assert r.status_code == 200
    blocks = [b for b in r.text.split("\n\n") if b.startswith("event: error")]
    assert blocks, r.text
    data = _json.loads(blocks[0].split("data: ", 1)[1])
    assert data["status"] == 429 and data["used"] == 3 and data["limit"] == 3


def test_chat_first_turn_owns_session_and_continues(env, client, monkeypatch):
    """首聊建会话归属当前主体（修复轮补丁）：游客无 sid 发首条消息 → 会话
    owner=g:<该游客> → 拿返回 sid 继续第二条 → 200（无归属缺陷下第二轮必 404）。"""
    import json as _json
    from types import SimpleNamespace
    import trip_agent.chat as chat_mod

    def _fake_turn(state, history, message, llm):
        return SimpleNamespace(reply="收到", patch={}, insight_patch=[],
                               candidates_needed=False, is_modification=False)
    monkeypatch.setattr(chat_mod, "chat_turn", _fake_turn)
    gid = _guest_id(client)
    # 首聊：不带 session_id
    r1 = client.post("/api/chat", json={"message": "你好"})
    assert r1.status_code == 200, r1.text[:120]
    state_blocks = [b for b in r1.text.split("\n\n") if b.startswith("event: state")]
    assert state_blocks, r1.text[:200]
    sid = _json.loads(state_blocks[0].split("data: ", 1)[1])["session_id"]
    # 库内归属：该游客
    store = SessionStore(env / "s.sqlite")
    owner = store._conn.execute(
        "SELECT owner_key FROM sessions WHERE id = ?", (sid,)).fetchone()[0]
    assert owner == f"g:{gid}", owner
    # 第二条消息（带 sid）不再 404
    r2 = client.post("/api/chat", json={"session_id": sid, "message": "继续"})
    assert r2.status_code == 200, r2.text[:120]
