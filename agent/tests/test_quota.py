"""Task 3 quota 模块测试：双键限额、IPv6 /64 归一、IP 头回退、邮箱加成。"""
import pytest
from starlette.requests import Request

from trip_agent import quota
from trip_agent.quota import QuotaExceeded
from trip_agent.session_store import SessionStore

D1, D2 = "2026-12-28", "2026-12-29"


@pytest.fixture
def store(tmp_path):
    s = SessionStore(tmp_path / "quota_test.db")
    s.init_configs({
        "guest_daily_std_limit": "3",
        "guest_daily_ip_limit": "15",
        "user_daily_std_limit": "3",
        "user_daily_deep_limit": "3",
        "user_daily_deep_limit_email_bonus": "1",
    })
    return s


def _req(headers=None, client=("9.9.9.9", 1234)) -> Request:
    scope = {
        "type": "http", "method": "POST", "path": "/", "query_string": b"",
        "headers": [
            (k.lower().encode(), v.encode()) for k, v in (headers or {}).items()
        ],
        "client": client,
    }
    return Request(scope)


# ---------- IP 提取与归一 ----------

def test_client_ip_prefers_cf_connecting_ip():
    r = _req({"cf-connecting-ip": "1.1.1.1", "x-forwarded-for": "2.2.2.2, 3.3.3.3"})
    assert quota.client_ip(r) == "1.1.1.1"


def test_client_ip_xff_first_hop_only():
    r = _req({"x-forwarded-for": "2.2.2.2, 3.3.3.3"})
    assert quota.client_ip(r) == "2.2.2.2"  # 多级伪造只取首段


def test_client_ip_falls_back_to_client_host():
    assert quota.client_ip(_req()) == "9.9.9.9"
    assert quota.client_ip(_req(client=None)) == "unknown"


def test_ipv6_same_slash64_shares_quota(store):
    k1 = quota.ip_subject_key("2001:db8:a::1")
    k2 = quota.ip_subject_key("2001:db8:a::ffff")
    k3 = quota.ip_subject_key("2001:db8:b::1")
    assert k1 == k2 and k1 != k3
    # 同 /64 内换地址（::dead）共享同一计数：经 check 消费后归一键计数增加
    quota.check_generation_quota(
        store, role="guest", guest_id="g1", ip="2001:db8:a::dead",
        email_verified=False, mode="std", date=D1,
    )
    assert store.get_quota(k1, D1)[0] == 1  # ::dead 归一到与 ::1 相同的键
    assert store.get_quota("g:g1", D1)[0] == 1


def test_ipv4_subject_key_plain():
    assert quota.ip_subject_key("5.6.7.8") == "gip:5.6.7.8"
    assert quota.ip_subject_key("not-an-ip") == "gip:not-an-ip"


# ---------- 游客双键 ----------

def test_guest_fourth_std_rejected(store):
    for _ in range(3):
        quota.check_generation_quota(
            store, role="guest", guest_id="gx", ip="5.6.7.8",
            email_verified=False, mode="std", date=D1,
        )
    with pytest.raises(QuotaExceeded) as ei:
        quota.check_generation_quota(
            store, role="guest", guest_id="gx", ip="5.6.7.8",
            email_verified=False, mode="std", date=D1,
        )
    assert ei.value.limit == 3 and ei.value.used >= 3


def test_new_guest_id_same_ip_still_limited_at_ip_layer(store):
    for i in range(15):
        quota.check_generation_quota(
            store, role="guest", guest_id=f"rot{i}", ip="5.6.7.8",
            email_verified=False, mode="std", date=D1,
        )
    with pytest.raises(QuotaExceeded) as ei:
        quota.check_generation_quota(
            store, role="guest", guest_id="rot15", ip="5.6.7.8",
            email_verified=False, mode="std", date=D1,
        )
    assert ei.value.used >= 15


def test_guest_both_keys_consumed_on_success(store):
    quota.check_generation_quota(
        store, role="guest", guest_id="gx", ip="5.6.7.8",
        email_verified=False, mode="std", date=D1,
    )
    assert store.get_quota("g:gx", D1) == (1, 0)
    assert store.get_quota("gip:5.6.7.8", D1) == (1, 0)


def test_guest_next_day_resets(store):
    for _ in range(3):
        quota.check_generation_quota(
            store, role="guest", guest_id="gx", ip="5.6.7.8",
            email_verified=False, mode="std", date=D1,
        )
    quota.check_generation_quota(  # 次日重置
        store, role="guest", guest_id="gx", ip="5.6.7.8",
        email_verified=False, mode="std", date=D2,
    )
    assert store.get_quota("g:gx", D2) == (1, 0)


