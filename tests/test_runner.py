"""Agent runner: schema validation, bounded retries, tool runs, audit records."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.agents.registry import AgentRegistry
from app.agents.runner import AgentRunner, extract_json
from app.core.errors import LlmBadResponse, SchemaValidationError
from app.llm.ollama import OllamaClient
from app.memory.db import Database
from app.memory.tasks import TaskStatus, TaskStore
from tests.conftest import FakeOllama

SCRIPT_INPUT = {
    "brief": "30s reel on grind size.",
    "angle": "Fix sour shots",
    "duration_seconds": 30,
    "tone": "friendly",
}


def make_runner(
    registry: AgentRegistry, server: FakeOllama, store: TaskStore | None = None
) -> AgentRunner:
    llm = OllamaClient(server.url, "qwen2.5:3b", timeout_s=5, retries=0)
    return AgentRunner(registry, llm, store, sleeper=lambda _seconds: None)


def test_extract_json_handles_code_fences() -> None:
    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('Here you go: {"a": 2} thanks') == {"a": 2}
    with pytest.raises(LlmBadResponse):
        extract_json("no json here")


def test_valid_output_is_accepted_and_recorded(
    registry: AgentRegistry, fake_ollama: FakeOllama, tmp_path: Path
) -> None:
    store = TaskStore(Database(tmp_path / "mahi.db"))
    task = store.create_task("x", "content")
    store.set_status(task.id, TaskStatus.RUNNING)
    runner = make_runner(registry, fake_ollama, store)

    result = runner.run("A09", SCRIPT_INPUT, task_id=task.id)
    assert result.attempts == 1
    assert result.output["narration"]
    assert result.output["estimated_duration_seconds"] == 8
    assert store.steps(task.id) == []

    with store.db.connection() as conn:
        runs = conn.execute("SELECT * FROM agent_runs").fetchall()
    assert len(runs) == 1
    assert runs[0]["status"] == "success"
    assert runs[0]["role_id"] == "A09"


def test_schema_failure_retries_once_then_succeeds(
    registry: AgentRegistry, tmp_path: Path
) -> None:
    server = FakeOllama(schema_break_times=1).start()
    try:
        runner = make_runner(registry, server)
        result = runner.run("A09", SCRIPT_INPUT)
        assert result.attempts == 2
        assert len(server.requests) == 2
    finally:
        server.stop()


def test_invalid_output_fails_after_bounded_retries(
    registry: AgentRegistry, tmp_path: Path
) -> None:
    server = FakeOllama(schema_break_times=5).start()
    try:
        store = TaskStore(Database(tmp_path / "mahi.db"))
        runner = make_runner(registry, server, store)
        with pytest.raises(SchemaValidationError) as excinfo:
            runner.run("A09", SCRIPT_INPUT)
        assert "A09" in excinfo.value.message
        with store.db.connection() as conn:
            runs = conn.execute("SELECT status FROM agent_runs").fetchall()
        assert [row["status"] for row in runs] == ["failed"]
    finally:
        server.stop()


def test_invalid_input_never_calls_model(
    registry: AgentRegistry, fake_ollama: FakeOllama
) -> None:
    runner = make_runner(registry, fake_ollama)
    with pytest.raises(SchemaValidationError):
        runner.run("A09", {"brief": "missing fields"})
    assert fake_ollama.requests == []


def test_tool_run_validates_output(registry: AgentRegistry, tmp_path: Path) -> None:
    store = TaskStore(Database(tmp_path / "mahi.db"))
    server = FakeOllama().start()
    try:
        runner = make_runner(registry, server, store)
        payload = {
            "source_file": "input/clip.mp4",
            "operations": ["trim"],
            "profile": "vertical_720",
        }
        with pytest.raises(SchemaValidationError) as excinfo:
            runner.run_tool("A15", payload, lambda _payload: {"wrong": True})
        assert "A15 output" in excinfo.value.message
    finally:
        server.stop()


def test_tool_failure_is_recorded(registry: AgentRegistry, tmp_path: Path) -> None:
    store = TaskStore(Database(tmp_path / "mahi.db"))
    server = FakeOllama().start()
    try:
        runner = make_runner(registry, server, store)

        def boom(_payload):
            raise RuntimeError("render failed")

        with pytest.raises(RuntimeError):
            runner.run_tool(
                "A14",
                {"narration": "hello", "tts_available": False},
                boom,
            )
        with store.db.connection() as conn:
            runs = conn.execute("SELECT status, model FROM agent_runs").fetchall()
        assert runs[0]["status"] == "failed"
        assert runs[0]["model"] == "tool"
    finally:
        server.stop()
