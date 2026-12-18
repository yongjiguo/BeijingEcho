"""trip_agent.session_store — 会话存储（SQLite：消息历史 + 需求状态 + 计划目录）。"""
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
    created_at TEXT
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


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class SessionStore:
    """单文件 SQLite 会话存储：sessions / messages / requirement_state / plan_dir。"""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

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
