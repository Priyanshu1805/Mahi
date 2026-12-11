"""Webhook publishing and orchestrator publish flow."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from app.core.errors import PublishError
from app.core.orchestrator import Orchestrator
from app.llm.ollama import OllamaClient
from app.memory.tasks import TaskStatus
from app.publishing.webhook import WebhookPublisher
from tests.conftest import FakeOllama


class Receiver:
    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.body = b""
        self.headers: dict[str, str] = {}
        self._server: ThreadingHTTPServer | None = None

    @property
    def url(self) -> str:
        assert self._server is not None
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}/publish"

    def start(self) -> Receiver:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", 0))
                outer.body = self.rfile.read(length)
                outer.headers = {key.lower(): value for key, value in self.headers.items()}
                payload = json.dumps({"ok": outer.status == 200}).encode()
                self.send_response(outer.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()


@pytest.fixture()
def receiver():
    server = Receiver().start()
    yield server
    server.stop()


def test_webhook_posts_multipart_video(receiver: Receiver, tmp_path: Path) -> None:
    video = tmp_path / "final.mp4"
    video.write_bytes(b"video-bytes" * 100)
    publisher = WebhookPublisher(receiver.url, "secret", timeout_s=10)
    result = publisher.publish(video, caption="Hello reel", platform="instagram")
    assert result.ok is True
    assert result.status == 200
    assert b'name="caption"' in receiver.body
    assert b"Hello reel" in receiver.body
    assert b'name="video"; filename="final.mp4"' in receiver.body
    assert b"video-bytes" in receiver.body
    assert receiver.headers["authorization"] == "Bearer secret"


def test_webhook_rejects_http_error(tmp_path: Path) -> None:
    server = Receiver(status=500).start()
    video = tmp_path / "final.mp4"
    video.write_bytes(b"x" * 100)
    try:
        with pytest.raises(PublishError):
            WebhookPublisher(server.url).publish(video, caption="x", platform="x")
    finally:
        server.stop()


def test_publisher_requires_http_url() -> None:
    publisher = WebhookPublisher("file:///tmp/x")
    assert publisher.available is False
    with pytest.raises(PublishError):
        publisher.publish(Path("/tmp/none.mp4"), caption="", platform="")


def test_orchestrator_publishes_approved_package(
    settings, fake_ollama: FakeOllama, receiver: Receiver, tmp_path: Path
) -> None:
    configured = replace(
        settings,
        publish_enabled=True,
        publish_webhook_url=receiver.url,
        publish_token="token",
    )
    orchestrator = Orchestrator(
        configured,
        llm=OllamaClient(fake_ollama.url, "qwen2.5:3b", timeout_s=5, retries=0),
    )
    package = configured.output_dir / "T-publish" / "package"
    package.mkdir(parents=True)
    (package / "final.mp4").write_bytes(b"published-video" * 100)
    (package / "metadata.json").write_text(
        json.dumps({"caption": "caption text", "platform": "instagram"}), encoding="utf-8"
    )
    task = orchestrator.create_task("publish me", workflow="factory")
    orchestrator.store.save_result(
        task.id, {"artifacts": {"package_dir": str(package)}}
    )
    orchestrator.store.request_approval(task.id)
    orchestrator.store.decide_approval(task.id, "approved")
    orchestrator.store.set_status(task.id, TaskStatus.RUNNING)
    orchestrator.store.set_status(task.id, TaskStatus.COMPLETED)

    result = orchestrator.publish_task(task.id)
    assert result["ok"] is True
    metadata = json.loads((package / "metadata.json").read_text(encoding="utf-8"))
    assert metadata["published"] is True
    assert "webhook" in metadata["publishing_note"]
    events = [event["event"] for event in orchestrator.store.events(task_id=task.id)]
    assert "published" in events
