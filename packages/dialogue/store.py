"""Persistent widget dialogues. Rows stay until an operator removes the database."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path


@dataclass
class DialogueMessage:
    id: int = 0
    role: str = ""
    content: str = ""
    sources: list[dict] = field(default_factory=list)
    created_at: str = ""
    channel: str = "widget"


@dataclass
class Dialogue:
    session_id: str
    tenant_id: int | None
    topic: str
    created_at: str
    updated_at: str
    messages: list[DialogueMessage]


@dataclass
class DialogueSummary:
    session_id: str
    created_at: str
    updated_at: str
    preview: str
    message_count: int
    channels: list[str] = field(default_factory=list)
    last_channel: str = "widget"


@dataclass(frozen=True)
class SessionActivity:
    session_id: str
    tenant_id: int
    topic: str
    last_user_at: str
    last_user_id: int
    last_user_channel: str = "widget"


@dataclass(frozen=True)
class DialogueMemory:
    key: str
    value: str
    source: str
    confidence: float | None = None
    updated_at: str = ""


class DialogueStore:
    def __init__(self, db_path: Path) -> None:
        self._path = db_path
        self._lock = threading.RLock()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def reset_tenant(self, tenant_id: int) -> None:
        """Drop all dialogues and memories of one organization (sandbox reset)."""
        with self._lock, self._session() as conn:
            conn.execute("DELETE FROM chat_messages WHERE tenant_id = ?", (tenant_id,))
            conn.execute("DELETE FROM dialogue_memories WHERE tenant_id = ?", (tenant_id,))
            conn.execute("DELETE FROM chat_sessions WHERE tenant_id = ?", (tenant_id,))

    def get(self, session_id: str, *, tenant_id: int | None) -> Dialogue | None:
        clause, params = _tenant_sql(tenant_id)
        with self._lock, self._session() as conn:
            row = conn.execute(
                f"""
                SELECT id, tenant_id, topic, created_at, updated_at
                FROM chat_sessions
                WHERE id = ? AND {clause}
                """,
                (session_id, *params),
            ).fetchone()
            if row is None:
                return None
            messages = conn.execute(
                """
                SELECT id, role, content, sources_json, created_at, channel
                FROM chat_messages
                WHERE session_id = ?
                ORDER BY id
                """,
                (session_id,),
            ).fetchall()
        return _dialogue(row, messages)

    def record_exchange(
        self,
        session_id: str | None,
        *,
        tenant_id: int | None,
        user_text: str,
        answer_text: str,
        sources: list[dict] | None,
        topic: str,
        channel: str = "widget",
        return_ids: bool = False,
    ) -> str | tuple[str, int]:
        """Store both turns. Returns the session id, or ``(session_id, assistant_id)``."""
        channel = _clean_channel(channel)
        with self._lock, self._session() as conn:
            sid = _usable_id(conn, session_id, tenant_id)
            now = _now()
            existing = conn.execute("SELECT id FROM chat_sessions WHERE id = ?", (sid,)).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO chat_sessions (
                        id, tenant_id, created_at, updated_at, topic,
                        last_user_message_at, last_user_message_id, last_assistant_message_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 0, '')
                    """,
                    (sid, tenant_id, now, now, topic, now),
                )
            else:
                conn.execute(
                    """
                    UPDATE chat_sessions
                    SET updated_at = ?, topic = ?, last_user_message_at = ?
                    WHERE id = ?
                    """,
                    (now, topic, now, sid),
                )
            user_cursor = conn.execute(
                """
                INSERT INTO chat_messages (
                    session_id, tenant_id, role, content, sources_json, created_at, channel
                ) VALUES (?, ?, 'user', ?, '[]', ?, ?)
                """,
                (sid, tenant_id, user_text, now, channel),
            )
            assistant_cursor = conn.execute(
                """
                INSERT INTO chat_messages (
                    session_id, tenant_id, role, content, sources_json, created_at, channel
                ) VALUES (?, ?, 'assistant', ?, ?, ?, ?)
                """,
                (sid, tenant_id, answer_text, _sources_json(sources), now, channel),
            )
            conn.execute(
                """
                UPDATE chat_sessions
                SET last_user_message_id = ?, last_assistant_message_at = ?
                WHERE id = ?
                """,
                (int(user_cursor.lastrowid or 0), now, sid),
            )
            if return_ids:
                return sid, int(assistant_cursor.lastrowid or 0)
            return sid

    def record_user_message(
        self,
        session_id: str,
        *,
        tenant_id: int | None,
        text: str,
        channel: str = "widget",
        topic: str | None = None,
    ) -> int | None:
        """Store an inbound message without generating an assistant turn."""
        channel = _clean_channel(channel)
        now = _now()
        with self._lock, self._session() as conn:
            row = conn.execute("SELECT tenant_id FROM chat_sessions WHERE id = ?", (session_id,)).fetchone()
            if row is None:
                conn.execute(
                    """
                    INSERT INTO chat_sessions (
                        id, tenant_id, created_at, updated_at, topic,
                        last_user_message_at, last_user_message_id, last_assistant_message_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 0, '')
                    """,
                    (session_id, tenant_id, now, now, topic or "", now),
                )
            elif not _same_tenant(row["tenant_id"], tenant_id):
                return None
            cursor = conn.execute(
                """
                INSERT INTO chat_messages (
                    session_id, tenant_id, role, content, sources_json, created_at, channel
                ) VALUES (?, ?, 'user', ?, '[]', ?, ?)
                """,
                (session_id, tenant_id, text, now, channel),
            )
            conn.execute(
                """
                UPDATE chat_sessions
                SET updated_at = ?, topic = COALESCE(NULLIF(?, ''), topic),
                    last_user_message_at = ?, last_user_message_id = ?
                WHERE id = ?
                """,
                (now, topic or "", now, int(cursor.lastrowid or 0), session_id),
            )
            return int(cursor.lastrowid or 0)

    def record_assistant_message(
        self,
        session_id: str,
        *,
        tenant_id: int | None,
        text: str,
        channel: str = "widget",
        sources: list[dict] | None = None,
        topic: str | None = None,
    ) -> int | None:
        """Store a proactive assistant message (nudge, contact ask, MAX reply)."""
        channel = _clean_channel(channel)
        now = _now()
        with self._lock, self._session() as conn:
            row = conn.execute("SELECT tenant_id FROM chat_sessions WHERE id = ?", (session_id,)).fetchone()
            if row is None:
                conn.execute(
                    """
                    INSERT INTO chat_sessions (
                        id, tenant_id, created_at, updated_at, topic,
                        last_user_message_at, last_user_message_id, last_assistant_message_at
                    ) VALUES (?, ?, ?, ?, ?, '', 0, ?)
                    """,
                    (session_id, tenant_id, now, now, topic or "", now),
                )
            elif not _same_tenant(row["tenant_id"], tenant_id):
                return None
            cursor = conn.execute(
                """
                INSERT INTO chat_messages (
                    session_id, tenant_id, role, content, sources_json, created_at, channel
                ) VALUES (?, ?, 'assistant', ?, ?, ?, ?)
                """,
                (session_id, tenant_id, text, _sources_json(sources), now, channel),
            )
            conn.execute(
                """
                UPDATE chat_sessions
                SET updated_at = ?, last_assistant_message_at = ?,
                    topic = COALESCE(NULLIF(?, ''), topic)
                WHERE id = ?
                """,
                (now, now, topic or "", session_id),
            )
            return int(cursor.lastrowid or 0)

    def last_user_message(self, session_id: str, *, tenant_id: int | None) -> DialogueMessage | None:
        clause, params = _tenant_sql(tenant_id)
        with self._lock, self._session() as conn:
            row = conn.execute(
                f"""
                SELECT id, role, content, sources_json, created_at, channel
                FROM chat_messages
                WHERE session_id = ? AND role = 'user' AND {clause}
                ORDER BY id DESC LIMIT 1
                """,
                (session_id, *params),
            ).fetchone()
        return _message(row) if row is not None else None

    def last_message_id(self, session_id: str, *, channel: str | None = None) -> int:
        with self._lock, self._session() as conn:
            if channel:
                row = conn.execute(
                    "SELECT COALESCE(MAX(id), 0) AS last_id FROM chat_messages WHERE session_id = ? AND channel = ?",
                    (session_id, _clean_channel(channel)),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT COALESCE(MAX(id), 0) AS last_id FROM chat_messages WHERE session_id = ?",
                    (session_id,),
                ).fetchone()
        return int(row["last_id"] if row is not None else 0)

    def recent_sessions(self, *, since: str, limit: int = 200) -> list[SessionActivity]:
        limit = max(1, min(limit, 500))
        with self._lock, self._session() as conn:
            rows = conn.execute(
                """
                SELECT s.id, s.tenant_id, s.topic, s.last_user_message_at, s.last_user_message_id,
                       (
                           SELECT m.channel FROM chat_messages m
                           WHERE m.session_id = s.id AND m.role = 'user'
                           ORDER BY m.id DESC LIMIT 1
                       ) AS last_user_channel
                FROM chat_sessions s
                WHERE tenant_id IS NOT NULL
                  AND last_user_message_at != ''
                  AND last_user_message_at >= ?
                  AND last_user_message_id > 0
                ORDER BY last_user_message_at ASC
                LIMIT ?
                """,
                (since, limit),
            ).fetchall()
        return [
            SessionActivity(
                session_id=row["id"],
                tenant_id=int(row["tenant_id"]),
                topic=row["topic"] or "",
                last_user_at=row["last_user_message_at"],
                last_user_id=int(row["last_user_message_id"]),
                last_user_channel=_clean_channel(row["last_user_channel"]),
            )
            for row in rows
        ]

    def list_sessions(
        self,
        *,
        tenant_id: int | None,
        limit: int = 30,
        before: str | None = None,
        channel: str | None = None,
        updated_from: str | None = None,
        updated_to: str | None = None,
    ) -> tuple[list[DialogueSummary], str | None]:
        limit = max(1, min(limit, 100))
        clause, params = _tenant_sql(tenant_id, "s")
        channel = _clean_channel(channel) if channel else None
        sql = f"""
            SELECT s.id, s.created_at, s.updated_at,
                   (
                       SELECT m.content FROM chat_messages m
                       WHERE m.session_id = s.id AND m.role = 'user'
                       ORDER BY m.id LIMIT 1
                   ) AS preview,
                   (SELECT COUNT(*) FROM chat_messages m WHERE m.session_id = s.id) AS message_count,
                   (
                       SELECT GROUP_CONCAT(DISTINCT m.channel)
                       FROM chat_messages m WHERE m.session_id = s.id
                   ) AS channels,
                   (
                       SELECT m.channel FROM chat_messages m
                       WHERE m.session_id = s.id ORDER BY m.id DESC LIMIT 1
                   ) AS last_channel
            FROM chat_sessions s
            WHERE {clause}
        """
        args: list[object] = list(params)
        if channel:
            sql += " AND EXISTS (SELECT 1 FROM chat_messages m WHERE m.session_id = s.id AND m.channel = ?)"
            args.append(channel)
        # Period is interpreted as last activity.  julianday() avoids the
        # string-precision trap between "…:00+00:00" and "…:00.123456+00:00".
        if updated_from:
            sql += " AND julianday(s.updated_at) >= julianday(?)"
            args.append(updated_from)
        if updated_to:
            sql += " AND julianday(s.updated_at) <= julianday(?)"
            args.append(updated_to)
        cursor = _cursor(before)
        if cursor is not None:
            stamp, sid = cursor
            if sid:
                sql += " AND (s.updated_at < ? OR (s.updated_at = ? AND s.id < ?))"
                args.extend([stamp, stamp, sid])
            else:
                sql += " AND s.updated_at < ?"
                args.append(stamp)
        sql += " ORDER BY s.updated_at DESC, s.id DESC LIMIT ?"
        args.append(limit + 1)
        with self._lock, self._session() as conn:
            rows = conn.execute(sql, args).fetchall()
        has_more = len(rows) > limit
        page = rows[:limit]
        items = [
            DialogueSummary(
                session_id=row["id"],
                created_at=row["created_at"],
                updated_at=row["updated_at"],
                preview=_preview(row["preview"]),
                message_count=int(row["message_count"]),
                channels=_channels(row["channels"]),
                last_channel=_clean_channel(row["last_channel"]),
            )
            for row in page
        ]
        next_before = f"{page[-1]['updated_at']}|{page[-1]['id']}" if has_more and page else None
        return items, next_before

    def list_memories(
        self,
        session_id: str,
        *,
        tenant_id: int | None,
        limit: int = 20,
    ) -> list[DialogueMemory]:
        limit = max(1, min(limit, 50))
        with self._lock, self._session() as conn:
            if not self._session_belongs(conn, session_id, tenant_id):
                return []
            rows = conn.execute(
                """
                SELECT key, value, source, confidence, updated_at
                FROM dialogue_memories
                WHERE session_id = ?
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
                """,
                (session_id, limit),
            ).fetchall()
        return [
            DialogueMemory(
                key=row["key"],
                value=row["value"],
                source=row["source"],
                confidence=row["confidence"],
                updated_at=row["updated_at"],
            )
            for row in rows
        ]

    def upsert_memory(
        self,
        session_id: str,
        *,
        tenant_id: int | None,
        key: str,
        value: str,
        source: str = "extracted",
        confidence: float | None = None,
    ) -> DialogueMemory | None:
        key = key.strip()
        value = " ".join(value.strip().split())
        if not session_id or not key or not value:
            return None
        now = _now()
        with self._lock, self._session() as conn:
            if not self._session_belongs(conn, session_id, tenant_id):
                # Session may be created in the same turn after answer — allow insert if absent.
                exists = conn.execute("SELECT id FROM chat_sessions WHERE id = ?", (session_id,)).fetchone()
                if exists is None:
                    return None
            conn.execute(
                """
                INSERT INTO dialogue_memories (
                    tenant_id, session_id, key, value, source, confidence, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id, key) DO UPDATE SET
                    value = excluded.value,
                    source = excluded.source,
                    confidence = excluded.confidence,
                    updated_at = excluded.updated_at,
                    tenant_id = COALESCE(excluded.tenant_id, dialogue_memories.tenant_id)
                """,
                (tenant_id, session_id, key, value[:500], source, confidence, now),
            )
        return DialogueMemory(key=key, value=value[:500], source=source, confidence=confidence, updated_at=now)

    def _session_belongs(
        self,
        conn: sqlite3.Connection,
        session_id: str,
        tenant_id: int | None,
    ) -> bool:
        row = conn.execute("SELECT tenant_id FROM chat_sessions WHERE id = ?", (session_id,)).fetchone()
        if row is None:
            return False
        return _same_tenant(row["tenant_id"], tenant_id)

    @contextmanager
    def _session(self):
        conn = sqlite3.connect(self._path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init(self) -> None:
        with self._lock, self._session() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS chat_sessions (
                    id TEXT PRIMARY KEY,
                    tenant_id INTEGER,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    topic TEXT NOT NULL DEFAULT '',
                    last_user_message_at TEXT NOT NULL DEFAULT '',
                    last_user_message_id INTEGER NOT NULL DEFAULT 0,
                    last_assistant_message_at TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_chat_sessions_tenant_updated
                    ON chat_sessions (tenant_id, updated_at DESC);
                CREATE TABLE IF NOT EXISTS chat_messages (
                    id INTEGER PRIMARY KEY,
                    session_id TEXT NOT NULL REFERENCES chat_sessions(id),
                    tenant_id INTEGER,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    sources_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    channel TEXT NOT NULL DEFAULT 'widget'
                );
                CREATE INDEX IF NOT EXISTS idx_chat_messages_session
                    ON chat_messages (session_id, id);
                CREATE TABLE IF NOT EXISTS dialogue_memories (
                    id INTEGER PRIMARY KEY,
                    tenant_id INTEGER,
                    session_id TEXT NOT NULL,
                    key TEXT NOT NULL,
                    value TEXT NOT NULL,
                    source TEXT NOT NULL,
                    confidence REAL,
                    updated_at TEXT NOT NULL,
                    UNIQUE (session_id, key)
                );
                CREATE INDEX IF NOT EXISTS idx_dialogue_memories_session
                    ON dialogue_memories (session_id, updated_at DESC);
                """
            )
            session_columns = {row[1] for row in conn.execute("PRAGMA table_info(chat_sessions)")}
            for column, ddl in (
                ("last_user_message_at", "TEXT NOT NULL DEFAULT ''"),
                ("last_user_message_id", "INTEGER NOT NULL DEFAULT 0"),
                ("last_assistant_message_at", "TEXT NOT NULL DEFAULT ''"),
            ):
                if column not in session_columns:
                    conn.execute(f"ALTER TABLE chat_sessions ADD COLUMN {column} {ddl}")
            message_columns = {row[1] for row in conn.execute("PRAGMA table_info(chat_messages)")}
            if "channel" not in message_columns:
                conn.execute("ALTER TABLE chat_messages ADD COLUMN channel TEXT NOT NULL DEFAULT 'widget'")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_chat_messages_session_channel "
                "ON chat_messages (session_id, channel)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_chat_sessions_tenant_last_user "
                "ON chat_sessions (tenant_id, last_user_message_at)"
            )


def _tenant_sql(tenant_id: int | None, alias: str = "") -> tuple[str, tuple[object, ...]]:
    column = f"{alias}.tenant_id" if alias else "tenant_id"
    if tenant_id is None:
        return f"{column} IS NULL", ()
    return f"{column} = ?", (tenant_id,)


def _same_tenant(stored: int | None, requested: int | None) -> bool:
    return stored == requested


def _usable_id(conn: sqlite3.Connection, session_id: str | None, tenant_id: int | None) -> str:
    if session_id:
        row = conn.execute("SELECT tenant_id FROM chat_sessions WHERE id = ?", (session_id,)).fetchone()
        if row is None or _same_tenant(row["tenant_id"], tenant_id):
            return session_id
    return str(uuid.uuid4())


def _dialogue(row: sqlite3.Row, messages: list[sqlite3.Row]) -> Dialogue:
    return Dialogue(
        session_id=row["id"],
        tenant_id=row["tenant_id"],
        topic=row["topic"] or "",
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        messages=[
            _message(item)
            for item in messages
        ],
    )


def _message(row: sqlite3.Row) -> DialogueMessage:
    return DialogueMessage(
        id=int(row["id"] or 0),
        role=row["role"],
        content=row["content"],
        sources=_load_sources(row["sources_json"]),
        created_at=row["created_at"],
        channel=_clean_channel(row["channel"]),
    )


def _clean_channel(value: str | None) -> str:
    channel = (value or "").strip().lower()
    return channel if channel in {"widget", "max", "vk", "sms", "email"} else "widget"


def _channels(raw: str | None) -> list[str]:
    order = {"widget": 0, "max": 1, "vk": 2, "sms": 3, "email": 4}
    result: set[str] = set()
    for item in (raw or "").split(","):
        if item.strip():
            result.add(_clean_channel(item))
    return sorted(result, key=lambda channel: order.get(channel, 99))


def _load_sources(raw: str | None) -> list[dict]:
    if not raw:
        return []
    try:
        loaded = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(loaded, list):
        return []
    return [item for item in loaded if isinstance(item, dict)]


def _sources_json(sources: list[dict] | None) -> str:
    clean: list[dict] = []
    for item in sources or []:
        if isinstance(item, dict):
            clean.append({key: value for key, value in item.items() if isinstance(key, str)})
    return json.dumps(clean, ensure_ascii=False)


def _cursor(before: str | None) -> tuple[str, str] | None:
    if not before:
        return None
    stamp, separator, sid = before.partition("|")
    if not separator or not stamp or not sid:
        return (before, "")
    return stamp, sid


def _preview(text: str | None) -> str:
    compact = " ".join((text or "").split())
    if not compact:
        return "Без текста"
    if len(compact) <= 160:
        return compact
    return compact[:159].rstrip() + "…"


def _now() -> str:
    return datetime.now(UTC).isoformat()
