"""SQLite storage with versioned migrations (no external dependencies)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        1,
        """
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY,
            command TEXT NOT NULL,
            workflow TEXT NOT NULL,
            status TEXT NOT NULL,
            input_path TEXT,
            footage_path TEXT,
            output_dir TEXT,
            plan_json TEXT,
            result_json TEXT,
            error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE task_steps (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            step_index INTEGER NOT NULL,
            name TEXT NOT NULL,
            role_id TEXT,
            status TEXT NOT NULL,
            input_json TEXT,
            output_json TEXT,
            error TEXT,
            attempts INTEGER NOT NULL DEFAULT 0,
            started_at TEXT,
            finished_at TEXT,
            UNIQUE(task_id, step_index)
        );
        CREATE INDEX idx_task_steps_task ON task_steps(task_id);

        CREATE TABLE agent_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT REFERENCES tasks(id) ON DELETE CASCADE,
            role_id TEXT NOT NULL,
            model TEXT,
            status TEXT NOT NULL,
            prompt TEXT,
            raw_output TEXT,
            error TEXT,
            started_at TEXT,
            finished_at TEXT
        );
        CREATE INDEX idx_agent_runs_task ON agent_runs(task_id);

        CREATE TABLE approvals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            kind TEXT NOT NULL,
            status TEXT NOT NULL,
            note TEXT,
            requested_at TEXT NOT NULL,
            decided_at TEXT
        );
        CREATE INDEX idx_approvals_task ON approvals(task_id);

        CREATE TABLE memory_notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT,
            role_id TEXT,
            kind TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_memory_task ON memory_notes(task_id);

        CREATE TABLE events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT,
            level TEXT NOT NULL,
            event TEXT NOT NULL,
            detail TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_events_task ON events(task_id);

        CREATE TABLE scheduled_jobs (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            command TEXT NOT NULL,
            interval_minutes INTEGER,
            daily_at TEXT,
            enabled INTEGER NOT NULL DEFAULT 1,
            next_run_at TEXT,
            last_run_at TEXT,
            last_status TEXT,
            last_task_id TEXT,
            created_at TEXT NOT NULL
        );
        """,
    ),
    (
        2,
        """
        CREATE TABLE long_term_memory (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL DEFAULT 'fact',
            text TEXT NOT NULL,
            tags TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT 'user',
            created_at TEXT NOT NULL,
            last_used_at TEXT
        );
        CREATE INDEX idx_long_term_memory_created ON long_term_memory(created_at);
        """,
    ),
)


class Database:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def migrate(self) -> int:
        with self.connection() as conn:
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            for target, script in MIGRATIONS:
                if target <= version:
                    continue
                conn.executescript(script)
                conn.execute(f"PRAGMA user_version = {target}")
                version = target
            return version

    def schema_version(self) -> int:
        with self.connection() as conn:
            return int(conn.execute("PRAGMA user_version").fetchone()[0])
