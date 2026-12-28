"""trip_agent.quota — 每日生成配额（游客双键防刷 / 用户标准+深度 / 管理员不限）。

游客：g:{guest_id}（体验层，默认 3）+ gip:{ip}（防刷层，默认 15，IPv6 按 /64 聚合）
双键任一不足即 429，文案不暴露计数维度；两键同时消耗（退回时双双退回）。
用户：u:{uid}，std/deep 分列计数；深度限额含已验证邮箱加成。
IP 提取顺序：CF-Connecting-IP → X-Forwarded-For 首段 → request.client.host。
"""
from __future__ import annotations

import ipaddress
from datetime import datetime
from zoneinfo import ZoneInfo

_TZ_SH = ZoneInfo("Asia/Shanghai")
_MSG_GUEST = "今日免费额度已用完，明天再来，或注册解锁深度模式与永久保存"
_MSG_USER = "今日额度已用完，明天再来"


class QuotaExceeded(Exception):
    def __init__(self, detail: str, used: int, limit: int):
        super().__init__(detail)
        self.detail = detail
        self.used = used
        self.limit = limit


def _today() -> str:
    return datetime.now(_TZ_SH).strftime("%Y-%m-%d")


def _int_config(store, key: str, default: int) -> int:
    try:
        return int(store.get_config(key, str(default)) or default)
    except (TypeError, ValueError):
        return default


def client_ip(request) -> str:
    """真实 IP：CF-Connecting-IP → X-Forwarded-For 首段 → request.client.host。"""
    cip = request.headers.get("cf-connecting-ip")
    if cip:
        return cip.strip()
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    client = getattr(request, "client", None)
    return client.host if client is not None else "unknown"


def ip_subject_key(ip: str) -> str:
    """IP → 防刷主体键；IPv6 按 /64 前缀聚合（单设备可在段内换海量地址）。"""
    try:
        addr = ipaddress.ip_address(ip.strip())
    except ValueError:
        return f"gip:{ip}"
    if addr.version == 6:
        net = ipaddress.ip_network(f"{ip.strip()}/64", strict=False)
        return f"gip:{net.network_address}/64"
    return f"gip:{ip.strip()}"


def deep_limit_for(role: str, email_verified: bool, store) -> int | None:
    """深度模式每日限额：admin 不限（None）；user=基础+邮箱加成。"""
    if role == "admin":
        return None
    base = _int_config(store, "user_daily_deep_limit", 3)
    if email_verified:
        base += _int_config(store, "user_daily_deep_limit_email_bonus", 1)
    return base


def check_generation_quota(
    store,
    *,
    role: str,
    guest_id: str | None = None,
    ip: str | None = None,
    email_verified: bool = False,
    mode: str = "std",
    user_id: int | None = None,
    date: str | None = None,
) -> dict:
    """检查并消耗当日配额（成功启动生成前调用）。

    返回 {"ok": True, "subjects": [消耗的键], "date": date}（退回时用）；
    超限抛 QuotaExceeded(detail, used, limit)。
    """
    date = date or _today()
    if role == "admin":
        return {"ok": True, "subjects": [], "date": date, "mode": mode}

    if role == "guest":
        g_key = f"g:{guest_id}" if guest_id else None
        ip_key = ip_subject_key(ip) if ip else None
        g_limit = _int_config(store, "guest_daily_std_limit", 3)
        ip_limit = _int_config(store, "guest_daily_ip_limit", 15)
        # 双键原子条件消耗（最终审查 m5）：任一键已达上限即 429，且退回本轮
        # 已成功消耗的其它键——保证「超限时不留半扣」（原读-判-写非原子，
        # 并发同键可双双通过轻微超限）。
        consumed: list[str] = []
        for key, lim in ((g_key, g_limit), (ip_key, ip_limit)):
            if key is None:
                continue
            if store.quota_consume_if_below(key, date, "std", lim):
                consumed.append(key)
            else:
                for c in consumed:
                    store.quota_refund(c, date, "std")
                raise QuotaExceeded(_MSG_GUEST, store.get_quota(key, date)[0], lim)
        return {"ok": True, "subjects": consumed, "date": date, "mode": "std"}

    # 注册用户
    u_key = f"u:{user_id}"
    if mode == "deep":
        limit = deep_limit_for(role, email_verified, store)
    else:
        limit = _int_config(store, "user_daily_std_limit", 3)
    if limit is not None and not store.quota_consume_if_below(u_key, date, mode, limit):
        raise QuotaExceeded(_MSG_USER, store.get_quota(u_key, date)[0 if mode == "std" else 1],
                            limit)
    if limit is None:  # 防御分支：用户角色理论上不会出现 None 限额
        store.quota_consume(u_key, date, mode)
    return {"ok": True, "subjects": [u_key], "date": date, "mode": mode}


def refund_generation_quota(
    store, subjects: list[str], date: str, mode: str
) -> None:
    """生成异常失败时退回（用户取消不退回——防刷，调用方负责区分）。"""
    for k in subjects:
        store.quota_refund(k, date, mode)
