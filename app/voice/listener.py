"""Microphone capture and continuous wake-word listening."""

from __future__ import annotations

import importlib.util
import subprocess
import threading
import time
import wave
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from app.core.errors import DependencyError, SttError
from app.voice.stt import SpeechToText, Transcript
from app.voice.wake import WakeMatch, WakeWordDetector


def _module_present(name: str) -> bool:
    importlib.invalidate_caches()
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _sounddevice_module() -> tuple[Any | None, str]:
    if not _module_present("sounddevice"):
        return None, "sounddevice is not installed for this Python interpreter"
    try:
        import sounddevice as sd  # optional dependency

        return sd, ""
    except Exception as exc:  # noqa: BLE001 - PortAudio/DLL failures are reported to the user
        return None, f"sounddevice import failed: {exc}"


def convert_to_wav(
    ffmpeg: str,
    source: Path,
    output: Path,
    *,
    sample_rate: int = 16000,
    timeout_s: int = 120,
) -> Path:
    output.parent.mkdir(parents=True, exist_ok=True)
    argv = [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-y",
        "-i",
        str(source),
        "-ar",
        str(sample_rate),
        "-ac",
        "1",
        "-c:a",
        "pcm_s16le",
        str(output),
    ]
    try:
        completed = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            shell=False,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SttError(f"Could not run FFmpeg for audio conversion: {exc}") from exc
    if completed.returncode != 0 or not output.is_file():
        detail = (completed.stderr or completed.stdout).strip().splitlines()
        raise SttError(
            f"Could not convert audio for STT: {detail[-1][:300] if detail else 'ffmpeg failed'}"
        )
    return output


class AudioSource(Protocol):
    @property
    def available(self) -> bool: ...

    def record(self, seconds: float, output: Path) -> Path: ...


class SoundDeviceSource:
    def __init__(self, *, sample_rate: int = 16000, device: str | int | None = None) -> None:
        self.sample_rate = sample_rate
        self.device = device

    @property
    def available(self) -> bool:
        return bool(self.input_devices())

    def input_devices(self) -> list[dict[str, Any]]:
        sd, _error = _sounddevice_module()
        if sd is None:
            return []
        try:
            rows = []
            for index, device in enumerate(sd.query_devices()):
                if int(device.get("max_input_channels") or 0) <= 0:
                    continue
                rows.append(
                    {
                        "index": index,
                        "name": str(device.get("name") or ""),
                        "channels": int(device.get("max_input_channels") or 0),
                        "sample_rate": int(device.get("default_samplerate") or 0),
                    }
                )
            return rows
        except Exception:  # noqa: BLE001 - a broken audio driver is reported in status()
            return []

    def status(self) -> dict[str, Any]:
        devices = self.input_devices()
        module = _module_present("sounddevice")
        _sd, error = _sounddevice_module()
        available = bool(devices)
        if available:
            detail = f"{len(devices)} input device(s); default={devices[0]['name']}"
        elif not module:
            detail = "sounddevice not installed for this Python interpreter"
        elif error:
            detail = error
        else:
            detail = "sounddevice installed but no microphone was found"
        return {
            "backend": "sounddevice",
            "available": available,
            "module": module,
            "detail": detail,
            "input_devices": devices,
            "sample_rate": self.sample_rate,
            "hint": ""
            if available
            else (
                "Connect a microphone, then allow microphone access in Windows Settings > Privacy > Microphone."
                if module
                else "Install sounddevice into the same Python environment: python -m pip install sounddevice"
            ),
        }

    def _device_index(self, sd: Any, devices: list[dict[str, Any]]) -> int | None:
        if isinstance(self.device, int):
            return self.device
        if isinstance(self.device, str):
            for row in devices:
                if self.device.lower() in row["name"].lower():
                    return int(row["index"])
            return None
        try:
            default_in = int(sd.default.device[0])
        except (AttributeError, IndexError, TypeError, ValueError):
            default_in = -1
        if any(row["index"] == default_in for row in devices):
            return default_in
        return int(devices[0]["index"])

    def record(self, seconds: float, output: Path) -> Path:
        sd, error = _sounddevice_module()
        if sd is None:
            raise DependencyError(
                "Microphone capture is not available.",
                hint=f"{error}. Install it with: python -m pip install sounddevice",
            )
        devices = self.input_devices()
        if not devices:
            raise DependencyError(
                "No microphone input device was found.",
                hint="Connect a microphone and allow access in Windows Settings > Privacy > Microphone.",
            )
        device = self._device_index(sd, devices)
        if device is None:
            raise DependencyError(
                f"No microphone matching {self.device!r} was found.",
                hint="Use 'mahi voice status --json' to list input devices.",
            )

        frames = max(1, int(self.sample_rate * max(0.2, seconds)))
        try:
            audio = sd.rec(
                frames, samplerate=self.sample_rate, channels=1, dtype="int16", device=device
            )
            sd.wait()
        except Exception as exc:  # PortAudio raises platform-specific errors
            raise SttError(
                f"Microphone capture failed: {exc}",
                hint="Check Windows microphone permissions and the selected input device.",
            ) from exc
        output.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(output), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(self.sample_rate)
            handle.writeframes(audio.tobytes())
        return output


