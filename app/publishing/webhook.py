"""Publishing through a user-configured local webhook (n8n, Make, custom bot)."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.errors import PublishError


@dataclass(frozen=True)
class PublishResult:
    ok: bool
    status: int
    body: str
    endpoint: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "status": self.status,
            "body": self.body,
            "endpoint": self.endpoint,
        }


class WebhookPublisher:
    def __init__(self, url: str, token: str = "", *, timeout_s: int = 300) -> None:
        self.url = str(url).strip()
        self.token = token
        self.timeout_s = timeout_s

    @property
    def available(self) -> bool:
        parsed = urllib.parse.urlparse(self.url)
        return parsed.scheme in {"http", "https"} and bool(parsed.netloc)

    def status(self) -> dict[str, Any]:
        return {
            "backend": "webhook",
            "available": self.available,
            "url": self.url,
            "hint": ""
            if self.available
            else "Set publishing.webhook_url or MAHI_PUBLISH_WEBHOOK.",
        }

    def publish(
        self,
        video: Path,
        *,
        caption: str,
        platform: str,
        metadata: dict[str, Any] | None = None,
    ) -> PublishResult:
        if not self.available:
            raise PublishError(
                "No publishing webhook is configured.",
                hint="Set publishing.webhook_url in config/config.toml.",
            )
        if not video.is_file():
            raise PublishError(f"Video not found: {video}")
        boundary = "----mahi" + uuid.uuid4().hex
        parts: list[bytes] = []

        def field(name: str, value: str) -> None:
            parts.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{value}\r\n".encode()
            )

        field("caption", caption)
        field("platform", platform)
        field("metadata", json.dumps(metadata or {}, ensure_ascii=False))
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="video"; '
            f'filename="{video.name}"\r\nContent-Type: video/mp4\r\n\r\n'.encode()
        )
        parts.append(video.read_bytes())
        parts.append(f"\r\n--{boundary}--\r\n".encode())
        body = b"".join(parts)
        headers = {
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(len(body)),
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        request = urllib.request.Request(self.url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                response_body = response.read().decode("utf-8", errors="replace")
                status = int(response.status)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            raise PublishError(f"Publishing webhook returned HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise PublishError(f"Publishing webhook failed: {exc}") from exc
        if not 200 <= status < 300:
            raise PublishError(f"Publishing webhook returned HTTP {status}.")
        return PublishResult(ok=True, status=status, body=response_body[:2000], endpoint=self.url)
