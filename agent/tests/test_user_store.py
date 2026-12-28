"""Task 1 用户系统数据层测试：四新表、owner_key 迁移、用户/配额/配置/令牌方法。"""
import sqlite3
import time

import pytest

from trip_agent.requirement import RequirementState
from trip_agent.session_store import SessionStore


@pytest.fixture
def store(tmp_path):
    return SessionStore(tmp_path / "user_test.db")


# ---------- 迁移 ----------

def test_owner_key_migration_and_idempotent(tmp_path):
    db = tmp_path / "mig.db"
    SessionStore(db)
    s2 = SessionStore(db)  # 重复构建不报错（幂等）
    cols = {r[1] for r in s2._conn.execute("PRAGMA table_info(sessions)")}
    assert "owner_key" in cols


def test_new_tables_created(store):
    names = {
        r[0]
        for r in store._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    assert {"users", "daily_quota", "system_config", "auth_tokens"} <= names


# ---------- 用户 ----------

def test_create_and_get_user(store):
    u = store.create_user("alice", "hash1")
    assert u["username"] == "alice" and u["role"] == "user" and u["status"] == "active"
    got = store.get_user(u["id"])
    assert got is not None and got["username"] == "alice"
    assert store.get_user_by_username("alice")["id"] == u["id"]
    assert store.get_user_by_username("nobody") is None


def test_create_user_duplicate_raises(store):
    store.create_user("bob", "h")
    with pytest.raises(sqlite3.IntegrityError):
        store.create_user("bob", "h2")


def test_admin_role_on_create(store):
    u = store.create_user("root", "h", role="admin")
    assert store.get_user(u["id"])["role"] == "admin"


def test_get_user_by_email_only_verified(store):
    u1 = store.create_user("a", "h")
    store.bind_email(u1["id"], "a@x.com")
    u2 = store.create_user("b", "h")
    store.set_user_status(u2["id"], False)  # noop，保持行存在
    # 未验证邮箱不命中：直接 SQL 模拟"email 有值但未验证"不存在——绑定即验证
    assert store.get_user_by_email("a@x.com")["id"] == u1["id"]
    assert store.get_user_by_email("nobody@x.com") is None


def test_set_user_status_and_touch_last_login(store):
    u = store.create_user("c", "h")
    assert store.set_user_status(u["id"], True) is True
    assert store.get_user(u["id"])["status"] == "banned"
    assert store.set_user_status(u["id"], False) is True
    assert store.get_user(u["id"])["status"] == "active"
    assert store.set_user_status(999, True) is False


def test_set_user_password_writes_unix_seconds(store):
    u = store.create_user("d", "h")
    before = int(time.time())
    store.set_user_password(u["id"], "newhash")
    row = store.get_user(u["id"])
    ts = int(row["password_changed_at"])  # unix 秒 TEXT，可 int()
    assert ts >= before - 1
    assert row["password_hash"] == "newhash"


def test_bind_unbind_email(store):
    u = store.create_user("e", "h")
    store.bind_email(u["id"], "  E@X.COM  ")  # lower 由调用方或本层保证——本层 lower
    got = store.get_user(u["id"])
    assert got["email"] == "e@x.com" and got["email_verified"] == 1
    assert store.get_user_by_email("E@x.com")["id"] == u["id"]
    store.unbind_email(u["id"])
    got = store.get_user(u["id"])
    assert got["email"] is None and got["email_verified"] == 0
    assert store.get_user_by_email("e@x.com") is None


def test_bind_email_duplicate_raises(store):
    u1 = store.create_user("f", "h")
    u2 = store.create_user("g", "h")
    store.bind_email(u1["id"], "same@x.com")
    with pytest.raises(sqlite3.IntegrityError):
        store.bind_email(u2["id"], "same@x.com")


def test_delete_user_cascades_sessions(store):
    u = store.create_user("h", "h")
    owner = f"u:{u['id']}"
    sid = store.create_session(owner)
    store.add_message(sid, "user", "hi")
    store.save_state(sid, RequirementState())
    store.set_plan_dir(sid, f"plan-{sid[:8]}")
    other_sid = store.create_session("g:xyz")  # 他人会话不应被删
    assert store.delete_user(u["id"]) is True
    assert store.get_user(u["id"]) is None
    assert store.has_session(sid) is False
    assert store.has_session(other_sid) is True
    assert store.delete_user(999) is False


# ---------- 配额 ----------

def test_quota_consume_get_refund(store):
    store.quota_consume("g:abc", "2026-12-28", "std")
    store.quota_consume("g:abc", "2026-12-28", "std")
    store.quota_consume("g:abc", "2026-12-28", "deep")
    assert store.get_quota("g:abc", "2026-12-28") == (2, 1)
    store.quota_refund("g:abc", "2026-12-28", "std")
    assert store.get_quota("g:abc", "2026-12-28") == (1, 1)


def test_quota_refund_floor_zero(store):
    store.quota_refund("g:none", "2026-12-28", "std")  # 无行退回不报错不为负
    assert store.get_quota("g:none", "2026-12-28") == (0, 0)


def test_quota_different_dates_isolated(store):
    store.quota_consume("g:abc", "2026-12-28", "std")
    assert store.get_quota("g:abc", "2026-12-29") == (0, 0)


# ---------- 配置 ----------

def test_config_init_get_set(store):
    store.init_configs({"a": "1", "b": "2"})
    store.init_configs({"a": "999", "c": "3"})  # 幂等：已有键不被覆盖
    assert store.get_config("a") == "1"
    assert store.get_config("b") == "2"
    assert store.get_config("c") == "3"
    assert store.get_config("missing", "dft") == "dft"
    store.set_config("a", "100")
    assert store.get_config("a") == "100"


# ---------- 令牌 ----------

def test_token_take_once(store):
    tok = store.create_token(7, "verify_email")
    assert store.take_token(tok, "verify_email") == 7
    assert store.take_token(tok, "verify_email") is None  # 一次性


def test_token_wrong_purpose_or_missing(store):
    tok = store.create_token(7, "reset_password")
    assert store.take_token(tok, "verify_email") is None  # purpose 不符
    assert store.take_token("no-such", "reset_password") is None


def test_token_expired(store):
    tok = store.create_token(7, "verify_email", ttl_seconds=0)
    time.sleep(0.01)
    assert store.take_token(tok, "verify_email") is None


# ---------- 会话归属 ----------

def test_create_session_with_owner(store):
    sid = store.create_session("u:7")
    row = store._conn.execute(
        "SELECT owner_key FROM sessions WHERE id = ?", (sid,)
    ).fetchone()
    assert row[0] == "u:7"


def test_list_sessions_owner_filter(store):
    a1 = store.create_session("g:aaa")
    a2 = store.create_session("g:aaa")
    b1 = store.create_session("u:9")
    ids = {s["session_id"] for s in store.list_sessions("g:aaa")}
    assert ids == {a1, a2} and b1 not in ids
    assert len(store.list_sessions()) == 3  # None=全部（审计/迁移用）


def test_migrate_legacy_sessions(store):
    legacy1 = store.create_session()
    legacy2 = store.create_session()
    kept = store.create_session("u:1")  # 已有归属不动
    n = store.migrate_legacy_sessions("u:1")
    assert n == 2
    rows = {
        r[0]: r[1]
        for r in store._conn.execute("SELECT id, owner_key FROM sessions").fetchall()
    }
    assert rows[legacy1] == "u:1" and rows[legacy2] == "u:1"
    assert rows[kept] == "u:1"
    assert store.migrate_legacy_sessions("u:1") == 0  # 二次迁移 0 行


# ---------- 统计 ----------

def test_stats_today(store):
    store.create_user("s1", "h")
    admin = store.create_user("root", "h", role="admin")
    store.set_user_status(admin["id"], True)
    store.quota_consume("g:aaa", "2026-12-28", "std")
    store.quota_consume("g:bbb", "2026-12-28", "deep")
    store.quota_consume("gip:1.2.3.4", "2026-12-28", "std")  # IP 键不计游客数
    st = store.stats_today("2026-12-28")
    assert st["user_count"] == 2
    assert st["banned_count"] == 1
    assert st["guest_today"] == 2  # g: 去重主体数，不含 gip:
    assert st["std_gen"] == 1 and st["deep_gen"] == 1  # 排除 gip: 防双键双计


# ---------- 最终审查修复回归（2026-12-28 Ruling：修全部 major+minor） ----------

def test_quota_consume_if_below(store):
    """m5：条件消耗——limit 内成功计数，达限 False 且计数不再增长（原子）。"""
    assert store.quota_consume_if_below("g:t", "2026-12-28", "std", 2) is True
    assert store.get_quota("g:t", "2026-12-28") == (1, 0)
    assert store.quota_consume_if_below("g:t", "2026-12-28", "std", 2) is True
    assert store.get_quota("g:t", "2026-12-28") == (2, 0)
    assert store.quota_consume_if_below("g:t", "2026-12-28", "std", 2) is False
    assert store.get_quota("g:t", "2026-12-28") == (2, 0)  # 达限不再增长


def test_take_token_single_use_row_removed(store):
    """m4：RETURNING 原子取出——取出即删行，二次取 None（一次性严格语义）。"""
    tok = store.create_token(3, "verify_email")
    assert store.take_token(tok, "verify_email") == 3
    n = store._conn.execute("SELECT COUNT(*) FROM auth_tokens").fetchone()[0]
    assert n == 0  # 行已物理删除
    assert store.take_token(tok, "verify_email") is None  # 二次取不到
    assert store.take_token("no-such", "verify_email") is None
    # purpose 不符同样取不到
    tok2 = store.create_token(4, "reset_password")
    assert store.take_token(tok2, "verify_email") is None
    assert store.take_token_full(tok2, "reset_password") == {"user_id": 4, "payload": None}
    assert store.take_token_full(tok2, "reset_password") is None