def test_guest_limit_config_change_takes_effect(store):
    store.set_config("guest_daily_std_limit", "1")
    quota.check_generation_quota(
        store, role="guest", guest_id="gx", ip="5.6.7.8",
        email_verified=False, mode="std", date=D1,
    )
    with pytest.raises(QuotaExceeded):
        quota.check_generation_quota(
            store, role="guest", guest_id="gx", ip="5.6.7.8",
            email_verified=False, mode="std", date=D1,
        )


def test_guest_full_g_key_leaves_ip_key_uncharged(store):
    """m5（最终审查）：g 键已满 → 429 且 ip 键不留半扣（原子条件消耗，
    原先读-判-写两键分开扣，ip 键可能在 g 键满时多扣一次）。"""
    # 直接把 g:gx 打满（3 次）
    for _ in range(3):
        quota.check_generation_quota(
            store, role="guest", guest_id="gx", ip="5.6.7.8",
            email_verified=False, mode="std", date=D1,
        )
    with pytest.raises(QuotaExceeded):
        quota.check_generation_quota(
            store, role="guest", guest_id="gx", ip="5.6.7.8",
            email_verified=False, mode="std", date=D1,
        )
    # 前 3 轮双键同耗各 3 次；超限那一轮（g 键先判满）ip 键不再多扣、也不留半扣
    assert store.get_quota("g:gx", D1) == (3, 0)
    assert store.get_quota("gip:5.6.7.8", D1) == (3, 0)


# ---------- 用户 ----------

def test_user_std_three_then_rejected(store):
    for _ in range(3):
        quota.check_generation_quota(
            store, role="user", user_id=7, guest_id=None, ip=None,
            email_verified=False, mode="std", date=D1,
        )
    with pytest.raises(QuotaExceeded):
        quota.check_generation_quota(
            store, role="user", user_id=7, guest_id=None, ip=None,
            email_verified=False, mode="std", date=D1,
        )
    assert store.get_quota("u:7", D1) == (3, 0)


def test_user_deep_three_no_email(store):
    for _ in range(3):
        quota.check_generation_quota(
            store, role="user", user_id=7, guest_id=None, ip=None,
            email_verified=False, mode="deep", date=D1,
        )
    with pytest.raises(QuotaExceeded):
        quota.check_generation_quota(
            store, role="user", user_id=7, guest_id=None, ip=None,
            email_verified=False, mode="deep", date=D1,
        )


def test_user_deep_four_with_verified_email(store):
    for _ in range(4):  # 3 基础 + 1 邮箱加成
        quota.check_generation_quota(
            store, role="user", user_id=7, guest_id=None, ip=None,
            email_verified=True, mode="deep", date=D1,
        )
    with pytest.raises(QuotaExceeded):
        quota.check_generation_quota(
            store, role="user", user_id=7, guest_id=None, ip=None,
            email_verified=True, mode="deep", date=D1,
        )
    assert store.get_quota("u:7", D1) == (0, 4)


def test_admin_unlimited_and_not_counted(store):
    for _ in range(10):
        r = quota.check_generation_quota(
            store, role="admin", user_id=1, guest_id=None, ip=None,
            email_verified=False, mode="deep", date=D1,
        )
        assert r["subjects"] == []
    assert store.get_quota("u:1", D1) == (0, 0)


def test_refund_allows_regeneration(store):
    r = quota.check_generation_quota(
        store, role="user", user_id=7, guest_id=None, ip=None,
        email_verified=False, mode="std", date=D1,
    )
    store.quota_consume("u:7", D1, "std")  # 凑满 3
    store.quota_consume("u:7", D1, "std")
    with pytest.raises(QuotaExceeded):
        quota.check_generation_quota(
            store, role="user", user_id=7, guest_id=None, ip=None,
            email_verified=False, mode="std", date=D1,
        )
    quota.refund_generation_quota(store, r["subjects"], r["date"], "std")
    quota.check_generation_quota(  # 退回后可用
        store, role="user", user_id=7, guest_id=None, ip=None,
        email_verified=False, mode="std", date=D1,
    )
    assert store.get_quota("u:7", D1) == (3, 0)


def test_deep_limit_for(store):
    assert quota.deep_limit_for("admin", False, store) is None
    assert quota.deep_limit_for("user", False, store) == 3
    assert quota.deep_limit_for("user", True, store) == 4
