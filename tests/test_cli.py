"""CLI integration tests run as real subprocesses against a temp MAHI home."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from app.core.config import PROJECT_ROOT
from tests.conftest import FakeOllama

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")


def run_cli(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "app", *args],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        check=False,
        text=True,
        timeout=300,
    )


@pytest.fixture(scope="module")
def cli_home(tmp_path_factory: pytest.TempPathFactory, sample_clip: Path):
    server = FakeOllama().start()
    home = tmp_path_factory.mktemp("home")
    (home / "config").mkdir()
    shutil.copytree(PROJECT_ROOT / "config" / "agents", home / "config" / "agents")
    (home / "config" / "config.toml").write_text(
        f"""
[llm]
base_url = "{server.url}"
model = "qwen2.5:3b"
timeout_seconds = 15
retries = 0

[video]
profile = "vertical_720"
""",
        encoding="utf-8",
    )
    for directory in ("input", "output", "data", "logs"):
        (home / directory).mkdir()
    shutil.copy2(sample_clip, home / "input" / "clip.mp4")
    env = {
        **os.environ,
        "MAHI_HOME": str(home),
        "PYTHONPATH": str(PROJECT_ROOT),
        "MAHI_OLLAMA_URL": server.url,
        "MAHI_OLLAMA_MODEL": "qwen2.5:3b",
        "MAHI_DEBUG": "0",
    }
    yield home, env
    server.stop()


def test_help(cli_home) -> None:
    _home, env = cli_home
    result = run_cli(env, "help")
    assert result.returncode == 0
    assert "usage: mahi" in result.stdout
    assert "mahi doctor" in result.stdout


def test_doctor_and_status(cli_home) -> None:
    _home, env = cli_home
    doctor = run_cli(env, "doctor")
    assert doctor.returncode == 0, doctor.stdout + doctor.stderr
    assert "ready" in doctor.stdout
    assert "[ok]   ffmpeg" in doctor.stdout

    status = run_cli(env, "status", "--json")
    assert status.returncode == 0
    payload = json.loads(status.stdout)
    assert payload["agents"] == 20
    assert payload["model"] == "qwen2.5:3b"


def test_agents_list_and_show(cli_home) -> None:
    _home, env = cli_home
    listed = run_cli(env, "agents", "list")
    assert listed.returncode == 0
    assert "A01" in listed.stdout and "A20" in listed.stdout

    shown = run_cli(env, "agents", "show", "A03")
    assert shown.returncode == 0
    assert "Source Verification Agent" in shown.stdout
    assert "forbidden" in shown.stdout


def test_video_probe_and_vertical(cli_home) -> None:
    _home, env = cli_home
    probe = run_cli(env, "video", "probe", "input/clip.mp4", "--json")
    assert probe.returncode == 0
    info = json.loads(probe.stdout)
    assert (info["width"], info["height"]) == (640, 360)
    assert info["has_audio"] is True

    vertical = run_cli(env, "video", "vertical", "input/clip.mp4", "--profile", "vertical_720", "--json")
    assert vertical.returncode == 0, vertical.stderr
    payload = json.loads(vertical.stdout)
    assert payload["validation"]["width"] == 720
    assert payload["source_unchanged"] is True


def test_video_rejects_path_traversal(cli_home) -> None:
    _home, env = cli_home
    result = run_cli(env, "video", "probe", "../../etc/passwd")
    assert result.returncode == 5
    assert "outside the allowed MAHI folders" in result.stderr


def test_full_task_lifecycle_through_cli(cli_home) -> None:
    home, env = cli_home
    created = run_cli(
        env,
        "task",
        "Create a reel about grind size",
        "--footage",
        "input/clip.mp4",
        "--url",
        "user note: finer grind slows the shot",
        "--yes",
        "--json",
    )
    assert created.returncode == 0, created.stdout + created.stderr
    outcome = json.loads(created.stdout)
    task_id = outcome["task_id"]
    assert outcome["status"] == "waiting_for_approval"
    assert outcome["paused_for_approval"] is True
    assert (home / "output" / task_id / "draft.mp4").is_file()

    listed = run_cli(env, "tasks", "list", "--json")
    assert listed.returncode == 0
    assert any(task["id"] == task_id for task in json.loads(listed.stdout))

    status = run_cli(env, "task", "status", task_id, "--json")
    assert status.returncode == 0
    payload = json.loads(status.stdout)
    assert payload["task"]["status"] == "waiting_for_approval"
    assert len(payload["steps"]) == 11
    assert payload["approval"]["status"] == "pending"

    approved = run_cli(env, "task", "approve", task_id, "--json")
    assert approved.returncode == 0, approved.stderr
    completed = json.loads(approved.stdout)
    assert completed["status"] == "completed"
    package = home / "output" / task_id / "package"
    assert (package / "final.mp4").is_file()
    assert (package / "publishing_checklist.md").is_file()

    memory = run_cli(env, "memory", "show", "--task", task_id, "--json")
    assert memory.returncode == 0
    assert json.loads(memory.stdout)["notes"]

    logs = run_cli(env, "logs", "--lines", "5")
    assert logs.returncode == 0
    assert logs.stdout.strip()


def test_factory_command_through_cli(cli_home) -> None:
    home, env = cli_home
    created = run_cli(
        env,
        "factory",
        "short reel about espresso",
        "--yes",
        "--duration",
        "4",
        "--no-voice",
        "--no-remote",
        "--json",
    )
    assert created.returncode == 0, created.stdout + created.stderr
    outcome = json.loads(created.stdout)
    task_id = outcome["task_id"]
    assert outcome["status"] == "waiting_for_approval"
    assert outcome["result"]["scene_count"] >= 1
    assert (home / "output" / task_id / "draft.mp4").is_file()
    assert (home / "output" / task_id / "attribution.txt").is_file()

    approved = run_cli(env, "task", "approve", task_id, "--json")
    assert approved.returncode == 0, approved.stderr
    completed = json.loads(approved.stdout)
    assert completed["status"] == "completed"
    package = home / "output" / task_id / "package"
    assert (package / "final.mp4").is_file()
    assert (package / "attribution.txt").is_file()


def test_assets_status_and_search_through_cli(cli_home) -> None:
    _home, env = cli_home
    status = run_cli(env, "assets", "status", "--json")
    assert status.returncode == 0, status.stderr
    payload = json.loads(status.stdout)
    assert "providers" in payload
    assert payload["library_files"] == 0

    search = run_cli(env, "assets", "search", "espresso", "--local-only", "--json")
    assert search.returncode == 0, search.stderr
    assert json.loads(search.stdout) == []


def test_factory_intent_requires_story_without_clip(tmp_path, monkeypatch) -> None:
    from app.cli.main import _factory_intent

    monkeypatch.setenv("MAHI_HOME", str(tmp_path))
    (tmp_path / "input").mkdir()
    assert _factory_intent("30 sec reel banao AI jobs ke future par") is True
    (tmp_path / "input" / "clip.mp4").write_bytes(b"x")
    assert _factory_intent("30 sec reel banao AI jobs ke future par") is False


def test_natural_language_command_autodetects_footage(cli_home) -> None:
    _home, env = cli_home
    result = run_cli(env, "create a reel from this folder", "--yes", "--json")
    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["status"] == "waiting_for_approval"
    steps = json.loads(run_cli(env, "task", "status", payload["task_id"], "--json").stdout)["steps"]
    video_step = next(step for step in steps if step["step_index"] == 8)
    assert video_step["status"] == "completed"


def test_analytics_command(cli_home) -> None:
    home, env = cli_home
    (home / "metrics.txt").write_text("views: 1200, saves: 45", encoding="utf-8")
    result = run_cli(env, "analytics", "--metrics", "metrics.txt", "--json")
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert "1200" in payload["summary"]
    assert payload["next_experiments"]


def test_voice_status_is_honest(cli_home) -> None:
    _home, env = cli_home
    result = run_cli(env, "voice", "status", "--json")
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["wake_words"] == ["hey mahi", "mahi", "friday"]
    assert isinstance(payload["stt"]["available"], bool)
    assert isinstance(payload["listener"]["available"], bool)


def test_task_cancel_through_cli(cli_home) -> None:
    _home, env = cli_home
    created = run_cli(env, "task", "Create a reel", "--yes", "--json")
    task_id = json.loads(created.stdout)["task_id"]
    cancelled = run_cli(env, "task", "cancel", task_id)
    assert cancelled.returncode == 0
    assert "cancelled" in cancelled.stdout


def test_cli_memory_gpu_and_status_panels(cli_home) -> None:
    _home, env = cli_home
    remembered = run_cli(env, "memory", "remember", "Prefers Hindi voice", "--json")
    assert remembered.returncode == 0, remembered.stderr
    memory_id = json.loads(remembered.stdout)["id"]
    recalled = run_cli(env, "memory", "recall", "Hindi", "--json")
    assert recalled.returncode == 0
    assert any(row["id"] == memory_id for row in json.loads(recalled.stdout))
    forgotten = run_cli(env, "memory", "forget", str(memory_id))
    assert forgotten.returncode == 0

    gpu = run_cli(env, "gpu", "status", "--json")
    assert gpu.returncode == 0
    assert "profile" in json.loads(gpu.stdout)
    system = run_cli(env, "system", "status", "--json")
    assert system.returncode == 0
    assert "allowed_apps" in json.loads(system.stdout)
    images = run_cli(env, "images", "status", "--json")
    assert images.returncode == 0
    assert json.loads(images.stdout)["available"] is False
    browser = run_cli(env, "browser", "status", "--json")
    assert browser.returncode == 0
    assert json.loads(browser.stdout)["backend"] == "playwright"


def test_cli_schedule_publish_requires_exactly_one_command(cli_home) -> None:
    _home, env = cli_home
    bad = run_cli(env, "schedule", "add", "bad", "--daily", "10:00")
    assert bad.returncode != 0
    added = run_cli(env, "schedule", "add", "publish-job", "--publish", "T123", "--daily", "10:00")
    assert added.returncode == 0, added.stderr
    listed = run_cli(env, "schedule", "list", "--json")
    assert any(job["name"] == "publish-job" for job in json.loads(listed.stdout))
    run_cli(env, "schedule", "remove", "publish-job")


def test_cli_publish_without_webhook_fails_cleanly(cli_home) -> None:
    _home, env = cli_home
    result = run_cli(env, "publish", "T-missing", "--yes")
    assert result.returncode != 0
    assert any(
        text in result.stderr for text in ("not completed", "not configured", "Unknown task")
    )


def test_cli_system_run_and_file_copy(cli_home) -> None:
    home, env = cli_home
    (home / "input" / "note.txt").write_text("hello", encoding="utf-8")
    copied = run_cli(env, "system", "file", "copy", "input/note.txt", "output/note.txt", "--yes")
    assert copied.returncode == 0, copied.stderr
    assert (home / "output" / "note.txt").read_text(encoding="utf-8") == "hello"
    result = run_cli(env, "system", "run", "--yes", "python", "-c", "print('cli-ok')")
    assert result.returncode == 0, result.stderr
    assert "cli-ok" in result.stdout


def test_setup_dry_run_and_model_catalog(cli_home) -> None:
    _home, env = cli_home
    setup = run_cli(env, "setup", "--dry-run", "--no-system", "--json")
    assert setup.returncode == 0, setup.stdout + setup.stderr
    payload = json.loads(setup.stdout)
    assert payload["ok"] is True
    assert payload["dry_run"] is True
    assert any(step["action"] == "vosk-en" for step in payload["steps"])

    catalog = run_cli(env, "model", "list", "--json")
    assert catalog.returncode == 0
    plan = json.loads(catalog.stdout)
    assert plan["count"] >= 8
    assert plan["approx_mb"] > 300


def test_voice_setup_dry_run_does_not_download(cli_home) -> None:
    home, env = cli_home
    result = run_cli(env, "voice", "setup", "--dry-run", "--json")
    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert any(step["action"] == "voice" for step in payload["steps"])
    assert not (home / "models").exists()


def test_model_setup_dry_run_reports_plan(cli_home) -> None:
    _home, env = cli_home
    result = run_cli(env, "model", "setup", "--dry-run", "--json")
    assert result.returncode == 0, result.stdout + result.stderr
    rows = json.loads(result.stdout)
    assert rows
    assert all(row["status"] == "planned" for row in rows)


def test_images_verify_reports_disabled_backend(cli_home) -> None:
    _home, env = cli_home
    result = run_cli(env, "images", "verify")
    assert result.returncode == 2
    assert "disabled" in result.stderr.lower()


def test_check_update_reports_missing_git_checkout(cli_home) -> None:
    _home, env = cli_home
    result = run_cli(env, "check-update", "--json")
    assert result.returncode == 1
    payload = json.loads(result.stdout)
    assert payload["error"]
    assert payload["backup_dir"]
