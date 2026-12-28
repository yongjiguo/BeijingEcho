"""Task 5 邮箱绑定/验证/找回流程测试（FakeMailSender 捕获，不发真信）。"""
import pytest

from trip_agent import auth
from trip_agent.session_store import SessionStore


class FakeMailSender:
    def __init__(self):
        self.sent = []

    def send(self, to: str, subject: str, html: str) -> None:
        self.sent.append({"to": to, "subject": subject, "html": html})


@pytest.fixture
def store(tmp_path):
    return SessionStore(tmp_path / "email_flow.db")


@pytest.fixture
def sender():
    return FakeMailSender()


def _extract_token(html: str) -> str:
    assert "token=" in html
    return html.split("token=")[1].split('"')[0].split("'")[0]


# ---------- 绑定 → 验证 ----------

def test_bind_verify_full_flow(store, sender):
    u = store.create_user("alice", "h")
    auth.request_email_bind(store, sender, u["id"], "Alice@X.com", "https://t.example")
    mail = sender.sent[0]
    assert mail["to"] == "alice@x.com"  # 归一后地址
    assert "verify-email?token=" in mail["html"]
    token = _extract_token(mail["html"])
    uid = auth.verify_email_token(store, token)
    assert uid == u["id"]
    got = store.get_user(u["id"])
    assert got["email"] == "alice@x.com" and got["email_verified"] == 1


def test_verify_token_is_single_use(store, sender):
    u = store.create_user("bob", "h")
    auth.request_email_bind(store, sender, u["id"], "b@x.com", "https://t.example")
    token = _extract_token(sender.sent[0]["html"])
    assert auth.verify_email_token(store, token) == u["id"]
    with pytest.raises(auth.InvalidToken):
        auth.verify_email_token(store, token)  # 一次性


def test_verify_bad_token_raises(store):
    with pytest.raises(auth.InvalidToken):
        auth.verify_email_token(store, "no-such-token")


def test_expired_bind_token_rejected(store, sender):
    u = store.create_user("carol", "h")
    # 手工造过期 token：payload 列承载邮箱
    tok = store.create_token(u["id"], "verify_email", ttl_seconds=0, payload="c@x.com")
    with pytest.raises(auth.InvalidToken):
        auth.verify_email_token(store, tok)


def test_bind_to_taken_email_rejected_immediately(store, sender):
    u1 = store.create_user("d1", "h")
    u2 = store.create_user("d2", "h")
    store.bind_email(u1["id"], "taken@x.com")  # u1 已验证占用
    with pytest.raises(auth.EmailTaken):
        auth.request_email_bind(store, sender, u2["id"], "taken@x.com", "https://t.example")
    assert sender.sent == []  # 占用时连邮件都不发


def test_concurrent_bind_same_email_second_verify_fails(store, sender):
    """两账号各持同邮箱 token：先验证成功，后验证撞 UNIQUE → EmailTaken。"""
    u1 = store.create_user("e1", "h")
    u2 = store.create_user("e2", "h")
    auth.request_email_bind(store, sender, u1["id"], "race@x.com", "https://t.example")
    auth.request_email_bind(store, sender, u2["id"], "race@x.com", "https://t.example")
    t1 = _extract_token(sender.sent[0]["html"])
    t2 = _extract_token(sender.sent[1]["html"])
    assert auth.verify_email_token(store, t1) == u1["id"]
    with pytest.raises(auth.EmailTaken):
        auth.verify_email_token(store, t2)


def test_rebind_overwrites_old_email(store, sender):
    u = store.create_user("f", "h")
    auth.request_email_bind(store, sender, u["id"], "old@x.com", "https://t.example")
    auth.verify_email_token(store, _extract_token(sender.sent[0]["html"]))
    auth.request_email_bind(store, sender, u["id"], "new@x.com", "https://t.example")
    auth.verify_email_token(store, _extract_token(sender.sent[1]["html"]))
    got = store.get_user(u["id"])
    assert got["email"] == "new@x.com"
    assert store.get_user_by_email("old@x.com") is None


def test_unbind(store, sender):
    u = store.create_user("g", "h")
    auth.request_email_bind(store, sender, u["id"], "g@x.com", "https://t.example")
    auth.verify_email_token(store, _extract_token(sender.sent[0]["html"]))
    auth.unbind_email_account(store, u["id"])
    assert store.get_user(u["id"])["email"] is None
    assert store.get_user_by_email("g@x.com") is None


def test_email_case_insensitive_occupancy(store, sender):
    u1 = store.create_user("h1", "h")
    store.bind_email(u1["id"], "Abc@X.com")
    u2 = store.create_user("h2", "h")
    with pytest.raises(auth.EmailTaken):
        auth.request_email_bind(store, sender, u2["id"], "abc@x.com", "https://t.example")


def test_bind_without_mail_sender_raises(store):
    u = store.create_user("i", "h")
    with pytest.raises(RuntimeError, match="MAIL_NOT_CONFIGURED"):
        auth.request_email_bind(store, None, u["id"], "i@x.com", "https://t.example")


# ---------- 忘记密码 / 重置 ----------

def test_forgot_password_sends_to_verified_email(store, sender):
    u = store.create_user("j", "h")
    auth.request_email_bind(store, sender, u["id"], "j@x.com", "https://t.example")
    auth.verify_email_token(store, _extract_token(sender.sent[0]["html"]))
    sender.sent.clear()
    auth.request_password_reset(store, sender, "j@x.com", "https://t.example")
    assert len(sender.sent) == 1
    assert "reset-password?token=" in sender.sent[0]["html"]


def test_forgot_password_unknown_email_silent(store, sender):
    auth.request_password_reset(store, sender, "ghost@x.com", "https://t.example")
    assert sender.sent == []  # 防枚举：不发信、不报错


def test_forgot_password_without_sender_raises(store):
    with pytest.raises(RuntimeError, match="MAIL_NOT_CONFIGURED"):
        auth.request_password_reset(store, None, "x@x.com", "https://t.example")


def test_reset_password_kicks_old_sessions(store, sender):
    u = store.create_user("k", "h")
    auth.request_email_bind(store, sender, u["id"], "k@x.com", "https://t.example")
    auth.verify_email_token(store, _extract_token(sender.sent[0]["html"]))
    secret = b"test-secret"
    old_tok = auth.make_auth_token(u["id"], "user", secret)
    auth.request_password_reset(store, sender, "k@x.com", "https://t.example")
    tok = _extract_token(sender.sent[-1]["html"])
    import time
    time.sleep(1.1)  # 保证 password_changed_at（秒级）晚于 old_tok 的 iat
    uid = auth.reset_password(store, tok, "newpassword8")
    assert uid == u["id"]
    assert auth.verify_password("newpassword8", store.get_user(u["id"])["password_hash"])
    assert auth.auth_ok(old_tok, secret, store) is None  # 旧会话被踢


def test_reset_password_bad_token_or_weak_pw(store, sender):
    with pytest.raises(auth.InvalidToken):
        auth.reset_password(store, "bad", "newpassword8")
    store.create_user("l", "h")
    store.set_user_password(store.get_user_by_username("l")["id"], "x")
    uid = store.get_user_by_username("l")["id"]
    tok = store.create_token(uid, "reset_password")
    with pytest.raises(ValueError):
        auth.reset_password(store, tok, "short")  # <8 位
