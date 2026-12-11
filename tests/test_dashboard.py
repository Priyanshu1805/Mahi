"""Dashboard tests: HTML, API, plus-button flow, approval, and errors."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from app.core.orchestrator import Orchestrator
from app.llm.ollama import OllamaClient
from app.ui.dashboard import DashboardServer
from tests.conftest import FakeOllama


@pytest.fixture()
def dashboard(settings, fake_ollama: FakeOllama):
    llm = OllamaClient(fake_ollama.url, "qwen2.5:3b", timeout_s=5, retries=0)
    orchestrator = Orchestrator(settings, llm=llm)
    server = DashboardServer(orchestrator, port=0)
    url = server.start()
    yield server, orchestrator, url
    server.stop()


def _get(url: str) -> tuple[int, bytes]:
    with urllib.request.urlopen(url, timeout=10) as response:
        return response.status, response.read()


def _post(url: str, payload: dict | bytes) -> tuple[int, dict]:
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    request = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def test_dashboard_html_has_working_plus_button(dashboard) -> None:
    _server, _orchestrator, url = dashboard
    status, body = _get(url + "/")
    html = body.decode("utf-8")
    assert status == 200
    assert 'id="new-reel"' in html
    assert "+" in html and "New Reel" in html
    assert "cdn." not in html


def test_dashboard_status_and_not_found(dashboard) -> None:
    _server, _orchestrator, url = dashboard
    status, body = _get(url + "/api/status")
    payload = json.loads(body)
    assert status == 200
    assert "status" in payload and "assets" in payload
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        _get(url + "/api/missing")
    assert excinfo.value.code == 404


def test_dashboard_factory_flow_and_approval(dashboard, settings) -> None:
    _server, _orchestrator, url = dashboard
    status, created = _post(
        url + "/api/factory",
        {
            "story": "short reel about espresso",
            "duration": 4,
            "voice": False,
            "remote": False,
            "max_scenes": 2,
        },
    )
    assert status == 202, created
    task_id = created["task_id"]

    deadline = time.monotonic() + 60
    task = {}
    while time.monotonic() < deadline:
        _, body = _get(f"{url}/api/tasks/{task_id}")
        task = json.loads(body)["task"]
        if task["status"] in {"waiting_for_approval", "failed"}:
            break
        time.sleep(0.2)
    assert task["status"] == "waiting_for_approval"
    draft = Path(task["result"]["artifacts"]["video"])
    assert draft.is_file()

    status, approved = _post(f"{url}/api/tasks/{task_id}/approve", {})
    assert status == 200, approved
    assert approved["status"] == "completed"
    package = Path(approved["result"]["artifacts"]["package_dir"])
    assert (package / "final.mp4").is_file()
    assert (package / "attribution.txt").is_file()


def test_dashboard_rejects_bad_json(dashboard) -> None:
    _server, _orchestrator, url = dashboard
    status, payload = _post(url + "/api/factory", b"not-json")
    assert status == 400
    assert "Invalid JSON" in payload["error"]


def test_dashboard_has_voice_memory_assets_queue_panels(dashboard) -> None:
    _server, _orchestrator, url = dashboard
    _status, body = _get(url + "/")
    html = body.decode("utf-8")
    for marker in ("voice-btn", "memory-list", "asset-list", "queue-list", "generate-images"):
        assert f'id="{marker}"' in html


def test_dashboard_memory_crud(dashboard) -> None:
    _server, _orchestrator, url = dashboard
    status, created = _post(url + "/api/memory", {"text": "Prefers Hindi voice", "tags": ["voice"]})
    assert status == 201
    memory_id = created["id"]
    status, body = _get(url + "/api/memory")
    rows = json.loads(body)
    assert status == 200
    assert any(row["id"] == memory_id for row in rows)
    request = urllib.request.Request(f"{url}/api/memory/{memory_id}", method="DELETE")
    with urllib.request.urlopen(request, timeout=10) as response:
        assert response.status == 200


def test_dashboard_queue_publish_and_voice_status(dashboard) -> None:
    _server, _orchestrator, url = dashboard
    for path in ("/api/queue", "/api/publish", "/api/voice"):
        status, body = _get(url + path)
        assert status == 200
        assert isinstance(json.loads(body), (list, dict))


def test_dashboard_voice_endpoint_with_fake_stt(dashboard, tmp_path) -> None:
    import base64
    import wave

    from app.voice.stt import Transcript

    _server, orchestrator, url = dashboard
    wav = tmp_path / "sample.wav"
    with wave.open(str(wav), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(b"\x00\x00" * 1600)

    class FakeSTT:
        name = "fake"
        available = True

        def status(self):
            return {"backend": self.name, "available": True}

        def transcribe(self, audio, language="auto"):
            return Transcript("Hey MAHI make a reel", "en", self.name)

    orchestrator.stt = FakeSTT()
    status, payload = _post(
        url + "/api/voice",
        {"audio": base64.b64encode(wav.read_bytes()).decode(), "language": "auto"},
    )
    assert status == 200, payload
    assert payload["wake"]["word"] == "hey mahi"
    assert payload["command"] == "make a reel"


def test_setup_wizard_page_and_status(dashboard) -> None:
    _server, _orchestrator, url = dashboard
    status, body = _get(url + "/setup")
    html = body.decode("utf-8")
    assert status == 200
    for marker in ("setup-status", "setup-actions", "voice-test-btn", "api-keys", "setup-log"):
        assert f'id="{marker}"' in html
    assert "cdn." not in html
    status, body = _get(url + "/api/setup/status")
    payload = json.loads(body)
    assert status == 200
    assert payload["checks"]
    assert payload["api_keys"]["total"] == 3


def test_setup_run_requires_confirmation_and_valid_action(dashboard) -> None:
    _server, _orchestrator, url = dashboard
    status, payload = _post(url + "/api/setup/run", {"action": "voice", "yes": False})
    assert status == 400
    assert "confirmation" in payload["error"].lower()
    status, payload = _post(url + "/api/setup/run", {"action": "not-real", "yes": True})
    assert status == 400


def test_setup_api_keys_are_saved_and_masked(dashboard, settings) -> None:
    _server, _orchestrator, url = dashboard
    status, payload = _post(url + "/api/setup/api-keys", {"PEXELS_API_KEY": "local-test-key"})
    assert status == 200
    assert payload["saved"] == ["PEXELS_API_KEY"]
    env_text = (settings.root / ".env").read_text(encoding="utf-8")
    assert "PEXELS_API_KEY=local-test-key" in env_text
    _status, body = _get(url + "/api/setup/status")
    setup_payload = json.loads(body)
    assert setup_payload["api_keys"]["masked"]["PEXELS_API_KEY"] == "***"
    assert "local-test-key" not in body.decode("utf-8")


def test_setup_voice_test_rejects_empty_audio(dashboard) -> None:
    _server, _orchestrator, url = dashboard
    status, payload = _post(url + "/api/voice/test", {"audio": "", "language": "auto"})
    assert status == 400
    assert "audio" in payload["error"].lower()
