"""trip_agent.auth — 用户系统认证核心（2026-12-28 Task 2）。

bcrypt 密码、HMAC 签名双 cookie（用户 / 游客）、封禁与 iat 踢会话校验、
格式校验。cookie payload：
  auth  = {exp}.{iat}.{uid}.{role}.{sig}
  guest = {exp}.{guest_id}.{sig}
密钥：TRIP_AGENT_COOKIE_SECRET 优先，缺省从 TRIP_AGENT_ADMIN_PASSWORD 派生
（轮换管理员密码 = 撤销全部已发 cookie，与旧口令系统行为一致）。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import time
import uuid

import bcrypt

COOKIE_AUTH = "trip_agent_auth"
COOKIE_GUEST = "trip_agent_guest"
LOGIN_TTL = 30 * 86400
GUEST_TTL = 30 * 86400
_BCRYPT_ROUNDS = 12

_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,32}$")


def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt(rounds=_BCRYPT_ROUNDS)).decode()


def verify_password(pw: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(pw.encode(), hashed.encode())
    except ValueError:  # 坏哈希格式按不匹配处理
        return False


# 防时序侧信道：用户名不存在时也执行一次等价 bcrypt 校验。
_DUMMY_HASH = hash_password("timing-equalizer")


def cookie_secret() -> bytes:
    explicit = os.environ.get("TRIP_AGENT_COOKIE_SECRET")
    if explicit:
        return explicit.encode()
    base = os.environ.get("TRIP_AGENT_ADMIN_PASSWORD") or "trip-agent-insecure-dev"
    return hashlib.sha256(("trip-agent-cookie:" + base).encode()).digest()


def _sign(payload: str, secret: bytes) -> str:
    return hmac.new(secret, payload.encode(), hashlib.sha256).hexdigest()


def make_auth_token(uid: int, role: str, secret: bytes, ttl: int = LOGIN_TTL) -> str:
    now = int(time.time())
    payload = f"{now + ttl}.{now}.{uid}.{role}"
    return f"{payload}.{_sign(payload, secret)}"


def make_guest_token(guest_id: str, secret: bytes, ttl: int = GUEST_TTL) -> str:
    payload = f"{int(time.time()) + ttl}.{guest_id}"
    return f"{payload}.{_sign(payload, secret)}"


def parse_auth_token(value: str | None, secret: bytes) -> dict | None:
    """验签 + 过期检查 → {"uid", "role"}；任何不符返回 None。"""
    if not value:
        return None
    parts = value.split(".")
    if len(parts) != 5:
        return None
    exp, iat, uid, role, sig = parts
    payload = f"{exp}.{iat}.{uid}.{role}"
    if not hmac.compare_digest(_sign(payload, secret), sig):
        return None
    if not (exp.isdigit() and iat.isdigit() and uid.isdigit()):
        return None
    if int(exp) <= int(time.time()):
        return None
    return {"uid": int(uid), "role": role}


def parse_guest_token(value: str | None, secret: bytes) -> dict | None:
    if not value:
        return None
    parts = value.split(".")
    if len(parts) != 3:
        return None
    exp, guest_id, sig = parts
    payload = f"{exp}.{guest_id}"
    if not hmac.compare_digest(_sign(payload, secret), sig):
        return None
    if not exp.isdigit() or int(exp) <= int(time.time()):
        return None
    return {"guest_id": guest_id}


def valid_username(u: str) -> bool:
    return bool(_USERNAME_RE.match(u or ""))


def valid_password(p: str) -> bool:
    return bool(p) and len(p) >= 8


def valid_email(e: str) -> bool:
    e = (e or "").strip()
    local, _, domain = e.partition("@")
    return bool(local) and bool(domain) and "." in domain and " " not in e


def norm_email(e: str) -> str:
    return (e or "").strip().lower()


def new_guest_id() -> str:
    return uuid.uuid4().hex


def is_user_active(store, uid: int) -> bool:
    user = store.get_user(uid)
    return user is not None and user["status"] == "active"


def auth_ok(value: str | None, secret: bytes, store) -> dict | None:
    """完整校验：验签/过期 → 封禁（即时生效）→ iat >= password_changed_at
    （重置密码踢旧会话；存 unix 秒 TEXT，同单位直接 int() 比较；NULL 视为通过）。
    通过返回 {"uid", "role"}，否则 None。"""
    parsed = parse_auth_token(value, secret)
    if parsed is None:
        return None
    user = store.get_user(parsed["uid"])
    if user is None or user["status"] != "active":
        return None
    if not _iat_check(value, user.get("password_changed_at")):
        return None
    return parsed


def _iat_check(value: str, changed: str | None) -> bool:
    if not changed:
        return True
    iat = int(value.split(".")[1])
    try:
        return iat >= int(changed)
    except ValueError:  # 坏值按不限制处理
        return True
