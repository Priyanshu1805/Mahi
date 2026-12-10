"""Task, step, approval, memory, and audit persistence."""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from app.core.errors import TaskStateError, UsageError
from app.memory.db import Database


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class TaskStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_FOR_APPROVAL = "waiting_for_approval"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class StepStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"


TERMINAL_TASK_STATUSES = frozenset(
    {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}
)

ALLOWED_TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
    TaskStatus.QUEUED: frozenset({TaskStatus.RUNNING, TaskStatus.CANCELLED, TaskStatus.FAILED}),
    TaskStatus.RUNNING: frozenset(
        {
            TaskStatus.WAITING_FOR_APPROVAL,
            TaskStatus.COMPLETED,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
        }
    ),
    TaskStatus.WAITING_FOR_APPROVAL: frozenset(
        {TaskStatus.RUNNING, TaskStatus.COMPLETED, TaskStatus.CANCELLED, TaskStatus.FAILED}
    ),
    TaskStatus.COMPLETED: frozenset(),
    TaskStatus.FAILED: frozenset(),
    TaskStatus.CANCELLED: frozenset(),
}


def _dumps(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, default=str)


def _loads(value: str | None) -> Any:
    if not value:
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


@dataclass(frozen=True)
class Task:
    id: str
    command: str
    workflow: str
    status: TaskStatus
    input_path: str | None
    footage_path: str | None
    output_dir: str | None
    plan: Any
    result: Any
    error: str | None
    created_at: str
    updated_at: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Task:
        return cls(
            id=row["id"],
            command=row["command"],
            workflow=row["workflow"],
            status=TaskStatus(row["status"]),
            input_path=row["input_path"],
            footage_path=row["footage_path"],
            output_dir=row["output_dir"],
            plan=_loads(row["plan_json"]),
            result=_loads(row["result_json"]),
            error=row["error"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "command": self.command,
            "workflow": self.workflow,
            "status": self.status.value,
            "input_path": self.input_path,
            "footage_path": self.footage_path,
            "output_dir": self.output_dir,
            "plan": self.plan,
            "result": self.result,
            "error": self.error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass
class TaskStore:
    db: Database

    def __post_init__(self) -> None:
        self.db.migrate()

    # ---------------------------------------------------------------- tasks
    def create_task(
        self,
        command: str,
        workflow: str,
        *,
        input_path: str | None = None,
        footage_path: str | None = None,
        output_dir: str | None = None,
    ) -> Task:
        task_id = f"T{datetime.now(UTC):%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
        now = utc_now()
        with self.db.connection() as conn:
            conn.execute(
                "INSERT INTO tasks (id, command, workflow, status, input_path, footage_path,"
                " output_dir, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    task_id,
                    command,
                    workflow,
                    TaskStatus.QUEUED.value,
                    input_path,
                    footage_path,
                    output_dir,
                    now,
                    now,
                ),
            )
        self.add_event(task_id, "info", "task_created", command)
        return self.get_task(task_id)

    def get_task(self, task_id: str) -> Task:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise UsageError(
                f"Unknown task '{task_id}'.",
                hint="Run 'mahi tasks list' to see task IDs.",
            )
        return Task.from_row(row)

    def list_tasks(
        self, *, limit: int = 20, status: TaskStatus | str | None = None
    ) -> list[Task]:
        query = "SELECT * FROM tasks"
        params: list[Any] = []
        if status is not None:
            query += " WHERE status = ?"
            params.append(TaskStatus(status).value)
        query += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        params.append(max(1, limit))
        with self.db.connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [Task.from_row(r) for r in rows]

    def set_status(
        self,
        task_id: str,
        status: TaskStatus | str,
        *,
        error: str | None = None,
        force: bool = False,
    ) -> Task:
        new_status = TaskStatus(status)
        current = self.get_task(task_id)
        if new_status == current.status:
            return current
        if not force and new_status not in ALLOWED_TRANSITIONS[current.status]:
            raise TaskStateError(
                f"Invalid task transition {current.status.value} -> {new_status.value}.",
                hint="Cancelled, completed, and failed tasks are final.",
            )
        with self.db.connection() as conn:
            conn.execute(
                "UPDATE tasks SET status = ?, error = COALESCE(?, error), updated_at = ?"
                " WHERE id = ?",
                (new_status.value, error, utc_now(), task_id),
            )
        self.add_event(task_id, "info", f"status_{new_status.value}", error)
        return self.get_task(task_id)

    def save_plan(self, task_id: str, plan: Any) -> None:
        with self.db.connection() as conn:
            conn.execute(
                "UPDATE tasks SET plan_json = ?, updated_at = ? WHERE id = ?",
                (_dumps(plan), utc_now(), task_id),
            )

    def save_result(self, task_id: str, result: Any) -> None:
        with self.db.connection() as conn:
            conn.execute(
                "UPDATE tasks SET result_json = ?, updated_at = ? WHERE id = ?",
                (_dumps(result), utc_now(), task_id),
            )

    def cancel(self, task_id: str) -> Task:
        task = self.get_task(task_id)
        if task.status in TERMINAL_TASK_STATUSES:
            raise TaskStateError(f"Task {task_id} is already {task.status.value}.")
        return self.set_status(task_id, TaskStatus.CANCELLED, error="Cancelled by user.")

    # ---------------------------------------------------------------- steps
    def start_step(
        self,
        task_id: str,
        step_index: int,
        name: str,
        *,
        role_id: str | None = None,
        payload: Any = None,
    ) -> int:
        now = utc_now()
        with self.db.connection() as conn:
            existing = conn.execute(
                "SELECT id, attempts FROM task_steps WHERE task_id = ? AND step_index = ?",
                (task_id, step_index),
            ).fetchone()
            if existing:
                conn.execute(
                    "UPDATE task_steps SET status = ?, input_json = ?, error = NULL,"
                    " attempts = attempts + 1, started_at = ?, finished_at = NULL,"
                    " name = ?, role_id = ? WHERE id = ?",
                    (
                        StepStatus.RUNNING.value,
                        _dumps(payload),
                        now,
                        name,
                        role_id,
                        existing["id"],
                    ),
                )
                return int(existing["id"])
            cursor = conn.execute(
                "INSERT INTO task_steps (task_id, step_index, name, role_id, status,"
                " input_json, attempts, started_at) VALUES (?,?,?,?,?,?,1,?)",
                (task_id, step_index, name, role_id, StepStatus.RUNNING.value, _dumps(payload), now),
            )
            return int(cursor.lastrowid)

    def finish_step(
        self,
        step_id: int,
        status: StepStatus | str,
        *,
        output: Any = None,
        error: str | None = None,
    ) -> None:
        with self.db.connection() as conn:
            conn.execute(
                "UPDATE task_steps SET status = ?, output_json = ?, error = ?,"
                " finished_at = ? WHERE id = ?",
                (StepStatus(status).value, _dumps(output), error, utc_now(), step_id),
            )

    def steps(self, task_id: str) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM task_steps WHERE task_id = ? ORDER BY step_index",
                (task_id,),
            ).fetchall()
        return [
            {
                "step_index": row["step_index"],
                "name": row["name"],
                "role_id": row["role_id"],
                "status": row["status"],
                "input": _loads(row["input_json"]),
                "output": _loads(row["output_json"]),
                "error": row["error"],
                "attempts": row["attempts"],
                "started_at": row["started_at"],
                "finished_at": row["finished_at"],
            }
            for row in rows
        ]

    def completed_step_indices(self, task_id: str) -> set[int]:
        return {
            step["step_index"]
            for step in self.steps(task_id)
            if step["status"] == StepStatus.COMPLETED.value
        }

    # ------------------------------------------------------------ agent runs
    def record_agent_run(
        self,
        *,
        task_id: str | None,
        role_id: str,
        model: str,
        status: str,
        prompt: str | None = None,
        raw_output: str | None = None,
        error: str | None = None,
        started_at: str | None = None,
    ) -> int:
        with self.db.connection() as conn:
            cursor = conn.execute(
                "INSERT INTO agent_runs (task_id, role_id, model, status, prompt,"
                " raw_output, error, started_at, finished_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    task_id,
                    role_id,
                    model,
                    status,
                    prompt,
                    raw_output,
                    error,
                    started_at or utc_now(),
                    utc_now(),
                ),
            )
            return int(cursor.lastrowid)

    # ------------------------------------------------------------- approvals
    def request_approval(self, task_id: str, kind: str = "publish") -> int:
        with self.db.connection() as conn:
            cursor = conn.execute(
                "INSERT INTO approvals (task_id, kind, status, requested_at)"
                " VALUES (?,?,?,?)",
                (task_id, kind, "pending", utc_now()),
            )
            approval_id = int(cursor.lastrowid)
        self.add_event(task_id, "info", "approval_requested", kind)
        return approval_id

    def decide_approval(
        self, task_id: str, decision: str, *, note: str | None = None
    ) -> dict[str, Any]:
        if decision not in {"approved", "rejected"}:
            raise UsageError("Decision must be 'approved' or 'rejected'.")
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT id FROM approvals WHERE task_id = ? AND status = 'pending'"
                " ORDER BY id DESC LIMIT 1",
                (task_id,),
            ).fetchone()
            if row is None:
                raise TaskStateError(
                    f"Task {task_id} has no pending approval request.",
                    hint="Run the task until it reaches waiting_for_approval.",
                )
            conn.execute(
                "UPDATE approvals SET status = ?, note = ?, decided_at = ? WHERE id = ?",
                (decision, note, utc_now(), row["id"]),
            )
        self.add_event(task_id, "info", f"approval_{decision}", note)
        return self.latest_approval(task_id) or {}

    def latest_approval(self, task_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM approvals WHERE task_id = ? ORDER BY id DESC LIMIT 1",
                (task_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "id": row["id"],
            "task_id": row["task_id"],
            "kind": row["kind"],
            "status": row["status"],
            "note": row["note"],
            "requested_at": row["requested_at"],
            "decided_at": row["decided_at"],
        }

    def is_approved(self, task_id: str) -> bool:
        approval = self.latest_approval(task_id)
        return bool(approval and approval["status"] == "approved")

    # ---------------------------------------------------------------- notes
    def add_note(
        self, *, kind: str, content: str, task_id: str | None = None, role_id: str | None = None
    ) -> int:
        with self.db.connection() as conn:
            cursor = conn.execute(
                "INSERT INTO memory_notes (task_id, role_id, kind, content, created_at)"
                " VALUES (?,?,?,?,?)",
                (task_id, role_id, kind, content, utc_now()),
            )
            return int(cursor.lastrowid)

    def notes(self, *, task_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        query = "SELECT * FROM memory_notes"
        params: list[Any] = []
        if task_id:
            query += " WHERE task_id = ?"
            params.append(task_id)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, limit))
        with self.db.connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    # --------------------------------------------------------------- events
    def add_event(
        self,
        task_id: str | None,
        level: str,
        event: str,
        detail: str | None = None,
    ) -> None:
        with self.db.connection() as conn:
            conn.execute(
                "INSERT INTO events (task_id, level, event, detail, created_at)"
                " VALUES (?,?,?,?,?)",
                (task_id, level, event, detail, utc_now()),
            )

    def events(
        self, *, task_id: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM events"
        params: list[Any] = []
        if task_id:
            query += " WHERE task_id = ?"
            params.append(task_id)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, limit))
        with self.db.connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]

