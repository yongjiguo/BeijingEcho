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
import sqlite3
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


# ---------- 邮箱绑定 / 验证 / 密码找回（2026-12-28 Task 5） ----------


class EmailTaken(Exception):
    """邮箱已被其他已验证账号占用。"""


class InvalidToken(Exception):
    """令牌无效 / 过期 / 已使用 / purpose 不符。"""


def request_email_bind(
    store, sender, uid: int, email: str, base_url: str
) -> None:
    """发起邮箱绑定：占用检查 → 发验证链接（30 分钟一次性令牌）。

    sender 为 None（SMTP 未配置）→ RuntimeError("MAIL_NOT_CONFIGURED")；
    邮箱已被已验证账号占用 → EmailTaken（此时连邮件都不发）。"""
    if sender is None:
        raise RuntimeError("MAIL_NOT_CONFIGURED")
    norm = norm_email(email)
    if not valid_email(norm):
        raise ValueError("BAD_EMAIL")
    if store.get_user_by_email(norm) is not None:
        raise EmailTaken(norm)
    token = store.create_token(uid, "verify_email", payload=norm)
    link = f"{base_url.rstrip('/')}/verify-email?token={token}"
    sender.send(
        norm,
        "邮箱验证",
        f"<p>请点击链接完成邮箱绑定（30 分钟内有效）：</p>"
        f"<p><a href=\"{link}\">{link}</a></p>",
    )


def verify_email_token(store, token: str) -> int:
    """验证令牌 → 写入绑定邮箱（email_verified=1）→ 返回 uid。

    并发同邮箱：后验证者 bind_email 撞 UNIQUE → EmailTaken。"""
    rec = store.take_token_full(token, "verify_email")
    if rec is None or not rec.get("payload"):
        raise InvalidToken("verify token invalid")
    email = rec["payload"]
    try:
        store.bind_email(rec["user_id"], email)
    except sqlite3.IntegrityError as exc:  # UNIQUE(email)——并发绑定同一邮箱
        raise EmailTaken(email) from exc
    return rec["user_id"]


def unbind_email_account(store, uid: int) -> None:
    """解绑：清空邮箱与验证标记，深度额度即时回落基础值。"""
    store.unbind_email(uid)


def request_password_reset(
    store, sender, email: str, base_url: str
) -> None:
    """忘记密码：命中已验证邮箱 → 发重置链接；未命中静默返回（防枚举，
    统一成功文案由 API 层给出）。sender None → RuntimeError。"""
    if sender is None:
        raise RuntimeError("MAIL_NOT_CONFIGURED")
    user = store.get_user_by_email(norm_email(email))
    if user is None:
        return
    token = store.create_token(user["id"], "reset_password")
    link = f"{base_url.rstrip('/')}/reset-password?token={token}"
    sender.send(
        user["email"],
        "重置密码",
        f"<p>请点击链接重置密码（30 分钟内有效，非本人操作请忽略）：</p>"
        f"<p><a href=\"{link}\">{link}</a></p>",
    )


def reset_password(store, token: str, new_password: str) -> int:
    """凭令牌重置密码：写 password_changed_at → 全部旧会话失效。返回 uid。"""
    rec = store.take_token_full(token, "reset_password")
    if rec is None:
        raise InvalidToken("reset token invalid")
    if not valid_password(new_password):
        raise ValueError("BAD_PASSWORD")
    uid = rec["user_id"]
    store.set_user_password(uid, hash_password(new_password))
    return uid
