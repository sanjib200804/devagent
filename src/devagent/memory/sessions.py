"""Persistent SQLite session and conversation storage."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from devagent.providers.types import Message, Role, ToolCall
from devagent.security.boundaries import redact_secrets, redact_structure


@dataclass
class SessionInfo:
    id: str
    workspace: str
    model_alias: str
    summary: str
    created_at: str
    updated_at: str


class SessionStore:
    """SQLite-backed session and message store (never stores API keys)."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or (Path.home() / ".devagent" / "sessions.db")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextlib.contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 5000")
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    workspace TEXT NOT NULL,
                    model_alias TEXT NOT NULL,
                    summary TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT,
                    tool_calls_json TEXT,
                    tool_call_id TEXT,
                    name TEXT,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(session_id) REFERENCES sessions(id) ON DELETE CASCADE
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_messages_session_id ON messages(session_id, id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_sessions_workspace_updated ON sessions(workspace, updated_at DESC)"
            )

    def create_session(self, workspace: Path, model_alias: str, summary: str = "") -> str:
        sid = uuid.uuid4().hex[:12]
        now = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO sessions (id, workspace, model_alias, summary, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (sid, str(workspace.resolve()), model_alias, summary, now, now),
            )
        return sid

    def save_messages(self, session_id: str, messages: list[Message]) -> None:
        now = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            conn.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
            rows = [
                (
                    session_id,
                    m.role.value,
                    redact_secrets(m.content) if m.content else m.content,
                    json.dumps(redact_structure([tc.model_dump() for tc in m.tool_calls])) if m.tool_calls else None,
                    m.tool_call_id,
                    m.name,
                    now,
                )
                for m in messages
            ]
            if rows:
                conn.executemany(
                    "INSERT INTO messages (session_id, role, content, tool_calls_json, tool_call_id, name, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )
            conn.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (now, session_id))

    def append_messages(self, session_id: str, messages: list[Message]) -> None:
        """Append new messages incrementally without rewriting the entire session."""
        if not messages:
            return
        now = datetime.now(UTC).isoformat()
        rows = [
            (
                session_id,
                m.role.value,
                redact_secrets(m.content) if m.content else m.content,
                json.dumps(redact_structure([tc.model_dump() for tc in m.tool_calls])) if m.tool_calls else None,
                m.tool_call_id,
                m.name,
                now,
            )
            for m in messages
        ]
        with self._connect() as conn:
            conn.executemany(
                "INSERT INTO messages (session_id, role, content, tool_calls_json, tool_call_id, name, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            conn.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (now, session_id))

    def load_messages(self, session_id: str) -> list[Message]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT role, content, tool_calls_json, tool_call_id, name "
                "FROM messages WHERE session_id = ? ORDER BY id ASC",
                (session_id,),
            ).fetchall()
        out: list[Message] = []
        for role, content, tc_json, tc_id, name in rows:
            tcs = [ToolCall.model_validate(x) for x in json.loads(tc_json)] if tc_json else []
            out.append(
                Message(
                    role=Role(role),
                    content=content,
                    tool_calls=tcs,
                    tool_call_id=tc_id,
                    name=name,
                )
            )
        return out

    def list_sessions(self, limit: int = 20) -> list[SessionInfo]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, workspace, model_alias, summary, created_at, updated_at "
                "FROM sessions ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [SessionInfo(*r) for r in rows]

    def get_session(self, session_id: str) -> SessionInfo | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, workspace, model_alias, summary, created_at, updated_at FROM sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
        return SessionInfo(*row) if row else None

    def get_latest_session(self, workspace: Path) -> SessionInfo | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, workspace, model_alias, summary, created_at, updated_at "
                "FROM sessions WHERE workspace = ? ORDER BY updated_at DESC LIMIT 1",
                (str(workspace.resolve()),),
            ).fetchone()
        return SessionInfo(*row) if row else None

    def delete_session(self, session_id: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
            conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
