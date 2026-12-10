"""Shared test fixtures: temp project roots, a real local HTTP Ollama double, media."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from app.agents.registry import AgentRegistry
from app.core.config import PROJECT_ROOT, Settings

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")

CANNED: dict[str, dict[str, Any]] = {
    "topic_ideas": {
        "topic_ideas": [
            {
                "title": "Milk frothing mistakes",
                "rationale": "Matches the supplied observation.",
                "evidence_source": "user note: milk frothing questions are common",
                "confidence": "low",
            }
        ],
        "limitations": ["No live trend data was available."],
    },
    "gaps": {
        "notes": [
            {
                "claim": "Finer grind slows the shot.",
                "source": "user note: finer grind slows the shot",
                "source_type": "user-provided",
            }
        ],
        "gaps": [],
        "limitations": ["No live web research was performed."],
    },
    "supported": {
        "supported": ["Finer grind slows the shot."],
        "unsupported": [],
        "uncertain": [],
        "notes": "Judged only against the supplied note.",
    },
    "key_message": {
        "angle": "Fix sour espresso with grind size",
        "audience": "Home baristas",
        "format": "30s vertical reel",
        "key_message": "Adjust grind before changing dose",
        "cta": "Save this for your next shot",
        "constraints": ["30 seconds"],
    },
    "flagged": {
        "claims": [
            {
                "claim": "Sour espresso usually means your grind is off.",
                "verdict": "uncertain",
                "evidence": "user note: finer grind slows the shot",
            }
        ],
        "flagged": ["Add a caveat that other causes exist."],
        "summary": "One claim is only partly supported.",
    },
    "data_quality_notes": {
        "summary": "1200 views and 45 saves were supplied.",
        "insights": ["Saves are about 3.75% of views."],
        "next_experiments": ["Test a question hook"],
        "data_quality_notes": ["No retention data supplied."],
    },
    "scenes": {
        "scenes": [
            {
                "index": 1,
                "duration_seconds": 4,
                "visual": "Close-up of espresso pouring",
                "on_screen_text": "Sour shot?",
                "narration_excerpt": "Sour espresso usually means your grind is off.",
            }
        ]
    },
    "required_assets": {
        "required_assets": [
            {
                "scene_index": 1,
                "description": "espresso pouring close up",
                "source": "needed",
            },
            {
                "scene_index": 2,
                "description": "espresso pouring close up",
                "source": "needed",
            },
        ],
        "missing_assets": ["espresso pouring close up"],
        "note": "Stock footage or a local clip is needed.",
    },
    "recommended_aspect_ratio": {
        "recommended_aspect_ratio": "9:16",
        "duration_target": "20-30s",
        "title": "Fix your sour espresso",
        "description": "A short reel about grind size.",
        "hashtags": ["#espresso", "#coffee"],
        "checklist": ["Watch with sound", "Check captions"],
    },
    "issues": {
        "issues": [],
        "passed": True,
        "report": "No blockers found.",
    },
    "package_contents": {
        "status": "waiting_for_approval",
        "package_contents": [],
        "blocked_reason": "",
        "manual_upload_checklist": ["Approve the task"],
    },
}

NARRATION = (
    "Sour espresso usually means your grind is off. "
    "Adjust it finer in small steps and taste again."
)


class FakeOllama:
    """A real HTTP server implementing the two Ollama endpoints MAHI uses."""

    def __init__(
        self,
        *,
        model: str = "qwen2.5:3b",
        delay_s: float = 0.0,
        invalid_json_times: int = 0,
        schema_break_times: int = 0,
        notes_source: str | None = None,
        models: list[str] | None = None,
        http_500_times: int = 0,
        chat_404_times: int = 0,
        raw_body_times: int = 0,
    ) -> None:
        self.model = model
        self.delay_s = delay_s
        self.invalid_json_times = invalid_json_times
        self.schema_break_times = schema_break_times
        self.notes_source = notes_source
        self.models = models if models is not None else [model]
        self.http_500_times = http_500_times
        self.chat_404_times = chat_404_times
        self.raw_body_times = raw_body_times
        self.requests: list[dict[str, Any]] = []
        self.max_active = 0
        self._active = 0
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        assert self._server is not None
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> FakeOllama:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:  # silence test output
                return

            def _send(self, status: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                if self.path == "/api/tags":
                    self._send(200, {"models": [{"name": name} for name in outer.models]})
                else:
                    self._send(404, {"error": "not found"})

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length) or b"{}")
                outer.requests.append(payload)
                if outer.delay_s:
                    import time

                    time.sleep(outer.delay_s)
                with outer._lock:
                    outer._active += 1
                    outer.max_active = max(outer.max_active, outer._active)
                try:
                    if self.path != "/api/chat":
                        self._send(404, {"error": "not found"})
                        return
                    if outer.raw_body_times > 0:
                        outer.raw_body_times -= 1
                        body = b"this is not json"
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    if outer.http_500_times > 0:
                        outer.http_500_times -= 1
                        self._send(500, {"error": "boom"})
                        return
                    if outer.chat_404_times > 0:
                        outer.chat_404_times -= 1
                        self._send(404, {"error": "model not found"})
                        return
                    if outer.invalid_json_times > 0:
                        outer.invalid_json_times -= 1
                        self._send(200, {"message": {"role": "assistant", "content": "not json"}})
                        return
                    if outer.schema_break_times > 0:
                        outer.schema_break_times -= 1
                        self._send(200, {"message": {"role": "assistant", "content": "{\"oops\": true}"}})
                        return
                    content = outer.build_reply(payload)
                    self._send(
                        200,
                        {
                            "model": outer.model,
                            "message": {"role": "assistant", "content": json.dumps(content)},
                            "done": True,
                            "total_duration": 1_000_000_000,
                        },
                    )
                finally:
                    with outer._lock:
                        outer._active -= 1

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def build_reply(self, payload: dict[str, Any]) -> dict[str, Any]:
        system = payload["messages"][0]["content"]
        if "JSON Schema" not in system:
            return {"text": "MAHI is a local assistant."}
        schema_text = system.split("JSON Schema:\n", 1)[1].split("\nForbidden actions:", 1)[0]
        schema = json.loads(schema_text)
        props = schema.get("properties", {})
        if "narration" in props and "on_screen_text" in props:
            return {
                "narration": NARRATION,
                "on_screen_text": ["Sour shot?", "Grind finer"],
                "estimated_duration_seconds": 8,
            }
        for marker, reply in CANNED.items():
            if marker in props:
                if marker == "gaps" and self.notes_source is not None:
                    reply = json.loads(json.dumps(reply))
                    reply["notes"][0]["source"] = self.notes_source
                return reply
        return {}

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None


@pytest.fixture()
def fake_ollama() -> FakeOllama:
    server = FakeOllama().start()
    yield server
    server.stop()


@pytest.fixture(scope="session")
def registry() -> AgentRegistry:
    return AgentRegistry.load(PROJECT_ROOT / "config" / "agents")


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    base = Settings.load()
    root = tmp_path / "mahi"
    resolved = replace(
        base,
        root=root,
        input_dir=root / "input",
        output_dir=root / "output",
        data_dir=root / "data",
        logs_dir=root / "logs",
        db_path=root / "data" / "mahi.db",
        agent_dir=PROJECT_ROOT / "config" / "agents",
        allowed_roots=(root,),
        ollama_base_url="http://127.0.0.1:9",
        video_profile="vertical_720",
        assets_dir=root / "assets",
        asset_library_dir=root / "assets" / "library",
        asset_cache_dir=root / "cache" / "assets",
        pexels_api_key="",
        pixabay_api_key="",
        unsplash_api_key="",
    )
    resolved.ensure_dirs()
    return resolved


@pytest.fixture(scope="session")
def sample_clip(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if not FFMPEG:
        pytest.skip("ffmpeg is not installed")
    directory = tmp_path_factory.mktemp("media")
    path = directory / "clip.mp4"
    completed = subprocess.run(
        [
            FFMPEG,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=640x360:rate=30",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440",
            "-t",
            "4",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        pytest.skip(f"could not build test clip: {completed.stderr}")
    return path


@pytest.fixture(scope="session")
def sample_image(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if not FFMPEG:
        pytest.skip("ffmpeg is not installed")
    directory = tmp_path_factory.mktemp("media-image")
    path = directory / "image.jpg"
    completed = subprocess.run(
        [
            FFMPEG,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x2E4057:s=1080x1920",
            "-frames:v",
            "1",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        pytest.skip(f"could not build test image: {completed.stderr}")
    return path


@pytest.fixture()
def clip_in_input(settings: Settings, sample_clip: Path) -> Path:
    target = settings.input_dir / "clip.mp4"
    shutil.copy2(sample_clip, target)
    return target
