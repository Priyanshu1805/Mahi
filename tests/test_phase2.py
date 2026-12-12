"""Tests for the always-on voice runtime and direct publishing adapters."""

from __future__ import annotations

import json
import os
import socket
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from app.publishing.instagram import InstagramPublisher
from app.publishing.oauth import LocalOAuthServer
from app.publishing.youtube import YouTubePublisher
from app.voice.listener import ListenResult
from app.voice.runtime import RuntimeResult, VoiceCommandRouter, VoiceRuntime
from app.voice.stt import Transcript


class FakeMemory:
    def __init__(self) -> None:
        self.facts: list[str] = []

    def remember(self, text: str, kind: str = "") -> None:
        self.facts.append(text)


class FakeAutomation:
    def __init__(self) -> None:
        self.opened: list[str] = []

    def open_app(self, name: str, *, confirm: bool = False):
        self.opened.append(name)
        return {"app": name, "confirmed": confirm}


class FakeOrchestrator:
    def __init__(self, root: Path) -> None:
        self.settings = SimpleNamespace(
            data_dir=root,
            wake_words=("hey mahi", "mahi"),
            voice_runtime_enabled=True,
        )
        self.memory = FakeMemory()
        self.automation = FakeAutomation()
        self.listener = SimpleNamespace(status=lambda: {"available": True})
        self.ran: list[str] = []
        self.done = threading.Event()
        self.store = SimpleNamespace(add_event=lambda *args, **kwargs: None)

    def status(self):
        return {
            "ollama": {"available": True},
            "ffmpeg": {"available": True},
            "voice": {"available": True},
        }

    def voice_answer(self, text: str) -> str:
        return f"answer: {text}"

    def create_task(self, text: str, *, workflow: str = "content"):
        return SimpleNamespace(id="T-voice")

    def run_task(self, task_id: str, options) -> None:
        self.ran.append(task_id)
        self.done.set()


def test_router_dispatches_reel_remember_and_status(tmp_path: Path) -> None:
    orchestrator = FakeOrchestrator(tmp_path)
    router = VoiceCommandRouter(orchestrator, speak=False)

    reel = router.route("make a reel about espresso")
    assert reel.intent == "create_reel"
    assert reel.task_id == "T-voice"
    assert orchestrator.done.wait(2)
    assert orchestrator.ran == ["T-voice"]

    remembered = router.route("remember the grinder is on the left")
    assert remembered.intent == "remember"
    assert orchestrator.memory.facts == ["the grinder is on the left"]

    status = router.route("status")
    assert status.intent == "status"
    assert "Ollama" in status.response

    opened = router.route("open notepad")
    assert opened.intent == "open_app"
    assert orchestrator.automation.opened == ["notepad"]


def test_runtime_status_detects_daemon_from_state_file(tmp_path: Path) -> None:
    orchestrator = FakeOrchestrator(tmp_path)
    runtime = VoiceRuntime(orchestrator)
    (tmp_path / "voice-runtime.json").write_text(
        json.dumps(
            {
                "state": "running",
                "pid": os.getpid(),
                "started_at": 123.0,
                "last_result": {"intent": "status"},
            }
        ),
        encoding="utf-8",
    )

    status = runtime.status()

    assert status["running"] is True
    assert status["state"] == "running"
    assert status["pid"] == os.getpid()
    assert status["last_result"] == {"intent": "status"}


def test_runtime_status_rejects_stale_state_file(tmp_path: Path) -> None:
    orchestrator = FakeOrchestrator(tmp_path)
    runtime = VoiceRuntime(orchestrator)
    (tmp_path / "voice-runtime.json").write_text(
        json.dumps({"state": "running", "pid": 0}), encoding="utf-8"
    )

    status = runtime.status()

    assert status["running"] is False
    assert status["state"] == "stopped"
    assert status["pid"] is None


