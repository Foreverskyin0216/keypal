"""Persistent outbox for scheduled chat messages and prompts."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DB_PATH = Path.home() / ".keypal" / "outbox.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS outbox (
    id TEXT PRIMARY KEY,
    channel TEXT NOT NULL,
    chat_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    due_at TEXT NOT NULL,
    status TEXT NOT NULL,
    recurrence TEXT NOT NULL DEFAULT 'none',
    created_at TEXT NOT NULL,
    last_error TEXT,
    metadata TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_outbox_due ON outbox(status, due_at);
"""


@dataclass
class ScheduledItem:
    id: str
    channel: str
    chat_id: str
    user_id: str
    kind: str  # "message" | "prompt"
    payload: str
    due_at: datetime
    status: str = "pending"
    recurrence: str = "none"  # none | daily | weekly
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    last_error: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_row(self) -> tuple[Any, ...]:
        return (
            self.id,
            self.channel,
            self.chat_id,
            self.user_id,
            self.kind,
            self.payload,
            self.due_at.astimezone(UTC).isoformat(),
            self.status,
            self.recurrence,
            self.created_at.astimezone(UTC).isoformat(),
            self.last_error,
            json.dumps(self.metadata, ensure_ascii=False),
        )

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> ScheduledItem:
        return cls(
            id=row["id"],
            channel=row["channel"],
            chat_id=row["chat_id"],
            user_id=row["user_id"],
            kind=row["kind"],
            payload=row["payload"],
            due_at=datetime.fromisoformat(row["due_at"]).astimezone(UTC),
            status=row["status"],
            recurrence=row["recurrence"],
            created_at=datetime.fromisoformat(row["created_at"]).astimezone(UTC),
            last_error=row["last_error"],
            metadata=json.loads(row["metadata"] or "{}"),
        )


class Outbox:
    """SQLite-backed schedule store.

    At-least-once delivery: an item stays pending until the scheduler marks it
    sent or failed, so a crash mid-dispatch can replay it.
    """

    def __init__(self, path: Path = DB_PATH) -> None:
        self._path = path
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.executescript(_SCHEMA)

    async def add(self, item: ScheduledItem) -> None:
        await asyncio.to_thread(self._add_sync, item)

    def _add_sync(self, item: ScheduledItem) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO outbox (id, channel, chat_id, user_id, kind, payload, due_at, status, "
                "recurrence, created_at, last_error, metadata) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                item.to_row(),
            )

    async def due(self, now: datetime | None = None) -> list[ScheduledItem]:
        return await asyncio.to_thread(self._due_sync, now or datetime.now(UTC))

    def _due_sync(self, now: datetime) -> list[ScheduledItem]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM outbox WHERE status = 'pending' AND due_at <= ? ORDER BY due_at",
                (now.astimezone(UTC).isoformat(),),
            ).fetchall()
        return [ScheduledItem.from_row(row) for row in rows]

    async def list(
        self,
        *,
        chat_id: str | None = None,
        user_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[ScheduledItem]:
        return await asyncio.to_thread(self._list_sync, chat_id, user_id, status, limit)

    def _list_sync(
        self,
        chat_id: str | None,
        user_id: str | None,
        status: str | None,
        limit: int,
    ) -> list[ScheduledItem]:
        clauses: list[str] = []
        params: list[Any] = []
        if chat_id is not None:
            clauses.append("chat_id = ?")
            params.append(chat_id)
        if user_id is not None:
            clauses.append("user_id = ?")
            params.append(user_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM outbox {where} ORDER BY due_at LIMIT ?",
                params,
            ).fetchall()
        return [ScheduledItem.from_row(row) for row in rows]

    async def cancel(self, item_id: str, *, chat_id: str | None = None) -> bool:
        return await asyncio.to_thread(self._cancel_sync, item_id, chat_id)

    def _cancel_sync(self, item_id: str, chat_id: str | None) -> bool:
        sql = "UPDATE outbox SET status = 'cancelled' WHERE id = ? AND status = 'pending'"
        params: list[Any] = [item_id]
        if chat_id is not None:
            sql += " AND chat_id = ?"
            params.append(chat_id)
        with self._lock, self._conn:
            cursor = self._conn.execute(sql, params)
        return cursor.rowcount > 0

    async def mark_sent(self, item_id: str) -> None:
        await asyncio.to_thread(self._update_status, item_id, "sent", None)

    async def mark_failed(self, item_id: str, error: str) -> None:
        await asyncio.to_thread(self._update_status, item_id, "failed", error[:1000])

    def _update_status(self, item_id: str, status: str, error: str | None) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE outbox SET status = ?, last_error = ? WHERE id = ?",
                (status, error, item_id),
            )

    async def reschedule(self, item_id: str, due_at: datetime) -> None:
        await asyncio.to_thread(self._reschedule_sync, item_id, due_at)

    def _reschedule_sync(self, item_id: str, due_at: datetime) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE outbox SET status = 'pending', due_at = ?, last_error = NULL WHERE id = ?",
                (due_at.astimezone(UTC).isoformat(), item_id),
            )

    async def pending_count(self, *, chat_id: str) -> int:
        return await asyncio.to_thread(self._pending_count_sync, chat_id)

    def _pending_count_sync(self, chat_id: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM outbox WHERE status = 'pending' AND chat_id = ?",
                (chat_id,),
            ).fetchone()
        return int(row["n"])

    def close(self) -> None:
        with self._lock:
            self._conn.close()


_outbox: Outbox | None = None


def get_outbox() -> Outbox:
    global _outbox
    if _outbox is None:
        _outbox = Outbox()
    return _outbox
