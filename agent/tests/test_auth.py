"""Task 2 auth 模块测试：bcrypt、HMAC 双 cookie、iat 校验、格式校验。"""
import time

import pytest

from trip_agent import auth
from trip_agent.session_store import SessionStore

SECRET = b"test-secret"


@pytest.fixture
def store(tmp_path):
    return SessionStore(tmp_path / "auth_test.db")


# ---------- 密码 ----------

def test_hash_and_verify_roundtrip():
    h = auth.hash_password("s3cretpw")
    assert h != "s3cretpw"
    assert auth.verify_password("s3cretpw", h) is True
    assert auth.verify_password("wrongpw", h) is False


def test_hash_salts_each_call():
    assert auth.hash_password("same") != auth.hash_password("same")


def test_dummy_hash_available():
    assert auth.verify_password("anything", auth._DUMMY_HASH) is False


# ---------- auth cookie ----------

def test_auth_token_roundtrip():
    tok = auth.make_auth_token(7, "admin", SECRET)
    parsed = auth.parse_auth_token(tok, SECRET)
    assert parsed == {"uid": 7, "role": "admin"}


def test_auth_token_tamper_rejected():
    tok = auth.make_auth_token(7, "user", SECRET)
    assert auth.parse_auth_token(tok + "x", SECRET) is None
    parts = tok.split(".")
    parts[2] = "999"  # 改 uid
    assert auth.parse_auth_token(".".join(parts), SECRET) is None
    parts[3] = "admin"  # 提权 role
    assert auth.parse_auth_token(".".join(parts), SECRET) is None


def test_auth_token_wrong_secret_rejected():
    tok = auth.make_auth_token(7, "user", SECRET)
    assert auth.parse_auth_token(tok, b"other-secret") is None


def test_auth_token_expired():
    tok = auth.make_auth_token(7, "user", SECRET, ttl=0)
    time.sleep(0.01)
    assert auth.parse_auth_token(tok, SECRET) is None


def test_parse_auth_token_garbage_or_none():
    assert auth.parse_auth_token(None, SECRET) is None
    assert auth.parse_auth_token("", SECRET) is None
    assert auth.parse_auth_token("a.b", SECRET) is None
    assert auth.parse_auth_token("1.2.3", SECRET) is None  # 旧格式两段/三段式拒绝


# ---------- guest cookie ----------

def test_guest_token_roundtrip():
    tok = auth.make_guest_token("abc123", SECRET)
    assert auth.parse_guest_token(tok, SECRET) == {"guest_id": "abc123"}
    assert auth.parse_guest_token(tok + "x", SECRET) is None
    assert auth.parse_guest_token(tok, b"other") is None


# ---------- 格式校验 ----------

@pytest.mark.parametrize("name,ok", [
    ("abc", True), ("a" * 32, True), ("ab", False), ("a" * 33, False),
    ("a b", False), ("a-b", False), ("", False), ("a.b", False), ("中文名", False),
])
def test_valid_username(name, ok):
    assert auth.valid_username(name) is ok


@pytest.mark.parametrize("pw,ok", [
    ("12345678", True), ("a" * 8, True), ("a" * 7, False), ("", False),
])
def test_valid_password(pw, ok):
    assert auth.valid_password(pw) is ok


def test_norm_email():
    assert auth.norm_email("  Abc@X.COM ") == "abc@x.com"


def test_valid_email():
    assert auth.valid_email("a@b.c") is True
    assert auth.valid_email("no-at-sign") is False
    assert auth.valid_email("@x.com") is False


# ---------- auth_ok（封禁 + iat 踢会话） ----------

def _mk_cookie(store_uid, secret=SECRET):
    return auth.make_auth_token(store_uid, "user", secret)


def test_auth_ok_active_user(store):
    u = store.create_user("alice", "h")
    tok = _mk_cookie(u["id"])
    assert auth.auth_ok(tok, SECRET, store) == {"uid": u["id"], "role": "user"}


def test_auth_ok_none_for_garbage(store):
    assert auth.auth_ok(None, SECRET, store) is None


def test_auth_ok_banned_user_rejected(store):
    u = store.create_user("bob", "h")
    tok = _mk_cookie(u["id"])
    store.set_user_status(u["id"], True)
    assert auth.auth_ok(tok, SECRET, store) is None


def test_auth_ok_password_changed_after_iat_kicks_session(store):
    u = store.create_user("carol", "h")
    old_tok = _mk_cookie(u["id"])
    time.sleep(1.1)  # 确保重置时间戳（秒级）晚于 cookie iat
    store.set_user_password(u["id"], "newhash")
    assert auth.auth_ok(old_tok, SECRET, store) is None  # 旧会话被踢


def test_auth_ok_equal_iat_passes(store):
    """password_changed_at == iat 视为有效（>= 含等于）：重置瞬间新登录不被误踢。"""
    u = store.create_user("dave", "h")
    ts = str(int(time.time()))
    store._conn.execute(
        "UPDATE users SET password_changed_at = ? WHERE id = ?", (ts, u["id"])
    )
    store._conn.commit()
    tok = auth.make_auth_token(u["id"], "user", SECRET)  # iat = 当前秒
    assert auth.auth_ok(tok, SECRET, store) is not None


def test_auth_ok_password_changed_before_iat_passes(store):
    u = store.create_user("erin", "h")
    store.set_user_password(u["id"], "h2")  # 先重置
    time.sleep(1.1)
    tok = _mk_cookie(u["id"])  # 后签发的新 cookie
    assert auth.auth_ok(tok, SECRET, store) is not None


def test_password_changed_at_stored_as_unix_text(store):
    u = store.create_user("frank", "h")
    store.set_user_password(u["id"], "h3")
    assert u is not None
    assert int(store.get_user(u["id"])["password_changed_at"]) > 0
