"""Export package tests: approval gate, contents, and honest metadata."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from app.core.config import Settings
from app.core.errors import ApprovalRequired, PathViolation, UsageError
from app.integrations.export import ExportPackager
from app.memory.db import Database
from app.memory.tasks import TaskStatus, TaskStore
from app.security.paths import PathGuard


def approved_store(tmp_path: Path) -> tuple[TaskStore, str]:
    store = TaskStore(Database(tmp_path / "mahi.db"))
    task = store.create_task("Create a reel", "content")
    store.set_status(task.id, TaskStatus.RUNNING)
    store.set_status(task.id, TaskStatus.WAITING_FOR_APPROVAL)
    store.request_approval(task.id)
    store.decide_approval(task.id, "approved")
    return store, task.id


def test_export_requires_approval(settings: Settings, clip_in_input: Path) -> None:
    store = TaskStore(Database(settings.db_path))
    task = store.create_task("Create a reel", "content")
    store.set_status(task.id, TaskStatus.RUNNING)
    packager = ExportPackager(settings, store, PathGuard(settings.allowed_roots))
    with pytest.raises(ApprovalRequired):
        packager.build(task.id, video_path=clip_in_input, caption="hello")


def test_export_builds_complete_package(settings: Settings, clip_in_input: Path) -> None:
    store, task_id = approved_store(settings.data_dir)
    srt = settings.output_dir / "captions.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
    packager = ExportPackager(settings, store, PathGuard(settings.allowed_roots))

    result = packager.build(
        task_id,
        video_path=clip_in_input,
        caption="Sour espresso? Adjust your grind.",
        hashtags=["#espresso", "#coffee"],
        title="Fix sour espresso",
        description="One quick grind tip.",
        platform="instagram",
        srt_path=srt,
        qa_report="# QA\npassed\n",
    )
    names = set(result.files)
    assert {
        "final.mp4",
        "caption.txt",
        "hashtags.txt",
        "metadata.json",
        "publishing_checklist.md",
        "captions.srt",
        "qa_report.md",
    } <= names
    assert result.approval_status == "approved"
    assert (result.package_dir / "final.mp4").stat().st_size > 0

    metadata = json.loads((result.package_dir / "metadata.json").read_text(encoding="utf-8"))
    assert metadata["published"] is False
    assert metadata["approval_status"] == "approved"
    assert metadata["hashtags"] == ["#espresso", "#coffee"]
    assert "did not publish" in metadata["publishing_note"]

    checklist = (result.package_dir / "publishing_checklist.md").read_text(encoding="utf-8")
    assert "does not upload" in checklist
    assert "manual" in checklist.lower()


def test_export_rejects_video_outside_roots(settings: Settings, tmp_path: Path) -> None:
    store, task_id = approved_store(settings.data_dir)
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"not really a video")
    packager = ExportPackager(settings, store, PathGuard(settings.allowed_roots))
    with pytest.raises(PathViolation):
        packager.build(task_id, video_path=outside, caption="x")


def test_export_package_dirs_do_not_collide(settings: Settings, clip_in_input: Path) -> None:
    store, task_id = approved_store(settings.data_dir)
    packager = ExportPackager(settings, store, PathGuard(settings.allowed_roots))
    first = packager.build(task_id, video_path=clip_in_input, caption="one")
    second = packager.build(task_id, video_path=clip_in_input, caption="two")
    assert first.package_dir != second.package_dir
    assert second.package_dir.name.startswith("package")


def test_export_validation_runs_with_engine(settings: Settings, clip_in_input: Path) -> None:
    from app.video.ffmpeg import FFmpegEngine, discover_tools

    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not installed")
    store, task_id = approved_store(settings.data_dir)
    engine = FFmpegEngine(discover_tools(), timeout_s=60)
    packager = ExportPackager(settings, store, PathGuard(settings.allowed_roots), engine=engine)
    result = packager.build(task_id, video_path=clip_in_input, caption="x")
    metadata = json.loads((result.package_dir / "metadata.json").read_text(encoding="utf-8"))
    assert metadata["validation"]["has_video"] is True


def test_metadata_extras_cannot_mark_package_published(
    settings: Settings, clip_in_input: Path
) -> None:
    store, task_id = approved_store(settings.data_dir)
    packager = ExportPackager(settings, store, PathGuard(settings.allowed_roots))
    result = packager.build(
        task_id,
        video_path=clip_in_input,
        caption="x",
        metadata_extra={"published": True, "task_id": "spoofed", "factory": {"ok": True}},
    )
    metadata = json.loads((result.package_dir / "metadata.json").read_text(encoding="utf-8"))
    assert metadata["published"] is False
    assert metadata["task_id"] == task_id
    assert metadata["factory"] == {"ok": True}


def test_export_rejects_dot_extra_names(settings: Settings, clip_in_input: Path) -> None:
    store, task_id = approved_store(settings.data_dir)
    packager = ExportPackager(settings, store, PathGuard(settings.allowed_roots))
    with pytest.raises(UsageError):
        packager.build(task_id, video_path=clip_in_input, caption="x", extras={"..": clip_in_input})
