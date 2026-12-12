"""Piper text-to-speech adapter. Missing tools are reported, never faked."""

from __future__ import annotations

import importlib.util
import re
import shutil
import subprocess
import sys
from pathlib import Path

from app.core.config import Settings
from app.core.errors import TtsError

DEVANAGARI = re.compile(r"[\u0900-\u097F]")


def detect_tts_language(text: str, default: str = "en") -> str:
    return "hi" if DEVANAGARI.search(str(text or "")) else default

INSTALL_HINT = (
    "Install Piper (python -m pip install piper-tts) and download a voice .onnx model. "
    "MAHI can run the installed Python module even when piper.exe is not on PATH."
)


def discover_piper_voices(root: str | Path) -> dict[str, Path]:
    directory = Path(root).expanduser() / "models" / "piper"
    if not directory.is_dir():
        return {}
    voices: dict[str, Path] = {}
    for model in sorted(directory.glob("*.onnx")):
        name = model.name.lower()
        language = "hi" if any(token in name for token in ("hi_", "-hi-", "hindi")) else "en"
        voices.setdefault(language, model)
    return voices


class PiperTTS:
    def __init__(
        self,
        binary: str | Path | None,
        model: str | Path | None,
        *,
        timeout_s: int = 180,
    ) -> None:
        self.binary = self._resolve_binary(binary)
        self.module = self.binary is None and self._module_available()
        self.model = Path(model).expanduser() if model else None
        self.timeout_s = timeout_s

    @staticmethod
    def _module_available() -> bool:
        try:
            return importlib.util.find_spec("piper") is not None
        except (ImportError, ValueError):
            return False

    @classmethod
    def from_settings(cls, settings: Settings) -> PiperTTS:
        return cls(settings.piper_bin, settings.piper_model)

    @staticmethod
    def _resolve_binary(binary: str | Path | None) -> Path | None:
        if binary:
            path = Path(binary).expanduser()
            if path.is_file():
                return path
            found = shutil.which(str(binary))
            if found:
                return Path(found)
        found = shutil.which("piper") or shutil.which("piper.exe")
        return Path(found) if found else None

    @property
    def available(self) -> bool:
        runner = bool(self.binary and self.binary.is_file()) or self.module
        return bool(runner and self.model and self.model.is_file())

    @property
    def mode(self) -> str:
        if self.binary and self.binary.is_file():
            return "binary"
        if self.module:
            return "python-module"
        return ""

    def _command(self) -> list[str]:
        if self.binary and self.binary.is_file():
            return [str(self.binary)]
        return [sys.executable, "-m", "piper"]

    def status(self) -> dict[str, object]:
        return {
            "available": self.available,
            "binary": str(self.binary) if self.binary else "",
            "model": str(self.model) if self.model else "",
            "mode": self.mode,
            "hint": "" if self.available else INSTALL_HINT,
        }

    def synthesize(self, text: str, output: Path) -> Path:
        if not self.available:
            raise TtsError("Piper TTS is not configured.", hint=INSTALL_HINT)
        if not text.strip():
            raise TtsError("Voiceover text is empty.")
        output.parent.mkdir(parents=True, exist_ok=True)
        if output.exists():
            raise TtsError(f"Refusing to overwrite voiceover file: {output.name}")
        argv = [
            *self._command(),
            "--model",
            str(self.model),
            "--output_file",
            str(output),
        ]
        try:
            completed = subprocess.run(
                argv,
                input=text,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_s,
                shell=False,
                check=False,
            )
        except FileNotFoundError as exc:
            raise TtsError("Piper binary disappeared before it could run.", hint=INSTALL_HINT) from exc
        except subprocess.TimeoutExpired as exc:
            raise TtsError(
                f"Piper timed out after {self.timeout_s}s.",
                hint="Use a shorter script or a smaller voice model.",
            ) from exc
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout).strip().splitlines()
            raise TtsError(
                f"Piper failed (exit {completed.returncode}): {detail[-1][:300] if detail else 'no details'}",
                hint=INSTALL_HINT,
            )
        if not output.is_file() or output.stat().st_size < 45:
            raise TtsError("Piper did not produce a usable WAV file.", hint=INSTALL_HINT)
        return output


class MultiVoiceTTS:
    """Piper with one model per language, selected from the text script."""

    def __init__(
        self,
        binary: str | Path | None,
        voices: dict[str, str | Path],
        *,
        fallback_model: str | Path | None = None,
        timeout_s: int = 180,
    ) -> None:
        self.binary = PiperTTS._resolve_binary(binary)
        self.module = self.binary is None and PiperTTS._module_available()
        self.voices = {
            str(language).lower(): Path(model).expanduser()
            for language, model in voices.items()
            if str(model).strip()
        }
        if fallback_model:
            self.voices.setdefault("en", Path(fallback_model).expanduser())
        self.timeout_s = timeout_s

    @classmethod
    def from_settings(cls, settings: Settings) -> MultiVoiceTTS:
        voices = dict(settings.piper_voices)
        fallback = settings.piper_model
        for language, model in discover_piper_voices(settings.root).items():
            voices.setdefault(language, str(model))
        return cls(settings.piper_bin, voices, fallback_model=fallback)

    def voice_model(self, language: str) -> Path | None:
        if language in self.voices:
            model = self.voices[language]
            return model if model.is_file() else None
        if language in {"en", "hi"}:
            return None
        for candidate in ("en", "hi"):
            if candidate in self.voices and self.voices[candidate].is_file():
                return self.voices[candidate]
        return None

    @property
    def available(self) -> bool:
        runner = bool(self.binary and self.binary.is_file()) or self.module
        return bool(runner and any(model.is_file() for model in self.voices.values()))

    @property
    def mode(self) -> str:
        if self.binary and self.binary.is_file():
            return "binary"
        if self.module:
            return "python-module"
        return ""

    def languages(self) -> list[str]:
        return sorted(
            language for language, model in self.voices.items() if model.is_file()
        )

    def status(self) -> dict[str, object]:
        return {
            "available": self.available,
            "binary": str(self.binary) if self.binary else "",
            "mode": self.mode,
            "languages": self.languages(),
            "voices": {key: str(value) for key, value in self.voices.items()},
            "hint": "" if self.available else INSTALL_HINT,
        }

    def synthesize(self, text: str, output: Path, language: str = "auto") -> Path:
        selected = detect_tts_language(text) if language in {"", "auto"} else language
        model = self.voice_model(selected)
        if model is None:
            raise TtsError(
                f"No Piper voice model is configured for language '{selected}'.",
                hint="Add [voice.models] en/hi model paths in config/config.toml.",
            )
        return PiperTTS(self.binary, model, timeout_s=self.timeout_s).synthesize(text, output)
