"""Voice readiness checks. Phase 7 is optional and never blocks the CLI."""

from __future__ import annotations

import importlib.util
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from app.core.errors import DependencyError


@dataclass(frozen=True)
class ComponentStatus:
    name: str
    available: bool
    detail: str
    install_hint: str

    def as_dict(self) -> dict[str, str | bool]:
        return {
            "name": self.name,
            "available": self.available,
            "detail": self.detail,
            "install_hint": self.install_hint,
        }


def _module_present(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def whisper_binary() -> str | None:
    configured = os.environ.get("MAHI_WHISPER_BIN", "")
    if configured and Path(configured).is_file():
        return configured
    for candidate in ("whisper-cli", "whisper", "main"):
        found = shutil.which(candidate)
        if found:
            return found
    return None


def whisper_model(root: Path) -> Path | None:
    configured = os.environ.get("MAHI_WHISPER_MODEL", "")
    if configured and Path(configured).is_file():
        return Path(configured)
    for candidate in ("ggml-base.en.bin", "ggml-base.bin", "ggml-small.bin"):
        path = root / "models" / candidate
        if path.is_file():
            return path
    return None


def piper_binary() -> str | None:
    return os.environ.get("MAHI_PIPER_BIN") or shutil.which("piper")


def check_voice_stack(root: Path) -> dict[str, object]:
    whisper = whisper_binary()
    model = whisper_model(root)
    piper = piper_binary()
    wake = _module_present("openwakeword")
    microphone = _module_present("sounddevice")

    components = [
        ComponentStatus(
            "whisper.cpp (speech-to-text)",
            bool(whisper and model),
            f"binary={whisper or 'not found'}, model={model.name if model else 'not found'}",
            "Download whisper.cpp and a ggml model; set MAHI_WHISPER_BIN and MAHI_WHISPER_MODEL.",
        ),
        ComponentStatus(
            "Piper (text-to-speech)",
            bool(piper),
            f"binary={piper or 'not found'}",
            "Install piper1-gpl and a voice model; set MAHI_PIPER_BIN.",
        ),
        ComponentStatus(
            "openWakeWord (Hey MAHI)",
            wake,
            "python package " + ("installed" if wake else "not installed"),
            "Optional: pip install openwakeword. Implement only after push-to-talk works.",
        ),
        ComponentStatus(
            "Microphone capture (push-to-talk)",
            microphone,
            "python package sounddevice " + ("installed" if microphone else "not installed"),
            "Optional: pip install sounddevice and check microphone permissions.",
        ),
    ]
    push_to_talk = bool(whisper and model and microphone)
    return {
        "phase": "phase_7_optional",
        "components": [c.as_dict() for c in components],
        "push_to_talk_ready": push_to_talk,
        "wake_word_ready": push_to_talk and wake,
        "note": "Voice is optional. The CLI works without any voice component.",
    }


def require_transcription(root: Path) -> tuple[str, Path]:
    binary = whisper_binary()
    model = whisper_model(root)
    if not binary or not model:
        raise DependencyError(
            "Local transcription is not configured.",
            hint="Install whisper.cpp, download a ggml model, then set MAHI_WHISPER_BIN "
            "and MAHI_WHISPER_MODEL. MAHI will not claim transcription without it.",
        )
    return binary, model
