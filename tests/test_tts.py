"""Piper adapter tests using a real executable that writes a WAV file."""

from __future__ import annotations

import os
import sys
import types
import wave
from pathlib import Path

import pytest

from app.core.errors import TtsError
from app.voice.tts import PiperTTS, _BackendFailure, _blocked_exception

FAKE_PIPER = '''#!{python}
import sys, wave

args = sys.argv[1:]
model = args[args.index("--model") + 1]
output = args[args.index("--output_file") + 1]
text = sys.stdin.read()
assert text.strip(), "empty text"
assert model
with wave.open(output, "wb") as handle:
    handle.setnchannels(1)
    handle.setsampwidth(2)
    handle.setframerate(16000)
    handle.writeframes(b"\\x00\\x00" * 16000)
'''


@pytest.fixture(autouse=True)
def isolated_piper_module(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.voice.tts._module_name", lambda: None)


@pytest.fixture()
def fake_piper(tmp_path: Path) -> tuple[Path, Path]:
    if os.name != "posix":
        pytest.skip("executable-script fixture is POSIX-only")
    binary = tmp_path / "piper"
    binary.write_text(FAKE_PIPER.format(python=sys.executable), encoding="utf-8")
    binary.chmod(0o755)
    model = tmp_path / "voice.onnx"
    model.write_bytes(b"not-a-real-model")
    return binary, model


def test_missing_configuration_is_reported(tmp_path: Path) -> None:
    tts = PiperTTS(None, None)
    assert tts.available is False
    with pytest.raises(TtsError) as excinfo:
        tts.synthesize("hello", tmp_path / "out.wav")
    assert "not configured" in excinfo.value.message


def test_synthesizes_wav(fake_piper: tuple[Path, Path], tmp_path: Path) -> None:
    binary, model = fake_piper
    tts = PiperTTS(binary, model, timeout_s=10)
    assert tts.available is True
    output = tts.synthesize("Hello from MAHI.", tmp_path / "voice.wav")
    assert output.is_file()
    with wave.open(str(output), "rb") as handle:
        assert handle.getnframes() == 16000
        assert handle.getframerate() == 16000


def test_refuses_to_overwrite(fake_piper: tuple[Path, Path], tmp_path: Path) -> None:
    binary, model = fake_piper
    output = tmp_path / "voice.wav"
    output.write_bytes(b"x")
    with pytest.raises(TtsError):
        PiperTTS(binary, model).synthesize("hello", output)


FAKE_MULTI = '''#!{python}
import sys
args = sys.argv[1:]
model = args[args.index("--model") + 1]
output = args[args.index("--output_file") + 1]
text = sys.stdin.read()
assert text.strip()
with open(output, "wb") as handle:
    handle.write(model.encode() + b" " + text.encode() + b" " + b"x" * 100)
'''


@pytest.fixture()
def multi_piper(tmp_path: Path) -> tuple[Path, dict[str, Path]]:
    if os.name != "posix":
        pytest.skip("executable-script fixture is POSIX-only")
    binary = tmp_path / "piper"
    binary.write_text(FAKE_MULTI.format(python=sys.executable), encoding="utf-8")
    binary.chmod(0o755)
    voices = {}
    for language in ("en", "hi"):
        model = tmp_path / f"{language}.onnx"
        model.write_bytes(b"model")
        voices[language] = model
    return binary, voices


def test_multi_voice_selects_hindi(multi_piper, tmp_path: Path) -> None:
    from app.voice.tts import MultiVoiceTTS

    binary, voices = multi_piper
    tts = MultiVoiceTTS(binary, voices)
    assert tts.available is True
    output = tts.synthesize("मुझे हिंदी वॉइसओवर चाहिए", tmp_path / "hi.wav")
    assert str(voices["hi"]).encode() in output.read_bytes()


def test_multi_voice_selects_english(multi_piper, tmp_path: Path) -> None:
    from app.voice.tts import MultiVoiceTTS

    binary, voices = multi_piper
    tts = MultiVoiceTTS(binary, voices)
    output = tts.synthesize("English voice", tmp_path / "en.wav")
    assert str(voices["en"]).encode() in output.read_bytes()
    assert tts.backend == binary.name
    assert tts.status()["backend"] == binary.name


def test_multi_voice_missing_language_is_reported(multi_piper, tmp_path: Path) -> None:
    from app.voice.tts import MultiVoiceTTS

    binary, voices = multi_piper
    tts = MultiVoiceTTS(binary, {"en": voices["en"]})
    with pytest.raises(TtsError):
        tts.synthesize("मुझे हिंदी चाहिए", tmp_path / "hi.wav")


def test_piper_prefers_python_module_over_existing_binary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model = tmp_path / "voice.onnx"
    model.write_bytes(b"model")
    binary = tmp_path / "piper.exe"
    binary.write_bytes(b"fake")
    monkeypatch.setattr("app.voice.tts._module_name", lambda: "piper_tts")

    tts = PiperTTS(binary, model)

    assert tts.available is True
    assert tts.mode == "python-module"
    assert tts.backend == "piper_tts"
    assert tts.binary_blocked is False


def test_piper_uses_python_module_when_binary_is_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model = tmp_path / "voice.onnx"
    model.write_bytes(b"model")
    monkeypatch.setattr("shutil.which", lambda _name: None)
    monkeypatch.setattr("app.voice.tts._module_name", lambda: "piper")

    tts = PiperTTS(None, model)

    assert tts.available is True
    assert tts.mode == "python-module"
    assert tts.backend == "piper"


def test_piper_library_api_writes_wav(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model = tmp_path / "voice.onnx"
    model.write_bytes(b"model")
    output = tmp_path / "library.wav"

    class FakeVoice:
        @staticmethod
        def load(_model: str) -> FakeVoice:
            return FakeVoice()

        def synthesize_wav(self, text: str, wav_file: wave.Wave_write) -> None:
            assert text == "hello"
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(16000)
            wav_file.writeframes(b"\x00\x00" * 100)

    module = types.ModuleType("fake_piper")
    module.PiperVoice = FakeVoice  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fake_piper", module)
    monkeypatch.setattr("app.voice.tts._module_name", lambda: "fake_piper")
    monkeypatch.setattr("shutil.which", lambda _name: None)

    tts = PiperTTS(None, model)
    tts.synthesize("hello", output)

    assert tts.backend == "fake_piper"
    assert output.is_file()
    with wave.open(str(output), "rb") as handle:
        assert handle.getnframes() == 100


def test_piper_module_command_falls_back_when_library_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model = tmp_path / "voice.onnx"
    model.write_bytes(b"model")
    output = tmp_path / "out.wav"
    captured: list[list[str]] = []

    def fake_run(argv, **_kwargs):
        captured.append(list(argv))
        output.write_bytes(b"x" * 100)
        return type("Completed", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    def fail_library(_self, _text, _output):
        raise _BackendFailure("library unavailable")

    monkeypatch.setattr("app.voice.tts._module_name", lambda: "piper")
    monkeypatch.setattr("shutil.which", lambda _name: None)
    monkeypatch.setattr(PiperTTS, "_synthesize_library", fail_library)
    monkeypatch.setattr("app.voice.tts.subprocess.run", fake_run)

    tts = PiperTTS(None, model)
    tts.synthesize("hello", output)

    assert captured[0][:3] == [sys.executable, "-m", "piper"]
    assert tts.backend == "python -m piper"


def test_blocked_piper_exe_is_detected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model = tmp_path / "voice.onnx"
    model.write_bytes(b"model")
    binary = tmp_path / "piper.exe"
    binary.write_bytes(b"fake")

    def blocked_run(_argv, **_kwargs):
        raise OSError(4551, "An Application Control policy has blocked this file")

    monkeypatch.setattr("app.voice.tts.subprocess.run", blocked_run)

    tts = PiperTTS(binary, model)
    with pytest.raises(TtsError) as excinfo:
        tts.synthesize("hello", tmp_path / "out.wav")

    assert "Application Control" in (excinfo.value.hint or "")
    assert tts.binary_blocked is True
    assert tts.status()["binary_blocked"] is True
    assert (
        _blocked_exception(
            OSError(4551, "An Application Control policy has blocked this file")
        )
        is True
    )
