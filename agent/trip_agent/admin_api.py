"""trip_agent.admin_api — 管理端点（2026-12-28 Task 8）。

八个端点全部要求 admin 角色（auth_guard 路径级拦截 + 端点内 role 兜底复核）：
用户列表 / 封禁 / 重置密码 / 删除 / 全站统计 / 会话审计（用户级+会话级）/ 系统配置。
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import HTTPException, Request
from pydantic import BaseModel

from trip_agent import auth as auth_mod
from trip_agent.session_store import SessionStore

_TZ_SH = ZoneInfo("Asia/Shanghai")

CONFIG_KEYS = (
    "guest_daily_std_limit", "guest_daily_ip_limit",
    "user_daily_std_limit", "user_daily_deep_limit",
    "user_daily_deep_limit_email_bonus", "registration_open",
)


class BanBody(BaseModel):
    banned: bool


class ResetPwBody(BaseModel):
    new_password: str


class ConfigBody(BaseModel):
    key: str
    value: str


def _today() -> str:
    return datetime.now(_TZ_SH).strftime("%Y-%m-%d")


def register_admin_routes(application, db_path) -> None:
    """把 /api/admin/* 端点挂到应用上（create_app 调用一次）。"""

    def _need_admin(request: Request) -> None:
        if getattr(request.state, "role", None) != "admin":
            raise HTTPException(status_code=403, detail="需要管理员权限")

    def _store() -> SessionStore:
        return SessionStore(db_path)

    @application.get("/api/admin/users")
    def admin_users(request: Request, q: str = "", page: int = 1):
        _need_admin(request)
        store = _store()
        rows = store.list_users(query=q, page=page)
        # 最小化暴露（最终审查 M2）：哈希/口令变更时间戳属敏感凭据材料，
        # 管理列表无需展示——admin 会话被劫持或前端 XSS 时不得拉走全量哈希。
        for u in rows:
            u.pop("password_hash", None)
            u.pop("password_changed_at", None)
        return {"total": store.count_users(query=q), "page": page,
                "users": rows}

    @application.post("/api/admin/users/{uid}/ban")
    def admin_ban(uid: int, body: BanBody, request: Request):
        _need_admin(request)
        store = _store()
        me = getattr(request.state, "user", None) or {}
        if me.get("id") == uid:
            raise HTTPException(status_code=400, detail="不能封禁自己")
        if not store.set_user_status(uid, body.banned):
            raise HTTPException(status_code=404, detail="用户不存在")
        return {"ok": True, "status": "banned" if body.banned else "active"}

    @application.post("/api/admin/users/{uid}/reset-password")
    def admin_reset_password(uid: int, body: ResetPwBody, request: Request):
        _need_admin(request)
        if not auth_mod.valid_password(body.new_password):
            raise HTTPException(status_code=422, detail="密码至少 8 位")
        store = _store()
        # set_user_password 同时写 password_changed_at → 该用户全部旧会话失效
        if not store.set_user_password(uid, auth_mod.hash_password(body.new_password)):
            raise HTTPException(status_code=404, detail="用户不存在")
        return {"ok": True, "message": "密码已重置，该用户所有登录已下线"}

    @application.delete("/api/admin/users/{uid}")
    def admin_delete_user(uid: int, request: Request):
        _need_admin(request)
        store = _store()
        me = getattr(request.state, "user", None) or {}
        if me.get("id") == uid:
            raise HTTPException(status_code=400, detail="不能删除自己")
        if not store.delete_user(uid):  # 连带物理删除其全部会话数据
            raise HTTPException(status_code=404, detail="用户不存在")
        return {"ok": True}

    @application.get("/api/admin/stats")
    def admin_stats(request: Request):
        _need_admin(request)
        return _store().stats_today(_today())

    @application.get("/api/admin/users/{uid}/sessions")
    def admin_user_sessions(uid: int, request: Request):
        _need_admin(request)
        return {"sessions": _store().list_sessions(f"u:{uid}")}

    @application.get("/api/admin/sessions/{sid}")
    def admin_session_detail(sid: str, request: Request):
        _need_admin(request)
        store = _store()
        session = store.get_session(sid)
        if session is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        state = store.get_state(sid)
        from dataclasses import asdict
        return {"session": session,
                "messages": store.get_messages(sid),
                "state": asdict(state)}

    @application.get("/api/admin/config")
    def admin_config_get(request: Request):
        _need_admin(request)
        store = _store()
        return {key: store.get_config(key, "") for key in CONFIG_KEYS}

    @application.put("/api/admin/config")
    def admin_config_put(body: ConfigBody, request: Request):
        _need_admin(request)
        if body.key not in CONFIG_KEYS:
            raise HTTPException(status_code=422, detail=f"非法配置键：{body.key}")
        _store().set_config(body.key, body.value)
        return {"ok": True, "key": body.key, "value": body.value}
