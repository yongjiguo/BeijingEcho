"""trip_agent.session_store — 会话存储（SQLite：消息历史 + 需求状态 + 计划目录）。

「会话 = 一个任务」（2026-12-20 用户确认的口径）：一个会话对应一个任务，任务列表
即会话列表。故 sessions 表承担任务元数据：title（用户重命名，空则自动取目的地/
首条消息）、deleted（软删除标记，只从列表消失、不删磁盘产物）。
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import asdict
from datetime import datetime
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
"""

# 存量库补齐列（老库的 sessions 只有 id/created_at）：CREATE TABLE IF NOT EXISTS
# 对已存在的表不生效，故必须显式 PRAGMA 探测后 ALTER。
_MIGRATIONS = (
    ("title", "ALTER TABLE sessions ADD COLUMN title TEXT"),
    ("deleted", "ALTER TABLE sessions ADD COLUMN deleted INTEGER DEFAULT 0"),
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
        """存量库补齐 sessions.title / sessions.deleted（幂等）。"""
        cols = {row[1] for row in self._conn.execute("PRAGMA table_info(sessions)")}
        for col, ddl in _MIGRATIONS:
            if col not in cols:
                self._conn.execute(ddl)

    def create_session(self) -> str:
        """新建会话，返回 uuid4 hex 前 12 位短串。"""
        sid = uuid.uuid4().hex[:12]
        self._conn.execute(
            "INSERT INTO sessions (id, created_at) VALUES (?, ?)", (sid, _now())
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
        " (SELECT MAX(created_at) FROM messages m WHERE m.session_id = s.id) AS last_at"
        " FROM sessions s"
    )

    @staticmethod
    def _task_row(row) -> dict:
        sid, created_at, title, state_json, dir_name, first_user, last_user, last_at = row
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
        }

    def list_sessions(self) -> list[dict]:
        """任务列表数据（已软删除的不返回），按最后活动时间倒序。

        每条含：session_id / created_at / updated_at（最后一条消息时间）/ title
        （用户重命名，空串表示未设）/ destination / plan_dir / first_user / last_user。
        磁盘侧信息（是否已定版、最新评审版本）不在此层，由 api 层按 plan_dir 探测。
        """
        rows = self._conn.execute(
            self._TASK_SQL + " WHERE COALESCE(s.deleted, 0) = 0"
        ).fetchall()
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

