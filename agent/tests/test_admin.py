"""Task 8 管理端点测试：用户管理、封禁、统计、审计、系统配置（全需 admin）。"""
import pytest
from fastapi.testclient import TestClient

from trip_agent.api import create_app
from trip_agent.session_store import SessionStore

ADMIN_ENV = {"TRIP_AGENT_ADMIN_PASSWORD": "adminpw8"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    for k, v in ADMIN_ENV.items():
        monkeypatch.setenv(k, v)
    return tmp_path


@pytest.fixture
def admin_client(env):
    c = TestClient(create_app(db_path=env / "s.sqlite", runs_dir=env / "runs",
                              kb_path=env / "kb.sqlite"))
    r = c.post("/api/auth/login", json={"account": "admin", "password": "adminpw8"})
    assert r.status_code == 200
    return c


def _register(client, username="alice", password="password8"):
    r = client.post("/api/auth/register",
                    json={"username": username, "password": password})
    assert r.status_code == 201, r.text
    return r


def _register_other(env, username, password="password8"):
    """在独立 client 上注册用户（避免覆盖 admin_client 的登录 cookie）。"""
    c = TestClient(create_app(db_path=env / "s.sqlite", runs_dir=env / "runs",
                              kb_path=env / "kb.sqlite"))
    return _register(c, username, password)


# ---------- 非 admin 一律 403 ----------

ADMIN_ENDPOINTS = [
    ("get", "/api/admin/users"),
    ("post", "/api/admin/users/1/ban"),
    ("post", "/api/admin/users/1/reset-password"),
    ("delete", "/api/admin/users/1"),
    ("get", "/api/admin/stats"),
    ("get", "/api/admin/users/1/sessions"),
    ("get", "/api/admin/sessions/nonexist"),
    ("get", "/api/admin/config"),
    ("put", "/api/admin/config"),
]


def test_admin_users_no_password_hash(admin_client, env):
    """M2（最终审查）：管理用户列表不回传 password_hash / password_changed_at
    ——admin 会话被劫持或前端 XSS 时不得拉走全量哈希做离线攻击。"""
    _register_other(env, "hashleak")
    rows = admin_client.get("/api/admin/users").json()["users"]
    assert rows
    for u in rows:
        assert "password_hash" not in u
        assert "password_changed_at" not in u


@pytest.mark.parametrize("method,path", ADMIN_ENDPOINTS)
def test_non_admin_blocked(env, method, path):
    c = TestClient(create_app(db_path=env / "s.sqlite", runs_dir=env / "runs",
                              kb_path=env / "kb.sqlite"))
    _register(c, "plainuser")
    kwargs = {"json": {}} if method in ("post", "put") else {}
    r = getattr(c, method)(path, **kwargs)
    assert r.status_code == 403, (path, r.status_code, r.text[:100])


def test_anonymous_blocked(env):
    c = TestClient(create_app(db_path=env / "s.sqlite", runs_dir=env / "runs",
                              kb_path=env / "kb.sqlite"))
    assert c.get("/api/admin/users").status_code == 401  # guard 无身份 401（未入游客表）


# ---------- 用户管理 ----------

def test_users_list_pagination_search(admin_client, env):
    _register_other(env, "alice")
    _register_other(env, "bobby")
    data = admin_client.get("/api/admin/users").json()
    assert data["total"] >= 3  # admin + 2
    names = {u["username"] for u in data["users"]}
    assert {"admin", "alice", "bobby"} <= names
    rows = admin_client.get("/api/admin/users", params={"q": "bob"}).json()
    assert {u["username"] for u in rows["users"]} == {"bobby"}


def test_ban_and_unban(admin_client, env):
    _register_other(env, "banned1")
    u = admin_client.get("/api/admin/users", params={"q": "banned1"}).json()["users"][0]
    assert admin_client.post(f"/api/admin/users/{u['id']}/ban",
                             json={"banned": True}).status_code == 200
    # 被封禁者登录被拒（独立 client 同库）
    lc = TestClient(create_app(db_path=env / "s.sqlite", runs_dir=env / "runs",
                               kb_path=env / "kb.sqlite"))
    r = lc.post("/api/auth/login", json={"account": "banned1", "password": "password8"})
    assert r.status_code == 403
    # 解封恢复
    assert admin_client.post(f"/api/admin/users/{u['id']}/ban",
                             json={"banned": False}).status_code == 200
    assert lc.post("/api/auth/login",
                   json={"account": "banned1", "password": "password8"}).status_code == 200


def test_admin_cannot_ban_or_delete_self(admin_client):
    me = admin_client.get("/api/admin/users", params={"q": "admin"}).json()["users"][0]
    assert admin_client.post(f"/api/admin/users/{me['id']}/ban",
                             json={"banned": True}).status_code == 400
    assert admin_client.delete(f"/api/admin/users/{me['id']}").status_code == 400


def test_admin_reset_password_kicks_sessions(admin_client, env):
    _register_other(env, "victim")
    u = admin_client.get("/api/admin/users", params={"q": "victim"}).json()["users"][0]
    from trip_agent import auth as auth_mod
    from trip_agent.session_store import SessionStore
    old_tok = auth_mod.make_auth_token(u["id"], "user", auth_mod.cookie_secret())
    store = SessionStore(env / "s.sqlite")
    assert auth_mod.auth_ok(old_tok, auth_mod.cookie_secret(), store) is not None
    import time
    time.sleep(1.1)  # 保证 reset 时间戳（秒级）严格晚于 cookie iat
    r = admin_client.post(f"/api/admin/users/{u['id']}/reset-password",
                          json={"new_password": "brandnew8"})
    assert r.status_code == 200
    assert auth_mod.auth_ok(old_tok, auth_mod.cookie_secret(), store) is None  # 旧会话失效


def test_delete_user_cascades(admin_client, env):
    _register_other(env, "gone")
    u = admin_client.get("/api/admin/users", params={"q": "gone"}).json()["users"][0]
    store = SessionStore(env / "s.sqlite")
    sid = store.create_session(f"u:{u['id']}")
    r = admin_client.delete(f"/api/admin/users/{u['id']}")
    assert r.status_code == 200
    assert store.get_user(u["id"]) is None
    assert store.has_session(sid) is False


# ---------- 统计 ----------

def test_stats_numbers(admin_client, env):
    _register_other(env, "stat1")
    from trip_agent import quota as quota_mod
    store = SessionStore(env / "s.sqlite")
    date = quota_mod._today()
    store.quota_consume("g:ga", date, "std")
    store.quota_consume("g:gb", date, "deep")
    store.quota_consume("gip:9.9.9.9", date, "std")  # 不计游客数/不计生成
    st = admin_client.get("/api/admin/stats").json()
    assert st["user_count"] >= 2  # admin + stat1
    assert st["guest_today"] == 2
    assert st["std_gen"] == 1 and st["deep_gen"] == 1
    assert st["banned_count"] == 0


# ---------- 审计 ----------

def test_audit_reads_other_users_sessions(admin_client, env):
    _register_other(env, "audited")
    store = SessionStore(env / "s.sqlite")
    u = store.get_user_by_username("audited")
    sid = store.create_session(f"u:{u['id']}")
    store.add_message(sid, "user", "秘密行程")
    rows = admin_client.get(f"/api/admin/users/{u['id']}/sessions").json()
    assert any(r["session_id"] == sid for r in rows["sessions"])
    detail = admin_client.get(f"/api/admin/sessions/{sid}").json()
    assert any(m["content"] == "秘密行程" for m in detail["messages"])


# ---------- 系统配置 ----------

def test_config_roundtrip_and_whitelist(admin_client):
    data = admin_client.get("/api/admin/config").json()
    assert data["guest_daily_std_limit"] == "3"
    assert data["registration_open"] == "true"
    r = admin_client.put("/api/admin/config",
                         json={"key": "guest_daily_std_limit", "value": "5"})
    assert r.status_code == 200
    assert admin_client.get("/api/admin/config").json()["guest_daily_std_limit"] == "5"
    bad = admin_client.put("/api/admin/config",
                           json={"key": "not_a_key", "value": "1"})
    assert bad.status_code == 422
