"""trip_agent.session_store — 会话存储（SQLite：消息历史 + 需求状态 + 计划目录）。

「会话 = 一个任务」（2026-12-20 用户确认的口径）：一个会话对应一个任务，任务列表
即会话列表。故 sessions 表承担任务元数据：title（用户重命名，空则自动取目的地/
首条消息）、deleted（软删除标记，只从列表消失、不删磁盘产物）。
"""
from __future__ import annotations

import json
import secrets
import sqlite3
import time
import uuid
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path

from trip_agent.requirement import RequirementState

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    created_at TEXT,
    title TEXT,
    deleted INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT,
    role TEXT,
    content TEXT,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS requirement_state (
    session_id TEXT PRIMARY KEY,
    state_json TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS plan_dir (
    session_id TEXT PRIMARY KEY,
    dir_name TEXT
);
CREATE TABLE IF NOT EXISTS users (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    username            TEXT UNIQUE NOT NULL,
    password_hash       TEXT NOT NULL,
    role                TEXT NOT NULL DEFAULT 'user',
    status              TEXT NOT NULL DEFAULT 'active',
    email               TEXT UNIQUE,
    email_verified      INTEGER NOT NULL DEFAULT 0,
    password_changed_at TEXT,
    created_at          TEXT NOT NULL,
    last_login_at       TEXT
);
CREATE TABLE IF NOT EXISTS daily_quota (
    subject    TEXT NOT NULL,
    date       TEXT NOT NULL,
    std_count  INTEGER NOT NULL DEFAULT 0,
    deep_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (subject, date)
);
CREATE TABLE IF NOT EXISTS system_config (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS auth_tokens (
    token      TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL,
    purpose    TEXT NOT NULL,
    payload    TEXT,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

# 存量库补齐列（老库的 sessions 只有 id/created_at）：CREATE TABLE IF NOT EXISTS
# 对已存在的表不生效，故必须显式 PRAGMA 探测后 ALTER。
_MIGRATIONS = (
    ("sessions", "title", "ALTER TABLE sessions ADD COLUMN title TEXT"),
    ("sessions", "deleted", "ALTER TABLE sessions ADD COLUMN deleted INTEGER DEFAULT 0"),
    ("sessions", "owner_key", "ALTER TABLE sessions ADD COLUMN owner_key TEXT"),
    ("auth_tokens", "payload", "ALTER TABLE auth_tokens ADD COLUMN payload TEXT"),
)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class SessionStore:
    """单文件 SQLite 会话存储：sessions / messages / requirement_state / plan_dir。"""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.executescript(_SCHEMA)
        self._migrate()
        self._conn.commit()

    def _migrate(self) -> None:
        """存量库补齐列（幂等）：按各迁移项的目标表探测列存在性。"""
        for table, col, ddl in _MIGRATIONS:
            cols = {row[1] for row in self._conn.execute(f"PRAGMA table_info({table})")}
            if col not in cols:
                self._conn.execute(ddl)

    def create_session(self, owner_key: str | None = None) -> str:
        """新建会话，返回 uuid4 hex 前 12 位短串；owner_key='g:<id>'/'u:<id>' 归属。"""
        sid = uuid.uuid4().hex[:12]
        self._conn.execute(
            "INSERT INTO sessions (id, created_at, owner_key) VALUES (?, ?, ?)",
            (sid, _now(), owner_key),
        )
        self._conn.commit()
        return sid

    def add_message(self, session_id: str, role: str, content: str) -> None:
        """追加一条对话消息（user / assistant）。"""
        self._conn.execute(
            "INSERT INTO messages (session_id, role, content, created_at)"
            " VALUES (?, ?, ?, ?)",
            (session_id, role, content, _now()),
        )
        self._conn.commit()

    def recent_messages(self, session_id: str, limit: int = 6) -> list[dict]:
        """最近 limit 条消息，按时间旧→新返回 [{"role", "content"}]。"""
        rows = self._conn.execute(
            "SELECT role, content FROM messages WHERE session_id = ?"
            " ORDER BY id DESC LIMIT ?",
            (session_id, limit),
        ).fetchall()
        return [{"role": role, "content": content} for role, content in reversed(rows)]

    def get_state(self, session_id: str) -> RequirementState:
        """读取需求状态；无记录返回空 RequirementState()。"""
        row = self._conn.execute(
            "SELECT state_json FROM requirement_state WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        if row is None:
            return RequirementState()
        return RequirementState(**json.loads(row[0]))

    def save_state(self, session_id: str, state: RequirementState) -> None:
        """asdict 序列化为 JSON 存储（UPSERT）。"""
        payload = json.dumps(asdict(state), ensure_ascii=False)
        self._conn.execute(
            "INSERT INTO requirement_state (session_id, state_json, updated_at)"
            " VALUES (?, ?, ?)"
            " ON CONFLICT(session_id) DO UPDATE SET"
            " state_json = excluded.state_json, updated_at = excluded.updated_at",
            (session_id, payload, _now()),
        )
        self._conn.commit()

    def get_plan_dir(self, session_id: str) -> str | None:
        """读取已生成的计划目录名；未生成返回 None。"""
        row = self._conn.execute(
            "SELECT dir_name FROM plan_dir WHERE session_id = ?", (session_id,)
        ).fetchone()
        return row[0] if row is not None else None

    def set_plan_dir(self, session_id: str, dir_name: str) -> None:
        """记录计划目录名（UPSERT）。"""
        self._conn.execute(
            "INSERT INTO plan_dir (session_id, dir_name) VALUES (?, ?)"
            " ON CONFLICT(session_id) DO UPDATE SET dir_name = excluded.dir_name",
            (session_id, dir_name),
        )
        self._conn.commit()

    # ---------- 任务列表（会话 = 一个任务） ----------

    _TASK_SQL = (
        "SELECT s.id, s.created_at, s.title,"
        " (SELECT state_json FROM requirement_state r WHERE r.session_id = s.id)"
        "   AS state_json,"
        " (SELECT dir_name FROM plan_dir p WHERE p.session_id = s.id) AS dir_name,"
        " (SELECT content FROM messages m WHERE m.session_id = s.id AND m.role = 'user'"
        "   ORDER BY m.id ASC LIMIT 1) AS first_user,"
        " (SELECT content FROM messages m WHERE m.session_id = s.id AND m.role = 'user'"
        "   ORDER BY m.id DESC LIMIT 1) AS last_user,"
        " (SELECT MAX(created_at) FROM messages m WHERE m.session_id = s.id) AS last_at,"
        " s.owner_key AS owner_key"
        " FROM sessions s"
    )

    @staticmethod
    def _task_row(row) -> dict:
        (sid, created_at, title, state_json, dir_name,
         first_user, last_user, last_at, owner_key) = row
        destination = ""
        if state_json:
            try:
                destination = (json.loads(state_json).get("destination") or "").strip()
            except (ValueError, AttributeError):  # 坏 JSON / 非 dict 不该炸任务列表
                destination = ""
        return {
            "session_id": sid,
            "created_at": created_at or "",
            "updated_at": last_at or created_at or "",
            "title": (title or "").strip(),
            "destination": destination,
            "plan_dir": dir_name,
            "first_user": first_user or "",
            "last_user": last_user or "",
            "owner_key": owner_key,
        }

    def list_sessions(self, owner_key: str | None = None) -> list[dict]:
        """任务列表数据（已软删除的不返回），按最后活动时间倒序。

        每条含：session_id / created_at / updated_at（最后一条消息时间）/ title
        （用户重命名，空串表示未设）/ destination / plan_dir / first_user / last_user。
        磁盘侧信息（是否已定版、最新评审版本）不在此层，由 api 层按 plan_dir 探测。
        owner_key 给定时只返回该主体会话；None=全部（迁移/审计用）。
        """
        sql = self._TASK_SQL + " WHERE COALESCE(s.deleted, 0) = 0"
        params: tuple = ()
        if owner_key is not None:
            sql += " AND s.owner_key = ?"
            params = (owner_key,)
        rows = self._conn.execute(sql, params).fetchall()
        out = [self._task_row(r) for r in rows]
        out.sort(key=lambda t: (t["updated_at"], t["session_id"]), reverse=True)
        return out

    def get_session(self, session_id: str) -> dict | None:
        """单个任务的数据（含已软删除的，供详情/恢复用）；不存在返回 None。"""
        row = self._conn.execute(
            self._TASK_SQL + " WHERE s.id = ?", (session_id,)
        ).fetchone()
        return self._task_row(row) if row is not None else None

    def has_session(self, session_id: str) -> bool:
        """会话是否存在（不论是否已软删除）。"""
        row = self._conn.execute(
            "SELECT 1 FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        return row is not None

    def get_messages(self, session_id: str) -> list[dict]:
        """全部对话消息，按时间旧→新返回 [{"role", "content"}]（历史重放用）。"""
        rows = self._conn.execute(
            "SELECT role, content FROM messages WHERE session_id = ? ORDER BY id ASC",
            (session_id,),
        ).fetchall()
        return [{"role": role, "content": content} for role, content in rows]

    def soft_delete_session(self, session_id: str) -> bool:
        """软删除：只把 deleted 置 1（从任务列表消失），不动磁盘产物与消息。"""
        cur = self._conn.execute(
            "UPDATE sessions SET deleted = 1 WHERE id = ?", (session_id,)
        )
        self._conn.commit()
        return cur.rowcount > 0

    def set_title(self, session_id: str, title: str) -> bool:
        """设置任务标题（空串 = 清除自定义标题，回到自动标题）。"""
        cur = self._conn.execute(
            "UPDATE sessions SET title = ? WHERE id = ?", (title or None, session_id)
        )
        self._conn.commit()
        return cur.rowcount > 0

    # ---------- 用户系统（2026-12-28 用户系统 Task 1） ----------

    _USER_COLS = (
        "id, username, password_hash, role, status, email, email_verified,"
        " password_changed_at, created_at, last_login_at"
    )

    @staticmethod
    def _user_row(row) -> dict:
        keys = (
            "id", "username", "password_hash", "role", "status", "email",
            "email_verified", "password_changed_at", "created_at", "last_login_at",
        )
        return dict(zip(keys, row))

    def create_user(self, username: str, password_hash: str, role: str = "user") -> dict:
        """创建用户；用户名重复抛 sqlite3.IntegrityError。"""
        cur = self._conn.execute(
            "INSERT INTO users (username, password_hash, role, created_at)"
            " VALUES (?, ?, ?, ?)",
            (username, password_hash, role, _now()),
        )
        self._conn.commit()
        return self.get_user(cur.lastrowid)

    def get_user(self, uid: int) -> dict | None:
        row = self._conn.execute(
            f"SELECT {self._USER_COLS} FROM users WHERE id = ?", (uid,)
        ).fetchone()
        return self._user_row(row) if row is not None else None

    def get_user_by_username(self, username: str) -> dict | None:
        row = self._conn.execute(
            f"SELECT {self._USER_COLS} FROM users WHERE username = ?", (username,)
        ).fetchone()
        return self._user_row(row) if row is not None else None

    def get_any_admin(self) -> dict | None:
        """任一管理员（id 最小者）；无则 None。启动迁移兜底用：env 未配置但库里
        已有 admin（如密码已重置场景）时，存量会话归属迁移仍需一个归属目标。"""
        row = self._conn.execute(
            f"SELECT {self._USER_COLS} FROM users WHERE role = 'admin'"
            " ORDER BY id ASC LIMIT 1"
        ).fetchone()
        return self._user_row(row) if row is not None else None

    def get_user_by_email(self, email: str) -> dict | None:
        """仅命中 email_verified=1 的绑定邮箱（norm 后查询由调用方保证 lower）。"""
        row = self._conn.execute(
            f"SELECT {self._USER_COLS} FROM users"
            " WHERE email = ? AND email_verified = 1",
            (email.strip().lower(),),
        ).fetchone()
        return self._user_row(row) if row is not None else None

    def list_users(
        self, query: str = "", page: int = 1, per_page: int = 20
    ) -> list[dict]:
        sql = f"SELECT {self._USER_COLS} FROM users"
        params: tuple = ()
        if query:
            sql += " WHERE username LIKE ? OR COALESCE(email,'') LIKE ?"
            like = f"%{query}%"
            params = (like, like)
        sql += " ORDER BY id ASC LIMIT ? OFFSET ?"
        params = (*params, per_page, (page - 1) * per_page)
        return [self._user_row(r) for r in self._conn.execute(sql, params).fetchall()]

    def count_users(self, query: str = "") -> int:
        """用户总数（带搜索时为命中数）——管理列表分页 total。"""
        sql = "SELECT COUNT(*) FROM users"
        params: tuple = ()
        if query:
            sql += " WHERE username LIKE ? OR COALESCE(email,'') LIKE ?"
            like = f"%{query}%"
            params = (like, like)
        return self._conn.execute(sql, params).fetchone()[0]

    def set_user_status(self, uid: int, banned: bool) -> bool:
        cur = self._conn.execute(
            "UPDATE users SET status = ? WHERE id = ?",
            ("banned" if banned else "active", uid),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def set_user_password(self, uid: int, password_hash: str) -> bool:
        """更新密码哈希；同时写 password_changed_at=unix 秒 TEXT（与 cookie iat 同单位，
        auth_ok 用 iat >= int(password_changed_at) 踢掉全部旧会话）。"""
        cur = self._conn.execute(
            "UPDATE users SET password_hash = ?, password_changed_at = ? WHERE id = ?",
            (password_hash, str(int(time.time())), uid),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def touch_last_login(self, uid: int) -> None:
        self._conn.execute(
            "UPDATE users SET last_login_at = ? WHERE id = ?", (_now(), uid)
        )
        self._conn.commit()

    def bind_email(self, uid: int, email: str) -> None:
        """验证通过后写入绑定邮箱（strip+lower 归一）+ email_verified=1；
        邮箱已被其他账号占用时抛 sqlite3.IntegrityError（UNIQUE 兜底）。"""
        cur = self._conn.execute(
            "UPDATE users SET email = ?, email_verified = 1 WHERE id = ?",
            (email.strip().lower(), uid),
        )
        self._conn.commit()
        if cur.rowcount == 0:
            raise ValueError(f"user {uid} not found")

    def unbind_email(self, uid: int) -> None:
        self._conn.execute(
            "UPDATE users SET email = NULL, email_verified = 0 WHERE id = ?", (uid,)
        )
        self._conn.commit()

    def delete_user_sessions(self, uid: int) -> None:
        """物理删除 'u:<uid>' 名下全部会话及关联行（messages/state/plan_dir）。"""
        sids = [
            r[0]
            for r in self._conn.execute(
                "SELECT id FROM sessions WHERE owner_key = ?", (f"u:{uid}",)
            ).fetchall()
        ]
        for sid in sids:
            for table in ("messages", "requirement_state", "plan_dir"):
                self._conn.execute(
                    f"DELETE FROM {table} WHERE session_id = ?", (sid,)
                )
            self._conn.execute("DELETE FROM sessions WHERE id = ?", (sid,))
        self._conn.commit()

    def delete_user(self, uid: int) -> bool:
        """删除用户并连带物理删除其全部会话数据；不存在返回 False。"""
        if self.get_user(uid) is None:
            return False
        self.delete_user_sessions(uid)
        self._conn.execute("DELETE FROM users WHERE id = ?", (uid,))
        self._conn.commit()
        return True

    def migrate_legacy_sessions(self, owner_key: str) -> int:
        """把 owner_key 为 NULL 的存量会话归到 owner_key 名下，返回迁移行数（幂等）。"""
        cur = self._conn.execute(
            "UPDATE sessions SET owner_key = ? WHERE owner_key IS NULL", (owner_key,)
        )
        self._conn.commit()
        return cur.rowcount

    # ---------- 系统配置 ----------

    def get_config(self, key: str, default: str | None = None) -> str | None:
        row = self._conn.execute(
            "SELECT value FROM system_config WHERE key = ?", (key,)
        ).fetchone()
        return row[0] if row is not None else default

    def set_config(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT INTO system_config (key, value, updated_at) VALUES (?, ?, ?)"
            " ON CONFLICT(key) DO UPDATE SET"
            " value = excluded.value, updated_at = excluded.updated_at",
            (key, value, _now()),
        )
        self._conn.commit()

    def init_configs(self, defaults: dict[str, str]) -> None:
        """批量写入默认配置；已存在的键不覆盖（INSERT OR IGNORE 幂等）。"""
        for key, value in defaults.items():
            self._conn.execute(
                "INSERT OR IGNORE INTO system_config (key, value, updated_at)"
                " VALUES (?, ?, ?)",
                (key, value, _now()),
            )
        self._conn.commit()

    # ---------- 每日配额 ----------

    def get_quota(self, subject: str, date: str) -> tuple[int, int]:
        """当日 (std_count, deep_count)；无行返回 (0, 0)。"""
        row = self._conn.execute(
            "SELECT std_count, deep_count FROM daily_quota"
            " WHERE subject = ? AND date = ?",
            (subject, date),
        ).fetchone()
        return (row[0], row[1]) if row is not None else (0, 0)

    def quota_consume(self, subject: str, date: str, mode: str) -> None:
        """对应模式计数 +1（UPSERT 原子累加）；mode 只接受 'std' | 'deep'。"""
        if mode not in ("std", "deep"):
            raise ValueError(f"bad quota mode: {mode}")
        col = f"{mode}_count"
        self._conn.execute(
            f"INSERT INTO daily_quota (subject, date, {col}) VALUES (?, ?, 1)"
            f" ON CONFLICT(subject, date) DO UPDATE SET {col} = {col} + 1",
            (subject, date),
        )
        self._conn.commit()

    def quota_consume_if_below(
        self, subject: str, date: str, mode: str, limit: int
    ) -> bool:
        """条件消耗（最终审查 m5）：仅当对应模式计数 < limit 才 +1，返回是否成功。
        单语句 INSERT..ON CONFLICT..DO UPDATE..WHERE 原子完成读-判-写，并发下
        不会双双通过（原 check_generation_quota 读-判-写三步在并发同键时可轻微
        超限）。无行插入即计数 1（新主体，limit ≥ 1 时必通过）；DO UPDATE 的
        WHERE 不满足时 rowcount=0。"""
        if mode not in ("std", "deep"):
            raise ValueError(f"bad quota mode: {mode}")
        col = f"{mode}_count"
        cur = self._conn.execute(
            f"INSERT INTO daily_quota (subject, date, {col}) VALUES (?, ?, 1)"
            f" ON CONFLICT(subject, date) DO UPDATE SET {col} = {col} + 1"
            f" WHERE {col} < ?",
            (subject, date, limit),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def quota_refund(self, subject: str, date: str, mode: str) -> None:
        """对应模式计数 -1，不低于 0（无行/已为 0 均为无操作）。"""
        if mode not in ("std", "deep"):
            raise ValueError(f"bad quota mode: {mode}")
        col = f"{mode}_count"
        self._conn.execute(
            f"UPDATE daily_quota SET {col} = MAX({col} - 1, 0)"
            " WHERE subject = ? AND date = ?",
            (subject, date),
        )
        self._conn.commit()

    # ---------- 一次性令牌（邮箱验证 / 密码重置） ----------

    def create_token(
        self, user_id: int, purpose: str, ttl_seconds: int = 1800,
        payload: str | None = None,
    ) -> str:
        """生成高熵一次性令牌，ttl 秒后过期；payload 携带业务附加数据（如待验证邮箱）。"""
        token = secrets.token_urlsafe(32)
        expires = (
            datetime.now() + timedelta(seconds=ttl_seconds)
        ).isoformat(timespec="seconds")
        self._conn.execute(
            "INSERT INTO auth_tokens (token, user_id, purpose, payload, expires_at, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (token, user_id, purpose, payload, expires, _now()),
        )
        self._conn.commit()
        return token

    def take_token(self, token: str, purpose: str) -> int | None:
        """取出令牌：存在、purpose 相符且未过期 → 删除并返回 user_id（一次性）；
        否则返回 None。单语句 DELETE...RETURNING 原子抢令牌（最终审查 m4：
        原先 SELECT→DELETE 两步并发下可双通过，破坏一次性严格语义）。"""
        row = self._conn.execute(
            "DELETE FROM auth_tokens WHERE token = ? AND purpose = ?"
            " RETURNING user_id, expires_at",
            (token, purpose),
        ).fetchone()
        self._conn.commit()
        if row is None:  # rowcount==0：令牌不存在/已被人抢走
            return None
        user_id, expires_at = row
        if expires_at <= _now():  # ISO 同格式字符串比较即为时间序
            return None
        return user_id

    def take_token_full(self, token: str, purpose: str) -> dict | None:
        """原子取出令牌及其 payload → {"user_id", "payload"}；无效/过期/不符 → None。"""
        row = self._conn.execute(
            "DELETE FROM auth_tokens WHERE token = ? AND purpose = ?"
            " RETURNING user_id, payload, expires_at",
            (token, purpose),
        ).fetchone()
        self._conn.commit()
        if row is None:
            return None
        user_id, payload, expires_at = row
        if expires_at <= _now():
            return None
        return {"user_id": user_id, "payload": payload}

    # ---------- 全站统计 ----------

    def stats_today(self, date: str) -> dict:
        """当日运营统计。guest_today=配额表 g: 前缀去重主体数（不含 gip:，
        口径为活跃游客数而非访客人数）；std/deep_gen 排除 gip: 防双键双计。"""
        user_count = self._conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        banned = self._conn.execute(
            "SELECT COUNT(*) FROM users WHERE status = 'banned'"
        ).fetchone()[0]
        guests = self._conn.execute(
            "SELECT COUNT(DISTINCT subject) FROM daily_quota"
            " WHERE date = ? AND subject LIKE 'g:%'",
            (date,),
        ).fetchone()[0]
        gen = self._conn.execute(
            "SELECT COALESCE(SUM(std_count),0), COALESCE(SUM(deep_count),0)"
            " FROM daily_quota WHERE date = ? AND subject NOT LIKE 'gip:%'",
            (date,),
        ).fetchone()
        return {
            "user_count": user_count,
            "banned_count": banned,
            "guest_today": guests,
            "std_gen": gen[0],
            "deep_gen": gen[1],
        }

