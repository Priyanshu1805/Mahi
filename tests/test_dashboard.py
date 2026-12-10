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
