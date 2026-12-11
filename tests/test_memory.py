"""SQLite task lifecycle, persistence, approvals, and audit tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.core.errors import TaskStateError, UsageError
from app.memory.db import Database
from app.memory.tasks import StepStatus, TaskStatus, TaskStore


def test_migrations_are_idempotent(tmp_path: Path) -> None:
    db = Database(tmp_path / "mahi.db")
    assert db.migrate() == 2
    assert db.migrate() == 2
    assert db.schema_version() == 2


def test_task_persists_across_reopen(tmp_path: Path) -> None:
    path = tmp_path / "mahi.db"
    store = TaskStore(Database(path))
    task = store.create_task("Create a reel", "content", footage_path="input/clip.mp4")
    store.set_status(task.id, TaskStatus.RUNNING)
    store.save_plan(task.id, {"steps": [1, 2]})
    store.save_result(task.id, {"status": "running"})

    reopened = TaskStore(Database(path))
    loaded = reopened.get_task(task.id)
    assert loaded.status == TaskStatus.RUNNING
    assert loaded.footage_path == "input/clip.mp4"
    assert loaded.plan == {"steps": [1, 2]}
    assert loaded.result == {"status": "running"}


def test_invalid_transition_rejected(tmp_path: Path) -> None:
    store = TaskStore(Database(tmp_path / "mahi.db"))
    task = store.create_task("x", "content")
    store.set_status(task.id, TaskStatus.RUNNING)
    store.set_status(task.id, TaskStatus.COMPLETED)
    with pytest.raises(TaskStateError):
        store.set_status(task.id, TaskStatus.RUNNING)


def test_unknown_task_is_actionable(tmp_path: Path) -> None:
    store = TaskStore(Database(tmp_path / "mahi.db"))
    with pytest.raises(UsageError) as excinfo:
        store.get_task("T-missing")
    assert "mahi tasks list" in (excinfo.value.hint or "")


def test_steps_retry_increments_attempts(tmp_path: Path) -> None:
    store = TaskStore(Database(tmp_path / "mahi.db"))
    task = store.create_task("x", "content")
    store.set_status(task.id, TaskStatus.RUNNING)
    first = store.start_step(task.id, 2, "research", role_id="A02", payload={"a": 1})
    store.finish_step(first, StepStatus.FAILED, error="boom")
    second = store.start_step(task.id, 2, "research", role_id="A02", payload={"a": 2})
    store.finish_step(second, StepStatus.COMPLETED, output={"ok": True})

    assert first == second
    steps = store.steps(task.id)
    assert len(steps) == 1
    assert steps[0]["attempts"] == 2
    assert steps[0]["status"] == "completed"
    assert steps[0]["output"] == {"ok": True}
    assert steps[0]["error"] is None


def test_approval_flow_and_audit(tmp_path: Path) -> None:
    store = TaskStore(Database(tmp_path / "mahi.db"))
    task = store.create_task("x", "content")
    store.set_status(task.id, TaskStatus.RUNNING)
    store.set_status(task.id, TaskStatus.WAITING_FOR_APPROVAL)
    assert store.is_approved(task.id) is False
    store.request_approval(task.id, "publish")
    decided = store.decide_approval(task.id, "approved", note="looks good")
    assert decided["status"] == "approved"
    assert store.is_approved(task.id) is True

    events = {event["event"] for event in store.events(task_id=task.id)}
    assert "task_created" in events
    assert "approval_requested" in events
    assert "approval_approved" in events


def test_reject_requires_pending_approval(tmp_path: Path) -> None:
    store = TaskStore(Database(tmp_path / "mahi.db"))
    task = store.create_task("x", "content")
    with pytest.raises(TaskStateError):
        store.decide_approval(task.id, "rejected")


def test_cancel_is_final(tmp_path: Path) -> None:
    store = TaskStore(Database(tmp_path / "mahi.db"))
    task = store.create_task("x", "content")
    store.cancel(task.id)
    with pytest.raises(TaskStateError):
        store.cancel(task.id)
    with pytest.raises(TaskStateError):
        store.set_status(task.id, TaskStatus.RUNNING)


def test_notes_and_filters(tmp_path: Path) -> None:
    store = TaskStore(Database(tmp_path / "mahi.db"))
    task = store.create_task("x", "content")
    store.add_note(task_id=task.id, role_id="A02", kind="step_2", content="note")
    store.add_note(kind="global", content="other")
    assert len(store.notes(task_id=task.id)) == 1
    assert len(store.notes()) == 2
    assert store.list_tasks(status="queued")[0].id == task.id
    assert store.list_tasks(status=TaskStatus.COMPLETED) == []
