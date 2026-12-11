"""ComfyUI image adapter tests against a real local HTTP server."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from app.core.errors import ImageError
from app.images.comfyui import ComfyUIImageGenerator
from app.images.diffusers_backend import DiffusersImageGenerator

WORKFLOW = {
    "3": {
        "class_type": "KSampler",
        "inputs": {
            "seed": "{{seed}}",
            "steps": "{{steps}}",
            "model": ["4", 0],
            "positive": ["6", 0],
            "latent_image": ["5", 0],
        },
    },
    "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "{{model}}"}},
    "5": {
        "class_type": "EmptyLatentImage",
        "inputs": {"width": "{{width}}", "height": "{{height}}"},
    },
    "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "{{prompt}}"}},
    "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0]}},
}


class FakeComfy:
    def __init__(self, image_bytes: bytes) -> None:
        self.image_bytes = image_bytes
        self.requests: list[dict[str, Any]] = []
        self._server: ThreadingHTTPServer | None = None

    @property
    def url(self) -> str:
        assert self._server is not None
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> FakeComfy:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                return

            def _send(self, payload: dict[str, Any]) -> None:
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", 0))
                outer.requests.append(json.loads(self.rfile.read(length)))
                self._send({"prompt_id": "p1"})

            def do_GET(self) -> None:
                if self.path.startswith("/history/p1"):
                    self._send(
                        {
                            "p1": {
                                "outputs": {
                                    "9": {
                                        "images": [
                                            {"filename": "out.png", "subfolder": "", "type": "output"}
                                        ]
                                    }
                                }
                            }
                        }
                    )
                elif self.path.startswith("/view?"):
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(outer.image_bytes)))
                    self.end_headers()
                    self.wfile.write(outer.image_bytes)
                else:
                    self._send({})

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()


@pytest.fixture()
def fake_comfy(sample_image: Path):
    server = FakeComfy(sample_image.read_bytes()).start()
    yield server
    server.stop()


def test_comfyui_generates_image_and_substitutes_workflow(
    fake_comfy: FakeComfy, tmp_path: Path
) -> None:
    generator = ComfyUIImageGenerator(
        fake_comfy.url, WORKFLOW, model="sdxl", width=720, height=1280, steps=8, poll_s=0.01
    )
    assert generator.available is True
    result = generator.generate("a coffee cup", tmp_path / "out.png", seed=42)
    assert result.path.is_file()
    assert result.provider == "comfyui"
    assert result.seed == 42
    sent = fake_comfy.requests[0]["prompt"]
    assert sent["4"]["inputs"]["ckpt_name"] == "sdxl"
    assert sent["5"]["inputs"]["width"] == 720
    assert sent["6"]["inputs"]["text"] == "a coffee cup"
    assert sent["3"]["inputs"]["seed"] == 42


def test_comfyui_refuses_overwrite_and_missing_workflow(tmp_path: Path) -> None:
    generator = ComfyUIImageGenerator("http://127.0.0.1:9", tmp_path / "missing.json")
    assert generator.available is False
    with pytest.raises(ImageError):
        generator.generate("x", tmp_path / "out.png")


def test_diffusers_status_is_honest(tmp_path: Path) -> None:
    generator = DiffusersImageGenerator("black-forest-labs/FLUX.1-schnell")
    assert generator.pipeline_class_name() == "FluxPipeline"
    assert generator.status()["backend"] == "diffusers"
    assert generator.available is False
    with pytest.raises(ImageError):
        generator.generate("x", tmp_path / "out.png")
