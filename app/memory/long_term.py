"""Long-term memory: explicit facts and preferences, stored in SQLite."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.core.errors import UsageError
from app.memory.db import Database
from app.memory.tasks import utc_now

_WORD = re.compile(r"[a-zA-Z0-9\u0900-\u097F]{2,}")


def _tokens(text: str) -> set[str]:
    return {word.lower() for word in _WORD.findall(str(text or ""))}


@dataclass(frozen=True)
class Memory:
    id: int
    kind: str
    text: str
    tags: tuple[str, ...]
    source: str
    created_at: str
    last_used_at: str | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "text": self.text,
            "tags": list(self.tags),
            "source": self.source,
            "created_at": self.created_at,
            "last_used_at": self.last_used_at,
        }


class MemoryStore:
    def __init__(self, db: Database) -> None:
        self.db = db
        self.db.migrate()

    def remember(
        self,
        text: str,
        *,
        kind: str = "fact",
        tags: tuple[str, ...] | list[str] = (),
        source: str = "user",
    ) -> Memory:
        cleaned = " ".join(str(text or "").split())
        if not cleaned:
            raise UsageError("Memory text is empty.")
        tag_text = ",".join(
            sorted({str(tag).strip().lower() for tag in tags if str(tag).strip()})
        )
        now = utc_now()
        with self.db.connection() as conn:
            cursor = conn.execute(
                "INSERT INTO long_term_memory (kind, text, tags, source, created_at)"
                " VALUES (?,?,?,?,?)",
                (kind.strip() or "fact", cleaned, tag_text, source, now),
            )
            memory_id = int(cursor.lastrowid)
        return self.get(memory_id)

    def get(self, memory_id: int) -> Memory:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM long_term_memory WHERE id = ?", (int(memory_id),)
            ).fetchone()
        if row is None:
            raise UsageError(f"Unknown memory id '{memory_id}'.")
        return self._row(row)

    def list(self, *, limit: int = 50, kind: str | None = None) -> list[Memory]:
        query = "SELECT * FROM long_term_memory"
        params: list[Any] = []
        if kind:
            query += " WHERE kind = ?"
            params.append(kind)
        query += " ORDER BY created_at DESC, id DESC LIMIT ?"
        params.append(max(1, min(500, int(limit))))
        with self.db.connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [self._row(row) for row in rows]

    def recall(self, query: str, *, limit: int = 5) -> list[Memory]:
        wanted = _tokens(query)
        if not wanted:
            return self.list(limit=limit)
        with self.db.connection() as conn:
            rows = conn.execute("SELECT * FROM long_term_memory").fetchall()
        scored: list[tuple[float, Memory]] = []
        for row in rows:
            memory = self._row(row)
            haystack = _tokens(memory.text + " " + " ".join(memory.tags) + " " + memory.kind)
            overlap = len(wanted & haystack)
            if overlap:
                score = overlap / len(wanted)
                if query.lower() in memory.text.lower():
                    score += 0.5
                scored.append((score, memory))
        scored.sort(key=lambda item: (item[0], item[1].created_at), reverse=True)
        selected = [memory for _score, memory in scored[: max(1, limit)]]
        if selected:
            now = utc_now()
            with self.db.connection() as conn:
                conn.executemany(
                    "UPDATE long_term_memory SET last_used_at = ? WHERE id = ?",
                    [(now, memory.id) for memory in selected],
                )
            selected = [self.get(memory.id) for memory in selected]
        return selected

    def forget(self, memory_id: int) -> None:
        with self.db.connection() as conn:
            cursor = conn.execute(
                "DELETE FROM long_term_memory WHERE id = ?", (int(memory_id),)
            )
            if cursor.rowcount == 0:
                raise UsageError(f"Unknown memory id '{memory_id}'.")

    @staticmethod
    def _row(row: Any) -> Memory:
        tags = tuple(tag for tag in str(row["tags"] or "").split(",") if tag)
        return Memory(
            id=int(row["id"]),
            kind=str(row["kind"]),
            text=str(row["text"]),
            tags=tags,
            source=str(row["source"]),
            created_at=str(row["created_at"]),
            last_used_at=row["last_used_at"],
        )
