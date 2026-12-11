"""Build a manual-upload package. MAHI never publishes automatically."""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.core.errors import ApprovalRequired, UsageError, VideoError
from app.memory.tasks import TaskStore
from app.security.paths import PathGuard
from app.video.ffmpeg import FFmpegEngine

CHECKLIST = """# Publishing checklist (manual upload)

MAHI prepares the package only. It does not upload, post, or message anyone.

1. Watch the final video once with sound and once muted.
2. Confirm captions are readable and correctly timed.
3. Check that no third-party footage, music, or logos are used without permission.
4. Open the target platform and upload final.mp4 manually.
5. Paste caption.txt and hashtags.txt into the post.
6. Use metadata.json for the title and description.
7. Upload thumbnail.jpg if it exists; otherwise pick a frame manually.
8. Review the post, then publish it yourself.

Platform APIs can require eligible accounts, OAuth permissions, and app review.
Until those are configured, manual upload is the supported free path.
"""


@dataclass(frozen=True)
class ExportResult:
    package_dir: Path
    files: tuple[str, ...]
    approval_status: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "package_dir": str(self.package_dir),
            "files": list(self.files),
            "approval_status": self.approval_status,
        }


class ExportPackager:
    def __init__(
        self,
        settings: Settings,
        store: TaskStore,
        guard: PathGuard,
        *,
        engine: FFmpegEngine | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.guard = guard
        self.engine = engine

    def _unique_dir(self, base: Path) -> Path:
        candidate = base
        index = 1
        while candidate.exists():
            candidate = base.with_name(f"{base.name}-{index}")
            index += 1
        candidate.mkdir(parents=True)
        return candidate

    def build(
        self,
        task_id: str,
        *,
        video_path: str | Path,
        caption: str,
        hashtags: list[str] | None = None,
        title: str = "",
        description: str = "",
        platform: str = "manual",
        srt_path: str | Path | None = None,
        thumbnail_path: str | Path | None = None,
        qa_report: str = "",
        require_approval: bool | None = None,
        extras: dict[str, str | Path] | None = None,
        metadata_extra: dict[str, Any] | None = None,
    ) -> ExportResult:
        task = self.store.get_task(task_id)
        approval = self.store.latest_approval(task_id)
        approval_status = approval["status"] if approval else "none"
        needs_approval = (
            self.settings.require_publish_approval
            if require_approval is None
            else require_approval
        )
        if needs_approval and approval_status != "approved":
            raise ApprovalRequired(
                f"Task {task_id} is not approved for export.",
                hint=f"Run 'mahi task approve {task_id}' after reviewing the draft.",
            )

        video = self.guard.resolve_input(video_path)
        validation: dict[str, Any] | None = None
        if self.engine is not None:
            try:
                validation = self.engine.validate(video, min_duration=0.2)
            except VideoError as exc:
                raise VideoError(
                    f"Refusing to package an invalid video: {exc.message}",
                    hint=exc.hint,
                ) from exc

        task_dir = self.guard.resolve_output_dir(
            Path(task.output_dir) if task.output_dir else self.settings.output_dir / task_id
        )
        package_dir = self._unique_dir(task_dir / "package")

        shutil.copy2(video, package_dir / "final.mp4")
        (package_dir / "caption.txt").write_text(caption.strip() + "\n", encoding="utf-8")
        tags = hashtags or []
        (package_dir / "hashtags.txt").write_text(" ".join(tags) + "\n", encoding="utf-8")

        if srt_path:
            subtitles = self.guard.resolve_input(srt_path)
            shutil.copy2(subtitles, package_dir / "captions.srt")
        if thumbnail_path:
            thumbnail = self.guard.resolve_input(thumbnail_path)
            shutil.copy2(thumbnail, package_dir / f"thumbnail{thumbnail.suffix.lower()}")
        reserved = {
            "final.mp4",
            "caption.txt",
            "hashtags.txt",
            "metadata.json",
            "publishing_checklist.md",
            "qa_report.md",
            "captions.srt",
        }
        extra_names: list[str] = []
        for name, path in (extras or {}).items():
            source = self.guard.resolve_input(path)
            target_name = Path(name).name
            if (
                target_name in {"", ".", ".."}
                or target_name in reserved
                or target_name.startswith("thumbnail.")
                or target_name in extra_names
            ):
                raise UsageError(f"Invalid or duplicate package file name: {name!r}.")
            shutil.copy2(source, package_dir / target_name)
            extra_names.append(target_name)

        metadata = {
            **(metadata_extra or {}),
            "task_id": task_id,
            "platform": platform,
            "title": title,
            "description": description,
            "caption": caption.strip(),
            "hashtags": tags,
            "video": "final.mp4",
            "approval_status": approval_status,
            "approved_by_user": approval_status == "approved",
            "validation": validation,
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "published": False,
            "publishing_note": "Manual upload only. MAHI did not publish this content.",
            "extra_files": extra_names,
        }
        (package_dir / "metadata.json").write_text(
            json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        (package_dir / "publishing_checklist.md").write_text(CHECKLIST, encoding="utf-8")
        if qa_report:
            (package_dir / "qa_report.md").write_text(qa_report, encoding="utf-8")

        files = tuple(sorted(path.name for path in package_dir.iterdir()))
        if "final.mp4" not in files:
            raise UsageError("Package build failed: final.mp4 is missing.")

        self.store.add_event(
            task_id, "info", "package_built", f"{package_dir} ({len(files)} files)"
        )
        self.store.add_note(
            task_id=task_id,
            kind="export_package",
            content=json.dumps({"package_dir": str(package_dir), "files": list(files)}),
        )
        return ExportResult(package_dir=package_dir, files=files, approval_status=approval_status)
