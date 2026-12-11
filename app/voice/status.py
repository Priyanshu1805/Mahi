"""Voice readiness checks. Phase 7 is optional and never blocks the CLI."""

from __future__ import annotations

import importlib.util
import os
import shutil
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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


def _voice_config(root: Path) -> dict[str, Any]:
    path = root / "config" / "config.toml"
    if not path.is_file():
        return {}
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    voice = raw.get("voice", {})
    return voice if isinstance(voice, dict) else {}


def whisper_binary(root: Path | None = None) -> str | None:
    configured = os.environ.get("MAHI_WHISPER_BIN", "")
    if configured and Path(configured).is_file():
        return configured
    if root is not None:
        config = _voice_config(root)
        candidate = str(config.get("whisper_bin") or "")
        if candidate and Path(candidate).is_file():
            return candidate
        tools = root / "tools" / "whisper.cpp"
        if tools.is_dir():
            for name in ("whisper-cli.exe", "whisper-cli", "main.exe"):
                found = next((path for path in sorted(tools.rglob(name)) if path.is_file()), None)
                if found is not None:
                    return str(found)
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


def piper_binary(root: Path | None = None) -> str | None:
    configured = os.environ.get("MAHI_PIPER_BIN", "")
    if configured and Path(configured).is_file():
        return configured
    if root is not None:
        candidate = str(_voice_config(root).get("piper_bin") or "")
        if candidate and Path(candidate).is_file():
            return candidate
    return shutil.which("piper") or shutil.which("piper.exe")


def piper_model(root: Path) -> Path | None:
    configured = os.environ.get("MAHI_PIPER_MODEL", "")
    if configured and Path(configured).is_file():
        return Path(configured)
    voice_config = _voice_config(root)
    models = voice_config.get("models", {})
    if isinstance(models, dict):
        for value in models.values():
            candidate = Path(str(value))
            if candidate.is_file():
                return candidate
    configured_model = str(voice_config.get("piper_model") or "")
    candidate = Path(configured_model)
    if configured_model and candidate.is_file():
        return candidate
    voices = root / "models" / "piper"
    if voices.is_dir():
        return next(iter(sorted(voices.glob("*.onnx"))), None)
    return None


def check_voice_stack(root: Path) -> dict[str, object]:
    whisper = whisper_binary(root)
    model = whisper_model(root)
    piper = piper_binary(root)
    piper_voice = piper_model(root)
    vosk = _module_present("vosk")
    voice_config = _voice_config(root)
    vosk_model = any(
        bool(os.environ.get(name)) and Path(os.environ[name]).is_dir()
        for name in ("MAHI_VOSK_MODEL_EN", "MAHI_VOSK_MODEL_HI")
    ) or any(
        bool(voice_config.get(name)) and Path(str(voice_config[name])).is_dir()
        for name in ("vosk_model_en", "vosk_model_hi")
    ) or any(
        (root / "models" / name / "conf").is_dir() for name in ("vosk-en", "vosk-hi")
    )
    stt_ready = bool(vosk and vosk_model) or bool(whisper and model)
    microphone = _module_present("sounddevice")

    components = [
        ComponentStatus(
            "Local STT (Vosk or whisper.cpp)",
            stt_ready,
            f"vosk={vosk and vosk_model}, whisper={bool(whisper and model)}",
            "Install Vosk and a model folder, or whisper.cpp and a ggml model.",
        ),
        ComponentStatus(
            "Piper (text-to-speech)",
            bool(piper and piper_voice),
            f"binary={piper or 'not found'}, model={piper_voice or 'not found'}",
            "Install Piper and English/Hindi voice models; set MAHI_PIPER_BIN and [voice.models].",
        ),
        ComponentStatus(
            "Wake words (transcript gate)",
            bool(stt_ready and microphone),
            "Hey MAHI / MAHI / FRIDAY are matched after local STT.",
            "Install sounddevice and a local STT backend.",
        ),
        ComponentStatus(
            "Microphone capture",
            microphone,
            "python package sounddevice " + ("installed" if microphone else "not installed"),
            "pip install sounddevice and check microphone permissions.",
        ),
    ]
    listening = bool(stt_ready and microphone)
    return {
        "phase": "phase_7_optional",
        "components": [c.as_dict() for c in components],
        "push_to_talk_ready": listening,
        "wake_word_ready": listening,
        "note": "Voice is optional. The CLI works without any voice component.",
    }


def require_transcription(root: Path) -> tuple[str, Path]:
    binary = whisper_binary(root)
    model = whisper_model(root)
    if not binary or not model:
        raise DependencyError(
            "Local transcription is not configured.",
            hint="Install whisper.cpp, download a ggml model, then set MAHI_WHISPER_BIN "
            "and MAHI_WHISPER_MODEL. MAHI will not claim transcription without it.",
        )
    return binary, model
