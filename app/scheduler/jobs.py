"""Local scheduler backed by SQLite. Jobs run only while the PC and MAHI are on."""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from app.core.errors import UsageError
from app.memory.db import Database
from app.memory.tasks import utc_now


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


@dataclass(frozen=True)
class Job:
    id: str
    name: str
    command: str
    interval_minutes: int | None
    daily_at: str | None
    enabled: bool
    next_run_at: str | None
    last_run_at: str | None
    last_status: str | None
    last_task_id: str | None
    created_at: str

    @classmethod
    def from_row(cls, row: Any) -> Job:
        return cls(
            id=row["id"],
            name=row["name"],
            command=row["command"],
            interval_minutes=row["interval_minutes"],
            daily_at=row["daily_at"],
            enabled=bool(row["enabled"]),
            next_run_at=row["next_run_at"],
            last_run_at=row["last_run_at"],
            last_status=row["last_status"],
            last_task_id=row["last_task_id"],
            created_at=row["created_at"],
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "command": self.command,
            "interval_minutes": self.interval_minutes,
            "daily_at": self.daily_at,
            "enabled": self.enabled,
            "next_run_at": self.next_run_at,
            "last_run_at": self.last_run_at,
            "last_status": self.last_status,
            "last_task_id": self.last_task_id,
        }


def next_run(
    *,
    interval_minutes: int | None,
    daily_at: str | None,
    now: datetime,
) -> datetime:
    if interval_minutes:
        return now + timedelta(minutes=interval_minutes)
    if daily_at:
        try:
            hour_text, minute_text = daily_at.split(":")
            hour, minute = int(hour_text), int(minute_text)
        except (ValueError, AttributeError) as exc:
            raise UsageError(
                f"Invalid daily time '{daily_at}'.", hint="Use 24-hour HH:MM, e.g. 18:30."
            ) from exc
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise UsageError(f"Invalid daily time '{daily_at}'.", hint="Use 24-hour HH:MM.")
        candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if candidate <= now:
            candidate += timedelta(days=1)
        return candidate
    raise UsageError("A schedule needs either an interval or a daily time.")


class Scheduler:
    def __init__(
        self,
        db: Database,
        runner: Callable[[str], str],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now().astimezone(),
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.db = db
        self.runner = runner
        self._clock = clock
        self._sleep = sleeper

    # ------------------------------------------------------------- storage
    def add(
        self,
        name: str,
        command: str,
        *,
        interval_minutes: int | None = None,
        daily_at: str | None = None,
    ) -> Job:
        if not name.strip() or not command.strip():
            raise UsageError("Job name and command are required.")
        if (interval_minutes is None) == (daily_at is None):
            raise UsageError(
                "Provide exactly one schedule: --every MINUTES or --daily HH:MM."
            )
        if interval_minutes is not None and interval_minutes < 1:
            raise UsageError("--every must be at least 1 minute.")
        now = self._clock()
        run_at = next_run(interval_minutes=interval_minutes, daily_at=daily_at, now=now)
        job_id = f"J{uuid.uuid4().hex[:8]}"
        with self.db.connection() as conn:
            try:
                conn.execute(
                    "INSERT INTO scheduled_jobs (id, name, command, interval_minutes,"
                    " daily_at, enabled, next_run_at, created_at) VALUES (?,?,?,?,?,1,?,?)",
                    (
                        job_id,
                        name.strip(),
                        command.strip(),
                        interval_minutes,
                        daily_at,
                        run_at.isoformat(timespec="seconds"),
                        utc_now(),
                    ),
                )
            except Exception as exc:
                if "UNIQUE" in str(exc):
                    raise UsageError(f"A job named '{name}' already exists.") from exc
                raise
        return self.get(name)

    def list(self) -> list[Job]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM scheduled_jobs ORDER BY created_at, name"
            ).fetchall()
        return [Job.from_row(row) for row in rows]

    def get(self, name: str) -> Job:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM scheduled_jobs WHERE name = ?", (name,)
            ).fetchone()
        if row is None:
            raise UsageError(f"Unknown job '{name}'.", hint="Run 'mahi schedule list'.")
        return Job.from_row(row)

    def remove(self, name: str) -> None:
        with self.db.connection() as conn:
            cursor = conn.execute("DELETE FROM scheduled_jobs WHERE name = ?", (name,))
            if cursor.rowcount == 0:
                raise UsageError(f"Unknown job '{name}'.", hint="Run 'mahi schedule list'.")

    # ------------------------------------------------------------ execution
    def due(self, now: datetime | None = None) -> list[Job]:
        moment = now or self._clock()
        result = []
        for job in self.list():
            run_at = _parse_dt(job.next_run_at)
            if job.enabled and run_at is not None and run_at <= moment:
                result.append(job)
        return result

    def run_due(self, now: datetime | None = None) -> list[dict[str, Any]]:
        moment = now or self._clock()
        outcomes: list[dict[str, Any]] = []
        for job in self.due(moment):
            task_id: str | None = None
            status = "completed"
            error: str | None = None
            try:
                task_id = self.runner(job.command)
            except Exception as exc:  # noqa: BLE001 - job isolation
                status = "failed"
                error = str(exc)
            run_at = next_run(
                interval_minutes=job.interval_minutes,
                daily_at=job.daily_at,
                now=moment,
            )
            with self.db.connection() as conn:
                conn.execute(
                    "UPDATE scheduled_jobs SET last_run_at = ?, last_status = ?,"
                    " last_task_id = ?, next_run_at = ? WHERE id = ?",
                    (
                        utc_now(),
                        status,
                        task_id,
                        run_at.isoformat(timespec="seconds"),
                        job.id,
                    ),
                )
            outcomes.append(
                {
                    "job": job.name,
                    "status": status,
                    "task_id": task_id,
                    "error": error,
                    "next_run_at": run_at.isoformat(timespec="seconds"),
                }
            )
        return outcomes

    def run_forever(
        self,
        *,
        poll_seconds: int = 30,
        max_iterations: int | None = None,
        on_tick: Callable[[list[dict[str, Any]]], None] | None = None,
    ) -> None:
        iterations = 0
        while max_iterations is None or iterations < max_iterations:
            outcomes = self.run_due()
            if on_tick:
                on_tick(outcomes)
            iterations += 1
            self._sleep(poll_seconds)
