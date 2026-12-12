"""Continuous listener tests with a fake microphone and fake STT."""

from __future__ import annotations

import wave
from pathlib import Path

from app.voice.listener import ContinuousListener
from app.voice.stt import Transcript


class FakeSource:
    available = True

    def record(self, seconds: float, output: Path) -> Path:
        output.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(output), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(16000)
            handle.writeframes(b"\x00\x00" * 160)
        return output


class FakeSTT:
    name = "fake"
    available = True

    def __init__(self, lines: list[str]) -> None:
        self.lines = list(lines)
        self.calls = 0

    def status(self) -> dict[str, object]:
        return {"backend": self.name, "available": True}

    def transcribe(self, audio: Path, language: str = "auto") -> Transcript:
        text = self.lines[min(self.calls, len(self.lines) - 1)]
        self.calls += 1
        return Transcript(text=text, language="en", backend=self.name)


def test_listen_once_returns_wake_and_command(tmp_path: Path) -> None:
    listener = ContinuousListener(FakeSource(), FakeSTT(["Hey MAHI make a reel about coffee"]))
    result = listener.listen_once(output=tmp_path / "one.wav")
    assert result.wake is not None
    assert result.command == "make a reel about coffee"


def test_run_filters_turns_without_wake_word(tmp_path: Path) -> None:
    listener = ContinuousListener(
        FakeSource(),
        FakeSTT(["just talking", "MAHI make a reel", "unrelated"]),
    )
    results = listener.run(output_dir=tmp_path / "voice", max_turns=3)
    assert len(results) == 1
    assert results[0].command == "make a reel"


def test_run_can_disable_wake_requirement(tmp_path: Path) -> None:
    listener = ContinuousListener(FakeSource(), FakeSTT(["plain command"]))
    results = listener.run(
        output_dir=tmp_path / "voice", max_turns=1, require_wake=False
    )
    assert len(results) == 1
    assert results[0].wake is None


def test_listen_once_deletes_audio_by_default(tmp_path: Path) -> None:
    output = tmp_path / "one.wav"
    listener = ContinuousListener(FakeSource(), FakeSTT(["Hey MAHI make a reel"]))
    listener.listen_once(output=output)
    assert not output.exists()


def test_listen_once_can_keep_audio(tmp_path: Path) -> None:
    output = tmp_path / "one.wav"
    listener = ContinuousListener(FakeSource(), FakeSTT(["Hey MAHI make a reel"]), keep_audio=True)
    listener.listen_once(output=output)
    assert output.is_file()


class FakeSoundDevice:
    default = type("Default", (), {"device": [0, 0]})()

    def __init__(self) -> None:
        self.selected: list[int | None] = []

    def query_devices(self):
        return [
            {"name": "Speakers", "max_input_channels": 0, "default_samplerate": 48000},
            {"name": "USB Microphone", "max_input_channels": 1, "default_samplerate": 16000},
        ]

    def rec(self, frames, **kwargs):
        self.selected.append(kwargs.get("device"))
        return type("Audio", (), {"tobytes": lambda _self: b"\x00\x00" * frames})()

    def wait(self) -> None:
        return None


def test_sounddevice_detection_uses_all_input_devices(monkeypatch) -> None:
    from app.voice.listener import SoundDeviceSource

    fake = FakeSoundDevice()
    monkeypatch.setattr("app.voice.listener._sounddevice_module", lambda: (fake, ""))
    source = SoundDeviceSource()
    assert source.available is True
    assert source.status()["input_devices"][0]["name"] == "USB Microphone"


def test_sounddevice_falls_back_when_default_input_is_invalid(monkeypatch, tmp_path: Path) -> None:
    from app.voice.listener import SoundDeviceSource

    fake = FakeSoundDevice()
    fake.default = type("Default", (), {"device": [-1, -1]})()
    monkeypatch.setattr("app.voice.listener._sounddevice_module", lambda: (fake, ""))
    source = SoundDeviceSource()
    source.record(0.2, tmp_path / "mic.wav")
    assert fake.selected == [1]
    assert (tmp_path / "mic.wav").is_file()
