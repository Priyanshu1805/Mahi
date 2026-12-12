"""STT adapter tests: whisper.cpp command path and honest fallbacks."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from app.voice.stt import (
    UnavailableSTT,
    VoskSTT,
    WhisperCppSTT,
    build_stt,
    detect_language,
)

FAKE_WHISPER = '''#!{python}
import json, sys
args = sys.argv[1:]
base = args[args.index("-of") + 1]
lang = args[args.index("-l") + 1]
text = "नमस्ते दोस्त" if lang == "hi" else "Hello from whisper"
with open(base + ".json", "w", encoding="utf-8") as handle:
    json.dump({{"transcription": [{{"text": text}}]}}, handle, ensure_ascii=False)
'''


@pytest.fixture()
def fake_whisper(tmp_path: Path) -> tuple[Path, Path]:
    if os.name != "posix":
        pytest.skip("executable-script fixture is POSIX-only")
    binary = tmp_path / "whisper-cli"
    binary.write_text(FAKE_WHISPER.format(python=sys.executable), encoding="utf-8")
    binary.chmod(0o755)
    model = tmp_path / "ggml-base.bin"
    model.write_bytes(b"model")
    return binary, model


def test_whisper_cpp_transcribes_english(
    fake_whisper: tuple[Path, Path], tmp_path: Path
) -> None:
    binary, model = fake_whisper
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"RIFF")
    result = WhisperCppSTT(binary, model).transcribe(audio, "en")
    assert result.text == "Hello from whisper"
    assert result.language == "en"
    assert result.backend == "whisper.cpp"


def test_whisper_cpp_detects_hindi(
    fake_whisper: tuple[Path, Path], tmp_path: Path
) -> None:
    binary, model = fake_whisper
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"RIFF")
    result = WhisperCppSTT(binary, model).transcribe(audio, "hi")
    assert result.language == "hi"
    assert "नमस्ते" in result.text


def test_whisper_missing_configuration_is_reported(tmp_path: Path) -> None:
    stt = WhisperCppSTT(None, None)
    assert stt.available is False
    with pytest.raises(Exception) as excinfo:
        stt.transcribe(tmp_path / "missing.wav")
    assert "not configured" in str(excinfo.value)


def test_vosk_models_and_unavailable_status(tmp_path: Path) -> None:
    en = tmp_path / "vosk-en"
    hi = tmp_path / "vosk-hi"
    en.mkdir()
    hi.mkdir()
    stt = VoskSTT({"en": en, "hi": hi})
    assert stt.model_for("hi") == hi
    assert stt.model_for("auto") == en
    assert stt.status()["models"]["hi"] == str(hi)


def test_build_stt_returns_unavailable_when_nothing_is_installed(settings) -> None:
    stt = build_stt(settings)
    assert isinstance(stt, UnavailableSTT)
    assert stt.available is False
    assert "No local speech-to-text" in stt.reason


def test_language_detection() -> None:
    assert detect_language("नमस्ते") == "hi"
    assert detect_language("hello") == "en"


def test_vosk_discovers_named_model_folder_without_config(tmp_path: Path) -> None:
    model = tmp_path / "models" / "vosk-model-small-en-us-0.15"
    (model / "conf").mkdir(parents=True)
    stt = VoskSTT({"en": ""}, root=tmp_path)
    assert stt.model_for("en") == model


def test_whisper_discovers_default_model_and_tool(tmp_path: Path) -> None:
    models = tmp_path / "models"
    models.mkdir()
    model = models / "ggml-base.bin"
    model.write_bytes(b"model")
    tools = tmp_path / "tools" / "whisper.cpp"
    tools.mkdir(parents=True)
    binary = tools / "whisper-cli"
    binary.write_text("binary", encoding="utf-8")
    stt = WhisperCppSTT(None, None, root=tmp_path)
    assert stt.model == model
    assert stt.binary == binary
