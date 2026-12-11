"""Voice readiness and orchestrator health tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.core.config import Settings
from app.core.errors import DependencyError, PathViolation, UsageError
from app.core.orchestrator import Orchestrator
from app.llm.ollama import OllamaClient
from app.voice.status import check_voice_stack, piper_binary, require_transcription
from tests.conftest import FakeOllama


def test_voice_report_is_explicit(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("MAHI_WHISPER_BIN", "MAHI_WHISPER_MODEL", "MAHI_PIPER_BIN"):
        monkeypatch.delenv(name, raising=False)
    report = check_voice_stack(settings.root)
    assert report["phase"] == "phase_7_optional"
    assert len(report["components"]) == 4
    assert isinstance(report["push_to_talk_ready"], bool)
    assert "CLI works" in report["note"]


def test_transcription_requires_real_tools(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("MAHI_WHISPER_BIN", raising=False)
    monkeypatch.delenv("MAHI_WHISPER_MODEL", raising=False)
    with pytest.raises(DependencyError) as excinfo:
        require_transcription(settings.root)
    assert "will not claim transcription" in (excinfo.value.hint or "")

    binary = tmp_path / "whisper-cli"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    model = tmp_path / "ggml-base.en.bin"
    model.write_bytes(b"model")
    monkeypatch.setenv("MAHI_WHISPER_BIN", str(binary))
    monkeypatch.setenv("MAHI_WHISPER_MODEL", str(model))
    assert require_transcription(settings.root) == (str(binary), model)


def test_piper_is_optional(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MAHI_PIPER_BIN", raising=False)
    monkeypatch.setattr("shutil.which", lambda _name: None)
    assert piper_binary() is None


def test_doctor_reports_ready_with_fake_model(
    settings: Settings, fake_ollama: FakeOllama
) -> None:
    llm = OllamaClient(fake_ollama.url, "qwen2.5:3b", timeout_s=5, retries=0)
    orchestrator = Orchestrator(settings, llm=llm)
    report = orchestrator.doctor()
    statuses = {check["name"]: check["status"] for check in report["checks"]}
    assert statuses["agents"] == "ok"
    assert statuses["ollama"] == "ok"
    assert statuses["database"] == "ok"
    assert statuses["python"] == "ok"
    assert "gpu" in statuses
    assert report["ok"] is True


def test_doctor_flags_missing_model(settings: Settings) -> None:
    server = FakeOllama(models=["other:1b"]).start()
    try:
        llm = OllamaClient(server.url, "qwen2.5:3b", timeout_s=5, retries=0)
        report = Orchestrator(settings, llm=llm).doctor()
        ollama = next(check for check in report["checks"] if check["name"] == "ollama")
        assert ollama["status"] == "fail"
        assert "ollama pull qwen2.5:3b" in ollama["hint"]
        assert report["ok"] is False
    finally:
        server.stop()


def test_status_and_ask(settings: Settings, fake_ollama: FakeOllama) -> None:
    llm = OllamaClient(fake_ollama.url, "qwen2.5:3b", timeout_s=5, retries=0)
    orchestrator = Orchestrator(settings, llm=llm)
    task = orchestrator.create_task("Create a reel")
    status = orchestrator.status()
    assert status["agents"] == 20
    assert status["task_counts"]["queued"] == 1
    assert status["recent_tasks"][0]["id"] == task.id

    answer = orchestrator.ask("What can you do?")
    assert answer
    with orchestrator.db.connection() as conn:
        row = conn.execute("SELECT role_id FROM agent_runs").fetchone()
    assert row["role_id"] == "ask"


def test_low_memory_mode_caps_model_budget(
    settings: Settings, fake_ollama: FakeOllama
) -> None:
    from dataclasses import replace

    llm = OllamaClient(fake_ollama.url, "qwen2.5:3b", timeout_s=5, retries=0)
    Orchestrator(replace(settings, low_memory=True), llm=llm)
    assert llm.num_predict <= 384
    assert llm.context_length <= 4096

    llm2 = OllamaClient(fake_ollama.url, "qwen2.5:3b", timeout_s=5, retries=0)
    Orchestrator(replace(settings, low_memory=False), llm=llm2)
    assert llm2.num_predict == 512


def test_analytics_uses_only_supplied_metrics(
    settings: Settings, fake_ollama: FakeOllama
) -> None:
    llm = OllamaClient(fake_ollama.url, "qwen2.5:3b", timeout_s=5, retries=0)
    orchestrator = Orchestrator(settings, llm=llm)
    analysis = orchestrator.analyze_metrics("views: 1200, saves: 45", history=("Hook A",))
    assert "1200" in analysis["summary"]
    assert analysis["data_quality_notes"]
    with orchestrator.db.connection() as conn:
        row = conn.execute("SELECT role_id FROM agent_runs ORDER BY id DESC LIMIT 1").fetchone()
    assert row["role_id"] == "A20"

    with pytest.raises(UsageError):
        orchestrator.analyze_metrics("   ")


def test_create_task_rejects_paths_outside_roots(
    settings: Settings, tmp_path: Path
) -> None:
    orchestrator = Orchestrator(settings)
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"x")
    with pytest.raises(PathViolation):
        orchestrator.create_task("Create a reel", footage=outside)


def test_voice_report_does_not_fake_vosk_model(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("MAHI_VOSK_MODEL_EN", "MAHI_VOSK_MODEL_HI", "MAHI_WHISPER_BIN", "MAHI_WHISPER_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        "app.voice.status._module_present", lambda name: name == "vosk"
    )
    report = check_voice_stack(settings.root)
    stt = next(item for item in report["components"] if item["name"].startswith("Local STT"))
    assert stt["available"] is False


def test_voice_report_requires_piper_voice_model(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    binary = tmp_path / "piper"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("MAHI_PIPER_BIN", str(binary))
    monkeypatch.delenv("MAHI_PIPER_MODEL", raising=False)
    monkeypatch.setattr("shutil.which", lambda _name: None)
    report = check_voice_stack(settings.root)
    piper = next(item for item in report["components"] if item["name"].startswith("Piper"))
    assert piper["available"] is False


def test_voice_report_reads_paths_written_by_setup(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from app.setup.config_update import update_voice_config

    config = settings.root / "config" / "config.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    vosk = tmp_path / "vosk-en"
    (vosk / "conf").mkdir(parents=True)
    piper = tmp_path / "piper-en.onnx"
    piper.write_bytes(b"model")
    binary = tmp_path / "piper"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    update_voice_config(config, vosk_en=str(vosk), piper_en=str(piper), piper_bin=str(binary))
    monkeypatch.setenv("MAHI_PIPER_BIN", str(binary))
    monkeypatch.setattr("app.voice.status._module_present", lambda name: name == "vosk")
    report = check_voice_stack(settings.root)
    components = {item["name"]: item for item in report["components"]}
    assert components["Local STT (Vosk or whisper.cpp)"]["available"] is True
    assert components["Piper (text-to-speech)"]["available"] is True