@dataclass(frozen=True)
class ListenResult:
    transcript: Transcript
    wake: WakeMatch | None
    command: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "transcript": self.transcript.as_dict(),
            "wake": self.wake.as_dict() if self.wake else None,
            "command": self.command,
        }


class ContinuousListener:
    def __init__(
        self,
        source: AudioSource,
        stt: SpeechToText,
        *,
        wake_words: tuple[str, ...] = ("hey mahi", "mahi", "friday"),
        seconds: float = 6.0,
        language: str = "auto",
        keep_audio: bool = False,
    ) -> None:
        self.source = source
        self.stt = stt
        self.detector = WakeWordDetector(wake_words)
        self.seconds = seconds
        self.language = language
        self.keep_audio = keep_audio

    @property
    def available(self) -> bool:
        return self.source.available and self.stt.available

    def status(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "audio": getattr(self.source, "status", lambda: {"available": self.source.available})(),
            "stt": self.stt.status(),
            "wake": self.detector.status(),
            "seconds": self.seconds,
            "language": self.language,
            "keep_audio": self.keep_audio,
        }

    def listen_once(self, *, output: Path, seconds: float | None = None) -> ListenResult:
        audio = self.source.record(seconds or self.seconds, output)
        try:
            transcript = self.stt.transcribe(audio, self.language)
        finally:
            if not self.keep_audio:
                audio.unlink(missing_ok=True)
        match = self.detector.detect(transcript.text)
        command = match.command if match else ""
        return ListenResult(transcript=transcript, wake=match, command=command)

    def run(
        self,
        *,
        output_dir: Path,
        max_turns: int | None = None,
        require_wake: bool = True,
        stop_event: threading.Event | None = None,
        on_result: Callable[[ListenResult], None] | None = None,
    ) -> list[ListenResult]:
        if not self.available:
            raise DependencyError(
                "Continuous listening needs both a microphone and a local STT backend.",
                hint="Run 'mahi voice status' for the missing pieces.",
            )
        output_dir.mkdir(parents=True, exist_ok=True)
        results: list[ListenResult] = []
        turns = 0
        while max_turns is None or turns < max_turns:
            if stop_event is not None and stop_event.is_set():
                break
            turns += 1
            audio = output_dir / f"listen-{turns:04d}.wav"
            try:
                result = self.listen_once(output=audio)
            except (DependencyError, SttError):
                time.sleep(0.2)
                continue
            if require_wake and result.wake is None:
                continue
            results.append(result)
            if on_result is not None:
                on_result(result)
        return results
