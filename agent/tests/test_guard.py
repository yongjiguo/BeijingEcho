"""Task 6 测试：auth_guard 四级路由、auth 路由、启动迁移、登录页双 Tab。"""
import re
import time

import pytest
from fastapi.testclient import TestClient

from trip_agent import auth
from trip_agent.api import create_app
from trip_agent.session_store import SessionStore


def _app(tmp_path, **env):
    return create_app(db_path=tmp_path / "s.sqlite", runs_dir=tmp_path / "runs",
                      kb_path=tmp_path / "kb.sqlite")


@pytest.fixture
def client(tmp_path, monkeypatch):
    for k in ("TRIP_AGENT_PASSPHRASE", "TRIP_AGENT_ADMIN_PASSWORD",
              "TRIP_AGENT_ADMIN_USER", "TRIP_AGENT_COOKIE_SECRET"):
        monkeypatch.delenv(k, raising=False)
    return TestClient(_app(tmp_path))


def _register(client, username="alice", password="password8"):
    return client.post("/api/auth/register",
                       json={"username": username, "password": password})


def _login(client, account, password="password8"):
    return client.post("/api/auth/login", json={"account": account, "password": password})


# ---------- guard 基础 ----------

def test_anonymous_page_gets_guest_cookie(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "trip_agent_guest" in r.headers.get("set-cookie", "")


def test_guest_reaches_chat_endpoint(client):
    """无 cookie POST /api/chat（恶意 sid → 端点 400）证明 guard 放行游客。"""
    r = client.post("/api/chat", json={"session_id": "../..", "message": "hi"})
    assert r.status_code == 400  # 非 401：游客已进端点逻辑


def test_share_link_requires_login(client):
    r = client.post("/api/share-link", json={"dir": "plan-abc"})
    assert r.status_code == 401


def test_user_blocked_from_admin_and_kb(client):
    assert _register(client).status_code == 201
    assert client.get("/api/admin/users").status_code == 403
    assert client.get("/api/kb/overview").status_code == 403


def test_admin_reaches_kb(client, tmp_path, monkeypatch):
    monkeypatch.setenv("TRIP_AGENT_ADMIN_PASSWORD", "adminpw8")
    c = TestClient(_app(tmp_path))
    r = _login(c, "admin", "adminpw8")
    assert r.status_code == 200
    assert c.get("/api/kb/overview").status_code == 200


def test_old_login_endpoint_removed(client):
    assert client.post("/api/login", json={"passphrase": "x"}).status_code == 404


def test_legacy_two_part_cookie_rejected(client):
    import hashlib, hmac as hmac_mod
    secret = auth.cookie_secret()
    exp = str(int(time.time()) + 3600)
    sig = hmac_mod.new(secret, exp.encode(), hashlib.sha256).hexdigest()
    client.cookies.set("trip_agent_auth", f"{exp}.{sig}")
    r = client.get("/api/sessions")
    assert r.status_code == 401  # 旧格式不再被认


def test_banned_user_kicked(client, tmp_path):
    assert _register(client).status_code == 201
    store = SessionStore(tmp_path / "s.sqlite")
    u = store.get_user_by_username("alice")
    store.set_user_status(u["id"], True)  # 绕过 API 直接封禁
    r = client.get("/api/auth/me")
    assert r.status_code == 403
    assert "trip_agent_auth=" in r.headers.get("set-cookie", "")  # cookie 被清


# ---------- 启动迁移 ----------

def test_legacy_passphrase_becomes_admin(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIP_AGENT_PASSPHRASE", "oldpw123")
    c = TestClient(_app(tmp_path))
    store = SessionStore(tmp_path / "s.sqlite")
    admin = store.get_user_by_username("admin")
    assert admin is not None and admin["role"] == "admin"
    assert auth.verify_password("oldpw123", admin["password_hash"])
    assert c.post("/api/auth/login",
                  json={"account": "admin", "password": "oldpw123"}).status_code == 200


def test_explicit_admin_env_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIP_AGENT_ADMIN_PASSWORD", "newpw8xyz")
    monkeypatch.setenv("TRIP_AGENT_ADMIN_USER", "boss")
    TestClient(_app(tmp_path))
    store = SessionStore(tmp_path / "s.sqlite")
    admin = store.get_user_by_username("boss")
    assert admin is not None and admin["role"] == "admin"
    assert auth.verify_password("newpw8xyz", admin["password_hash"])


def test_legacy_sessions_assigned_to_admin(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIP_AGENT_ADMIN_PASSWORD", "adminpw8")
    db = tmp_path / "s.sqlite"
    SessionStore(db).create_session()  # 存量无归属会话
    TestClient(_app(tmp_path))
    store = SessionStore(db)
    admin = store.get_user_by_username("admin")
    assert store.list_sessions()[0]["session_id"]
    rows = {r["session_id"] for r in store.list_sessions()}
    owner = {r[0] for r in store._conn.execute(
        "SELECT owner_key FROM sessions").fetchall()}
    assert owner == {f"u:{admin['id']}"}


def test_no_env_no_admin(tmp_path, monkeypatch):
    TestClient(_app(tmp_path))
    assert SessionStore(tmp_path / "s.sqlite").get_user_by_username("admin") is None


def test_configs_seeded(client):
    from trip_agent.session_store import SessionStore  # noqa
    # 经任意端点触发后，配置可读（create_app 启动序写入）
    client.get("/")
    # 通过 me 端点间接校验（限额数字来自配置）
    r = client.get("/api/auth/me")
    assert r.json()["quota"]["std_limit"] == 3


# ---------- 注册 / 登录 / me ----------

def test_register_login_me_flow(client):
    assert _register(client).status_code == 201
    me = client.get("/api/auth/me").json()
    assert me["role"] == "user" and me["username"] == "alice"
    assert client.post("/api/auth/logout").status_code == 204
    assert client.get("/api/auth/me").json()["role"] == "guest"
    assert _login(client, "alice").status_code == 200
    assert client.get("/api/auth/me").json()["role"] == "user"


def test_register_duplicate_username_409(client):
    assert _register(client).status_code == 201
    assert _register(client).status_code == 409


def test_register_bad_username_or_password_422(client):
    assert _register(client, username="ab").status_code == 422
    assert _register(client, password="short").status_code == 422


def test_login_wrong_password_401_unified_message(client):
    _register(client)
    r = _login(client, "alice", "wrongpassword")
    assert r.status_code == 401
    assert r.json()["detail"] == "用户名或密码错误"
    r2 = _login(client, "ghost", "whatever123")  # 不存在用户同样文案
    assert r2.json()["detail"] == "用户名或密码错误"


def test_login_with_verified_email(client, tmp_path):
    _register(client, username="mailuser")
    store = SessionStore(tmp_path / "s.sqlite")
    u = store.get_user_by_username("mailuser")
    store.bind_email(u["id"], "mailuser@x.com")  # 模拟验证完成
    assert _login(client, "MAILUSER@X.COM").status_code == 200  # 大小写不敏感
    assert client.get("/api/auth/me").json()["role"] == "user"


def test_me_quota_deep_limit_with_verified_email(client, tmp_path):
    _register(client, username="qmaster")
    store = SessionStore(tmp_path / "s.sqlite")
    store.bind_email(store.get_user_by_username("qmaster")["id"], "qm@x.com")
    me = client.get("/api/auth/me").json()
    assert me["quota"]["deep_limit"] == 4 and me["email_verified"] is True


def test_registration_closed(client, tmp_path, monkeypatch):
    c = TestClient(_app(tmp_path))
    SessionStore(tmp_path / "s.sqlite").set_config("registration_open", "false")
    assert _register(c).status_code == 403


# ---------- 游客数据继承 ----------

def test_register_inherits_guest_sessions(client, tmp_path):
    # 1) 匿名访问拿 guest cookie
    r0 = client.get("/")
    assert r0.status_code == 200
    # 2) 用该 guest cookie 预置一个会话（模拟试用数据）
    set_cookie = r0.headers["set-cookie"]
    guest_tok = re.search(r"trip_agent_guest=([^;]+)", set_cookie).group(1)
    secret = auth.cookie_secret()
    guest_id = auth.parse_guest_token(guest_tok, secret)["guest_id"]
    store = SessionStore(tmp_path / "s.sqlite")
    sid = store.create_session(f"g:{guest_id}")
    # 3) 注册（同一 guest cookie 随请求发送）
    assert _register(client).status_code == 201
    # 4) 会话归属变为 u:<id>
    owner = store._conn.execute(
        "SELECT owner_key FROM sessions WHERE id = ?", (sid,)
    ).fetchone()[0]
    u = store.get_user_by_username("alice")
    assert owner == f"u:{u['id']}"


# ---------- 页面 ----------

def test_verify_email_page_flow(client, tmp_path):
    store = SessionStore(tmp_path / "s.sqlite")
    u = store.create_user("vx", "h")
    tok = store.create_token(u["id"], "verify_email", payload="vx@x.com")
    r = client.get(f"/verify-email?token={tok}")
    assert r.status_code == 200 and "成功" in r.text
    assert store.get_user(u["id"])["email_verified"] == 1
    r2 = client.get("/verify-email?token=badtoken")
    assert r2.status_code == 200 and ("无效" in r2.text or "失败" in r2.text)


def test_reset_password_page_renders(client):
    r = client.get("/reset-password?token=whatever")
    assert r.status_code == 200 and "reset-password" in r.text


def test_login_page_has_register_tab(client):
    r = client.get("/login")
    assert r.status_code == 200
    assert "/api/auth/register" in r.text and "/api/auth/login" in r.text


# ---------- 最终审查修复回归（2026-12-28 Ruling：修全部 major+minor） ----------

def test_email_bind_taken_409_and_bad_format_422(client, tmp_path, monkeypatch):
    """M5：绑定已占用邮箱 → 409、格式非法 → 422（原先两者均 500）。"""
    class FakeSender:
        def send(self, to, subject, html):
            pass
    import trip_agent.mail as mail_mod
    monkeypatch.setattr(mail_mod, "get_mail_sender", lambda: FakeSender())
    _register(client, username="bindu1")
    SessionStore(tmp_path / "s.sqlite").bind_email(
        SessionStore(tmp_path / "s.sqlite").get_user_by_username("bindu1")["id"],
        "taken@x.com")
    # 另一账号绑同邮箱 → 409
    c2 = TestClient(_app(tmp_path))
    _register(c2, username="bindu2")
    assert c2.post("/api/auth/email", json={"email": "taken@x.com"}).status_code == 409
    assert c2.post("/api/auth/email", json={"email": "not-an-email"}).status_code == 422


def test_forgot_link_uses_request_host(client, tmp_path, monkeypatch):
    """m2：未配 TRIP_AGENT_BASE_URL 时重置链接用请求 Host 兜底（原硬编码
    localhost 在生产环境会发出打不开的链接）。"""
    class FakeSender:
        def __init__(self):
            self.htmls = []
        def send(self, to, subject, html):
            self.htmls.append(html)
    fake = FakeSender()
    import trip_agent.mail as mail_mod
    monkeypatch.setattr(mail_mod, "get_mail_sender", lambda: fake)
    monkeypatch.delenv("TRIP_AGENT_BASE_URL", raising=False)
    _register(client, username="fpuser")
    store = SessionStore(tmp_path / "s.sqlite")
    store.bind_email(store.get_user_by_username("fpuser")["id"], "fp@x.com")
    assert client.post("/api/auth/forgot-password",
                       json={"email": "fp@x.com"}).status_code == 200
    assert fake.htmls and "http://testserver/reset-password?token=" in fake.htmls[0]


def test_assets_requests_no_guest_cookie(client):
    """m6：/assets/ 静态请求不再反复签发游客 cookie（原先每个资源各发一个
    互相覆盖，g: 配额键首屏随机漂移）。"""
    r = client.get("/assets/no-such.js")
    cookies = "; ".join(r.headers.get_list("set-cookie")) if hasattr(r.headers, "get_list") \
        else (r.headers.get("set-cookie") or "")
    assert "trip_agent_guest=" not in cookies


def test_migration_runs_without_env_when_admin_exists(tmp_path, monkeypatch):
    """启动迁移短路修复：env 未配置但库里已有 admin → create_app 仍执行
    migrate_legacy_sessions（原先被 _ensure_admin 返回 None 短路，NULL 会话
    永远悬空——本机 2026-12-28 真实踩中：重置过 admin 密码后重启迁移失效）。"""
    for k in ("TRIP_AGENT_PASSPHRASE", "TRIP_AGENT_ADMIN_PASSWORD",
              "TRIP_AGENT_ADMIN_USER", "TRIP_AGENT_COOKIE_SECRET"):
        monkeypatch.delenv(k, raising=False)
    store = SessionStore(tmp_path / "s.sqlite")
    store.create_user("admin", "h", role="admin")     # 库里已有 admin（非 env 创建）
    orphan = store.create_session()                    # 无主会话
    client = TestClient(_app(tmp_path))                # create_app 触发启动迁移
    owner = store._conn.execute(
        "SELECT owner_key FROM sessions WHERE id = ?", (orphan,)).fetchone()[0]
    assert owner == "u:1", owner
