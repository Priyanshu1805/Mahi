"""Direct YouTube and Instagram publishing for completed MAHI packages."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.core.errors import ApprovalRequired, PublishError, TaskStateError
from app.memory.tasks import TaskStatus, TaskStore
from app.publishing.instagram import InstagramPublisher
from app.publishing.metadata import generate_metadata
from app.publishing.youtube import YouTubePublisher
from app.security.paths import PathGuard


class PublishingService:
    def __init__(
        self,
        settings: Settings,
        store: TaskStore,
        guard: PathGuard,
        *,
        runner: Any | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.guard = guard
        self.runner = runner
        token_dir = settings.oauth_token_dir or (settings.data_dir / "oauth")
        self.youtube = YouTubePublisher(
            settings.youtube_client_id,
            settings.youtube_client_secret,
            token_dir / "youtube.json",
            redirect_uri=settings.youtube_redirect_uri,
        )
        self.instagram = InstagramPublisher(
            settings.instagram_app_id,
            settings.instagram_app_secret,
            token_dir / "instagram.json",
            redirect_uri=settings.instagram_redirect_uri,
        )

    def status(self) -> dict[str, Any]:
        return {
            "youtube": self.youtube.status(),
            "instagram": self.instagram.status(),
            "public_base_url": self.settings.publish_public_base_url,
        }

    def authorize(
        self,
        provider: str,
        *,
        open_browser: bool = True,
        on_url: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        if provider == "youtube":
            return self.youtube.authorize(open_browser=open_browser, on_url=on_url)
        if provider == "instagram":
            return self.instagram.authorize(open_browser=open_browser, on_url=on_url)
        raise PublishError("Choose provider 'youtube' or 'instagram'.")

    def publish(
        self,
        task_id: str,
        provider: str,
        *,
        public_url: str = "",
        privacy: str = "",
        note: str = "",
    ) -> dict[str, Any]:
        task = self.store.get_task(task_id)
        if task.status != TaskStatus.COMPLETED:
            raise TaskStateError(
                f"Task {task_id} is {task.status.value}, not completed.",
                hint="Approve and finish the task before publishing.",
            )
        if not self.store.is_approved(task_id):
            raise ApprovalRequired(
                f"Task {task_id} is not approved for publishing.",
                hint=f"Run 'mahi task approve {task_id}' first.",
            )
        result = task.result if isinstance(task.result, dict) else {}
        package_dir = Path(str((result.get("artifacts") or {}).get("package_dir") or ""))
        video = package_dir / "final.mp4"
        if not video.is_file():
            raise PublishError(
                "No final.mp4 was found in the approved package.",
                hint="Approve the task and confirm the export step completed.",
            )
        package_metadata = self._package_metadata(package_dir)
        story = str(result.get("story") or task.command)
        script = str(
            package_metadata.get("description")
            or package_metadata.get("caption")
            or result.get("seo", {}).get("description")
            or story
        )
        if self.runner is not None:
            metadata = generate_metadata(
                self.runner,
                story,
                script,
                platform=provider,
                duration_seconds=float(result.get("duration_seconds") or 30),
                task_id=task_id,
            )
        else:
            metadata = {
                "youtube": {
                    "title": str(package_metadata.get("title") or story)[:100],
                    "description": str(package_metadata.get("description") or script)[:5000],
                    "tags": list(package_metadata.get("hashtags") or []),
                },
                "instagram": {
                    "caption": str(package_metadata.get("caption") or script)[:2200],
                    "hashtags": list(package_metadata.get("hashtags") or []),
                },
            }
        if provider == "youtube":
            published = self.youtube.upload(
                video,
                title=metadata["youtube"]["title"],
                description=metadata["youtube"]["description"],
                tags=metadata["youtube"]["tags"],
                privacy=privacy or self.settings.youtube_privacy,
            )
        elif provider == "instagram":
            video_url = public_url or self._public_url(task_id)
            caption = metadata["instagram"]["caption"]
            hashtags = " ".join(metadata["instagram"]["hashtags"])
            published = self.instagram.publish(
                video_url=video_url,
                caption=f"{caption}\n\n{hashtags}".strip(),
            )
        else:
            raise PublishError("Choose provider 'youtube' or 'instagram'.")
        published.update(
            {
                "task_id": task_id,
                "package_dir": str(package_dir),
                "note": note,
                "metadata": metadata,
            }
        )
        history_path = package_dir / "publish.json"
        history: list[dict[str, Any]] = []
        if history_path.is_file():
            try:
                existing = json.loads(history_path.read_text(encoding="utf-8"))
                if isinstance(existing, list):
                    history = existing
            except (OSError, json.JSONDecodeError):
                history = []
        history.append(published)
        history_path.write_text(json.dumps(history, indent=2, ensure_ascii=False), encoding="utf-8")
        self.store.add_event(task_id, "info", "published", f"{provider}: {published}")
        return published

    def _package_metadata(self, package_dir: Path) -> dict[str, Any]:
        path = package_dir / "metadata.json"
        if not path.is_file():
            return {}
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def _public_url(self, task_id: str) -> str:
        base = self.settings.publish_public_base_url.strip().rstrip("/")
        if not base:
            raise PublishError(
                "Instagram needs a public video URL.",
                hint="Pass --public-url or set publishing.public_base_url.",
            )
        return f"{base}/{task_id}/final.mp4"
