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
from app.voice.stt import discover_vosk_model
from app.voice.tts import discover_piper_voices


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
    importlib.invalidate_caches()
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _resolve(root: Path, value: str) -> Path | None:
    if not value.strip():
        return None
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = root / path
    return path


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
    if configured:
        path = _resolve(root or Path.cwd(), configured)
        if path and path.is_file():
            return str(path)
    if root is not None:
        config = _voice_config(root)
        candidate = _resolve(root, str(config.get("whisper_bin") or ""))
        if candidate and candidate.is_file():
            return str(candidate)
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
    if configured:
        path = _resolve(root, configured)
        if path and path.is_file():
            return path
    config = _voice_config(root)
    path = _resolve(root, str(config.get("whisper_model") or ""))
    if path and path.is_file():
        return path
    models = root / "models"
    for candidate in ("ggml-base.bin", "ggml-base.en.bin", "ggml-small.bin"):
        path = models / candidate
        if path.is_file():
            return path
    return next(iter(sorted(models.glob("ggml-*.bin"))), None) if models.is_dir() else None


def piper_binary(root: Path | None = None) -> str | None:
    configured = os.environ.get("MAHI_PIPER_BIN", "")
    if configured:
        path = _resolve(root or Path.cwd(), configured)
        if path and path.is_file():
            return str(path)
    if root is not None:
        candidate = _resolve(root, str(_voice_config(root).get("piper_bin") or ""))
        if candidate and candidate.is_file():
            return str(candidate)
    return shutil.which("piper") or shutil.which("piper.exe")


def piper_model(root: Path) -> Path | None:
    configured = os.environ.get("MAHI_PIPER_MODEL", "")
    if configured:
        path = _resolve(root, configured)
        if path and path.is_file():
            return path
    voice_config = _voice_config(root)
    models = voice_config.get("models", {})
    if isinstance(models, dict):
        for value in models.values():
            candidate = _resolve(root, str(value))
            if candidate and candidate.is_file():
                return candidate
    configured_model = str(voice_config.get("piper_model") or "")
    candidate = _resolve(root, configured_model)
    if candidate and candidate.is_file():
        return candidate
    discovered = discover_piper_voices(root)
    return next(iter(discovered.values()), None)


def check_voice_stack(root: Path) -> dict[str, object]:
    whisper = whisper_binary(root)
    model = whisper_model(root)
    piper = piper_binary(root)
    piper_voice = piper_model(root)
    piper_module = _module_present("piper_tts") or _module_present("piper")
    vosk = _module_present("vosk")
    voice_config = _voice_config(root)
    vosk_models = []
    for language, env_name, key in (
        ("en", "MAHI_VOSK_MODEL_EN", "vosk_model_en"),
        ("hi", "MAHI_VOSK_MODEL_HI", "vosk_model_hi"),
    ):
        configured = os.environ.get(env_name) or str(voice_config.get(key) or "")
        path = _resolve(root, configured)
        if path and path.is_dir():
            vosk_models.append(path)
            continue
        discovered = discover_vosk_model(root, language)
        if discovered is not None:
            vosk_models.append(discovered)
    vosk_model = bool(vosk_models)
    stt_ready = bool(vosk and vosk_model) or bool(whisper and model)
    microphone = _module_present("sounddevice")
    piper_ready = bool((piper_module or piper) and piper_voice)

    components = [
        ComponentStatus(
            "Local STT (Vosk or whisper.cpp)",
            stt_ready,
            f"vosk={vosk and vosk_model}, whisper={bool(whisper and model)}",
            "Install Vosk and a model folder, or whisper.cpp and a ggml model.",
        ),
        ComponentStatus(
            "Piper (text-to-speech)",
            piper_ready,
            f"backend={'piper_tts/python module' if piper_module else (piper or 'not found')}, "
            f"model={piper_voice or 'not found'}",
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