def test_runtime_routes_listener_result(tmp_path: Path) -> None:
    orchestrator = FakeOrchestrator(tmp_path)
    seen: list[RuntimeResult] = []
    runtime = VoiceRuntime(
        orchestrator,
        router=VoiceCommandRouter(orchestrator, speak=False),
        on_result=seen.append,
    )
    result = ListenResult(
        transcript=Transcript(text="mahi remember tea", language="en", backend="fake"),
        wake=None,
        command="remember tea",
    )
    routed = runtime.handle_listen_result(result)
    assert routed.intent == "remember"
    assert orchestrator.memory.facts == ["tea"]
    assert seen and seen[0].intent == "remember"
    assert (tmp_path / "voice-runtime.json").is_file()


class PublisherServer:
    def __init__(self) -> None:
        self.requests: list[tuple[str, str, bytes]] = []
        self._server: ThreadingHTTPServer | None = None

    @property
    def url(self) -> str:
        assert self._server is not None
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> PublisherServer:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                return

            def _json(self, payload: dict) -> None:
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(length)
                outer.requests.append(("POST", self.path, body))
                if self.path.startswith("/upload"):
                    self.send_response(200)
                    self.send_header("Location", f"{outer.url}/put")
                    self.end_headers()
                elif self.path.endswith("/media"):
                    self._json({"id": "creation-1"})
                elif self.path.endswith("/media_publish"):
                    self._json({"id": "media-1"})
                elif self.path == "/token":
                    self._json({"access_token": "fresh", "expires_in": 3600})
                else:
                    self._json({})

            def do_PUT(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", 0))
                outer.requests.append(("PUT", self.path, self.rfile.read(length)))
                self._json({"id": "yt-video-1"})

            def do_GET(self) -> None:  # noqa: N802
                outer.requests.append(("GET", self.path, b""))
                if self.path.startswith("/creation-1"):
                    self._json({"status_code": "FINISHED"})
                else:
                    self._json({"data": []})

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()


def test_youtube_upload_uses_resumable_protocol(tmp_path: Path) -> None:
    server = PublisherServer().start()
    try:
        video = tmp_path / "final.mp4"
        video.write_bytes(b"video-bytes" * 10)
        token = tmp_path / "youtube.json"
        token.write_text(
            json.dumps({"access_token": "token", "expires_at": time.time() + 3600}),
            encoding="utf-8",
        )
        publisher = YouTubePublisher(
            "client",
            "secret",
            token,
            upload_url=f"{server.url}/upload",
            token_url=f"{server.url}/token",
        )
        result = publisher.upload(video, title="Test title", description="Desc", tags=["#tag"])
        assert result["video_id"] == "yt-video-1"
        methods = [(method, path) for method, path, _body in server.requests]
        assert methods[0][0] == "POST" and methods[0][1].startswith("/upload")
        assert ("PUT", "/put") in methods
        assert b"Test title" in server.requests[0][2]
    finally:
        server.stop()


def test_instagram_reel_container_publish(tmp_path: Path) -> None:
    server = PublisherServer().start()
    try:
        token = tmp_path / "instagram.json"
        token.write_text(
            json.dumps(
                {
                    "access_token": "token",
                    "expires_at": time.time() + 3600,
                    "extra": {"ig_user_id": "ig-1", "page_access_token": "page-token"},
                }
            ),
            encoding="utf-8",
        )
        publisher = InstagramPublisher(
            "app",
            "secret",
            token,
            graph_url=server.url,
            token_url=f"{server.url}/token",
        )
        result = publisher.publish(
            video_url="https://example.com/final.mp4", caption="hello"
        )
        assert result["media_id"] == "media-1"
        paths = [path for _method, path, _body in server.requests]
        assert "/ig-1/media" in paths
        assert "/ig-1/media_publish" in paths
        assert any(path.startswith("/creation-1") for path in paths)
    finally:
        server.stop()


def test_local_oauth_server_receives_callback() -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    redirect = f"http://127.0.0.1:{port}/oauth2callback"
    server = LocalOAuthServer(redirect, "state-1")
    server.start()
    try:
        threading.Thread(
            target=lambda: urllib.request.urlopen(f"{redirect}?code=abc&state=state-1", timeout=5),
            daemon=True,
        ).start()
        assert server.wait(timeout=5) == "abc"
    finally:
        server.close()
