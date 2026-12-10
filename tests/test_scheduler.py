"""Local scheduler tests with an injected clock."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.core.errors import UsageError
from app.memory.db import Database
from app.scheduler.jobs import Scheduler, next_run

NOW = datetime(2026, 1, 1, 9, 0, tzinfo=UTC)


def make_scheduler(tmp_path: Path, runner=None):
    db = Database(tmp_path / "mahi.db")
    db.migrate()
    calls: list[str] = []

    def default_runner(command: str) -> str:
        calls.append(command)
        return f"T{len(calls)}"

    scheduler = Scheduler(db, runner or default_runner, clock=lambda: NOW, sleeper=lambda _s: None)
    return scheduler, calls


def test_next_run_interval_and_daily() -> None:
    assert next_run(interval_minutes=10, daily_at=None, now=NOW).hour == 9
    assert next_run(interval_minutes=10, daily_at=None, now=NOW).minute == 10
    today = next_run(interval_minutes=None, daily_at="10:00", now=NOW)
    assert (today.hour, today.minute) == (10, 0)
    tomorrow = next_run(interval_minutes=None, daily_at="08:00", now=NOW)
    assert tomorrow.day == 2


def test_add_list_and_remove(tmp_path: Path) -> None:
    scheduler, _ = make_scheduler(tmp_path)
    job = scheduler.add("daily-reel", "Create a reel", interval_minutes=30)
    assert job.interval_minutes == 30
    assert job.next_run_at.startswith("2026-01-01T09:30")
    assert [item.name for item in scheduler.list()] == ["daily-reel"]
    scheduler.remove("daily-reel")
    assert scheduler.list() == []
    with pytest.raises(UsageError):
        scheduler.remove("missing")


def test_schedule_validation(tmp_path: Path) -> None:
    scheduler, _ = make_scheduler(tmp_path)
    with pytest.raises(UsageError):
        scheduler.add("bad", "x")
    with pytest.raises(UsageError):
        scheduler.add("bad", "x", interval_minutes=5, daily_at="10:00")
    with pytest.raises(UsageError):
        scheduler.add("bad", "x", interval_minutes=0)
    with pytest.raises(UsageError):
        scheduler.add("bad", "x", daily_at="25:99")
    scheduler.add("dup", "x", interval_minutes=5)
    with pytest.raises(UsageError):
        scheduler.add("dup", "y", interval_minutes=5)


def test_due_and_run_due(tmp_path: Path) -> None:
    scheduler, calls = make_scheduler(tmp_path)
    scheduler.add("job", "Create a reel", interval_minutes=10)

    assert scheduler.due(NOW) == []
    outcomes = scheduler.run_due(datetime(2026, 1, 1, 9, 11, tzinfo=UTC))
    assert len(outcomes) == 1
    assert outcomes[0]["status"] == "completed"
    assert outcomes[0]["task_id"] == "T1"
    assert calls == ["Create a reel"]

    job = scheduler.get("job")
    assert job.last_status == "completed"
    assert job.next_run_at.startswith("2026-01-01T09:21")
    assert scheduler.run_due(datetime(2026, 1, 1, 9, 11, tzinfo=UTC)) == []


def test_failed_job_is_recorded(tmp_path: Path) -> None:
    def failing(_command: str) -> str:
        raise RuntimeError("model offline")

    scheduler, _ = make_scheduler(tmp_path, runner=failing)
    scheduler.add("job", "Create a reel", interval_minutes=1)
    outcomes = scheduler.run_due(datetime(2026, 1, 1, 9, 5, tzinfo=UTC))
    assert outcomes[0]["status"] == "failed"
    assert "model offline" in outcomes[0]["error"]
    assert scheduler.get("job").last_status == "failed"


def test_run_forever_bounded(tmp_path: Path) -> None:
    scheduler, _ = make_scheduler(tmp_path)
    scheduler.add("job", "Create a reel", interval_minutes=1)
    ticks: list[list[dict]] = []
    scheduler.run_forever(max_iterations=2, on_tick=ticks.append)
    assert len(ticks) == 2
