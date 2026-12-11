"""End-to-end sequential workflow tests (fake Ollama server + real FFmpeg)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.core.config import Settings
from app.core.errors import (
    ApprovalRequired,
    LlmUnavailable,
    TaskStateError,
)
from app.core.orchestrator import Orchestrator
from app.llm.ollama import OllamaClient
from app.memory.tasks import TaskStatus
from app.workflows.content_pipeline import PipelineOptions
from tests.conftest import FakeOllama

SOURCE_NOTE = "user note: finer grind slows the shot"


def build(settings: Settings, server: FakeOllama) -> Orchestrator:
    llm = OllamaClient(server.url, "qwen2.5:3b", timeout_s=5, retries=0)
    return Orchestrator(settings, llm=llm, progress=lambda _message: None)


def test_full_workflow_pauses_then_exports(
    settings: Settings, fake_ollama: FakeOllama, clip_in_input: Path
) -> None:
    orchestrator = build(settings, fake_ollama)
    task = orchestrator.create_task("Create a reel about grind size", footage=clip_in_input)
    options = PipelineOptions(
        footage=clip_in_input,
        sources=(SOURCE_NOTE,),
        profile="vertical_720",
    )
    outcome = orchestrator.run_task(task.id, options)

    assert outcome.paused is True
    assert outcome.status == "waiting_for_approval"
    assert outcome.task.status == TaskStatus.WAITING_FOR_APPROVAL
    assert outcome.report_path.is_file()

    steps = {step["step_index"]: step for step in orchestrator.store.steps(task.id)}
    for index in range(1, 12):
        assert steps[index]["status"] == "completed", index
    assert 12 not in steps

    task_dir = settings.output_dir / task.id
    draft = task_dir / "draft.mp4"
    captions = task_dir / "captions.srt"
    assert draft.is_file() and draft.stat().st_size > 0
    assert captions.is_file()
    assert steps[9]["output"]["transcription_performed"] is False
    assert steps[10]["output"]["passed"] is True

    result = outcome.result
    assert result["artifacts"]["video"].endswith("draft.mp4")
    assert result["artifacts"]["subtitles"].endswith("captions.srt")
    assert any("Live web research" in item for item in result["limitations"])
    assert orchestrator.store.is_approved(task.id) is False

    with pytest.raises(ApprovalRequired):
        orchestrator.export_package(
            task.id, video_path=draft, caption="caption", require_approval=True
        )

    approved = orchestrator.approve_task(task.id, note="looks good")
    assert approved.task.status == TaskStatus.COMPLETED
    package = task_dir / "package"
    assert package.is_dir()
    names = {path.name for path in package.iterdir()}
    assert {"final.mp4", "caption.txt", "hashtags.txt", "metadata.json", "publishing_checklist.md"} <= names
    metadata = json.loads((package / "metadata.json").read_text(encoding="utf-8"))
    assert metadata["published"] is False
    assert metadata["approved_by_user"] is True
    assert metadata["validation"]["has_video"] is True

    report = approved.report_path.read_text(encoding="utf-8")
    assert "Truthfulness note" in report
    assert "completed" in report


def test_workflow_without_footage_is_honest(
    settings: Settings, fake_ollama: FakeOllama
) -> None:
    orchestrator = build(settings, fake_ollama)
    task = orchestrator.create_task("Create a reel", footage=None)
    outcome = orchestrator.run_task(task.id, PipelineOptions(footage=None, sources=(SOURCE_NOTE,)))
    assert outcome.paused is True

    steps = {step["step_index"]: step for step in orchestrator.store.steps(task.id)}
    assert steps[8]["status"] == "skipped"
    assert "no video" in steps[8]["output"]["reason"].lower()

    approved = orchestrator.approve_task(task.id)
    assert approved.task.status == TaskStatus.COMPLETED
    steps = {step["step_index"]: step for step in orchestrator.store.steps(task.id)}
    assert steps[12]["status"] == "skipped"
    assert any("No MP4 was rendered" in item for item in approved.result["limitations"])
    assert "video" not in approved.result["artifacts"]
    assert approved.result["artifacts"]["subtitles"].endswith("captions.srt")


def test_llm_unavailable_fails_cleanly(settings: Settings) -> None:
    llm = OllamaClient("http://127.0.0.1:1", "qwen2.5:3b", timeout_s=1, retries=0)
    orchestrator = Orchestrator(settings, llm=llm, progress=lambda _message: None)
    task = orchestrator.create_task("Create a reel")
    with pytest.raises(LlmUnavailable) as excinfo:
        orchestrator.run_task(task.id, PipelineOptions())
    assert "Cannot reach Ollama" in excinfo.value.message

    stored = orchestrator.store.get_task(task.id)
    assert stored.status == TaskStatus.FAILED
    assert stored.error
    steps = orchestrator.store.steps(task.id)
    assert any(step["status"] == "failed" for step in steps)
    report = settings.output_dir / task.id / "report.md"
    assert report.is_file()
    assert "Cannot reach Ollama" in report.read_text(encoding="utf-8")


def test_ungrounded_research_notes_are_discarded(settings: Settings) -> None:
    server = FakeOllama(notes_source="https://invented.example/2026-trends").start()
    try:
        orchestrator = build(settings, server)
        task = orchestrator.create_task("Create a reel")
        outcome = orchestrator.run_task(task.id, PipelineOptions())
        steps = {step["step_index"]: step for step in orchestrator.store.steps(task.id)}
        assert steps[2]["output"]["notes"] == []
        assert any(
            "discarded" in limitation.lower() for limitation in outcome.result["limitations"]
        )
    finally:
        server.stop()


def test_resume_requires_approval(settings: Settings, fake_ollama: FakeOllama) -> None:
    orchestrator = build(settings, fake_ollama)
    task = orchestrator.create_task("Create a reel")
    orchestrator.run_task(task.id, PipelineOptions())
    with pytest.raises(ApprovalRequired):
        orchestrator.resume_task(task.id)


def test_reject_cancels_task(settings: Settings, fake_ollama: FakeOllama) -> None:
    orchestrator = build(settings, fake_ollama)
    task = orchestrator.create_task("Create a reel")
    orchestrator.run_task(task.id, PipelineOptions())
    rejected = orchestrator.reject_task(task.id, note="change the hook")
    assert rejected.status == TaskStatus.CANCELLED
    assert orchestrator.store.latest_approval(task.id)["status"] == "rejected"
    with pytest.raises(TaskStateError):
        orchestrator.resume_task(task.id)


def test_completed_task_cannot_run_again(settings: Settings, fake_ollama: FakeOllama) -> None:
    orchestrator = build(settings, fake_ollama)
    task = orchestrator.create_task("Create a reel")
    orchestrator.run_task(task.id, PipelineOptions())
    orchestrator.approve_task(task.id)
    with pytest.raises(TaskStateError):
        orchestrator.run_task(task.id, PipelineOptions())


def test_multi_video_request_is_flagged_honestly(
    settings: Settings, fake_ollama: FakeOllama
) -> None:
    orchestrator = build(settings, fake_ollama)
    task = orchestrator.create_task("Create 3 reels about grind size")
    outcome = orchestrator.run_task(task.id, PipelineOptions())
    assert any("one video per task" in item for item in outcome.result["limitations"])


def test_duration_number_is_not_mistaken_for_a_video_count(
    settings: Settings, fake_ollama: FakeOllama
) -> None:
    orchestrator = build(settings, fake_ollama)
    task = orchestrator.create_task("Create a 30 second reel about grind size")
    outcome = orchestrator.run_task(task.id, PipelineOptions())
    assert not any("one video per task" in item for item in outcome.result["limitations"])


def test_plan_is_saved_with_limitations(settings: Settings, fake_ollama: FakeOllama) -> None:
    orchestrator = build(settings, fake_ollama)
    task = orchestrator.create_task("Create a reel")
    orchestrator.run_task(task.id, PipelineOptions())
    plan = orchestrator.store.get_task(task.id).plan
    assert plan["workflow"] == "content"
    assert len(plan["steps"]) == 12
    assert plan["will_not_do"]
    assert plan["limitations"]
