"""Piper text-to-speech adapter. Missing tools are reported, never faked."""

from __future__ import annotations

import importlib
import importlib.util
import re
import shutil
import subprocess
import sys
import wave
from pathlib import Path

from app.core.config import Settings
from app.core.errors import TtsError

DEVANAGARI = re.compile(r"[\u0900-\u097F]")


def detect_tts_language(text: str, default: str = "en") -> str:
    return "hi" if DEVANAGARI.search(str(text or "")) else default

INSTALL_HINT = (
    "Install Piper (python -m pip install piper-tts) and download a voice .onnx model. "
    "MAHI runs the installed Python module even when piper.exe is not on PATH."
)
BLOCKED_HINT = (
    "Windows Application Control blocked piper.exe. MAHI can use the installed Piper "
    "Python package instead. Run 'python -m pip install piper-tts', then run "
    "'mahi voice status' and confirm the TTS backend is piper_tts or python -m piper_tts."
)
_BLOCKED_MARKERS = (
    "application control",
    "blocked this file",
    "winerror 4551",
)


def _module_name() -> str | None:
    for name in ("piper_tts", "piper"):
        try:
            if importlib.util.find_spec(name) is not None:
                return name
        except (ImportError, ValueError):
            continue
    return None


def _blocked_text(value: object) -> bool:
    text = str(value).lower()
    return any(marker in text for marker in _BLOCKED_MARKERS)


def _blocked_exception(exc: BaseException) -> bool:
    return getattr(exc, "winerror", None) == 4551 or _blocked_text(exc)


class _BackendFailure(Exception):
    def __init__(self, message: str, *, blocked: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.blocked = blocked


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
        self.module_name = _module_name()
        self.module = self.module_name is not None
        self.model = Path(model).expanduser() if model else None
        self.timeout_s = timeout_s
        self._binary_blocked = False
        self._backend = self.module_name or (self.binary.name if self.binary else "")

    @staticmethod
    def _module_available() -> bool:
        return _module_name() is not None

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
    def binary_blocked(self) -> bool:
        return self._binary_blocked

    @property
    def backend(self) -> str:
        return self._backend or "unavailable"

    @property
    def available(self) -> bool:
        runner = self.module or bool(self.binary and not self._binary_blocked)
        return bool(runner and self.model and self.model.is_file())

    @property
    def mode(self) -> str:
        if self._backend in {self.module_name, f"python -m {self.module_name}"}:
            return "python-module"
        if self._backend:
            return "binary"
        return ""

    def status(self) -> dict[str, object]:
        return {
            "available": self.available,
            "binary": str(self.binary) if self.binary else "",
            "binary_blocked": self._binary_blocked,
            "model": str(self.model) if self.model else "",
            "module": self.module_name or "",
            "mode": self.mode,
            "backend": self.backend,
            "hint": ""
            if self.available
            else (BLOCKED_HINT if self._binary_blocked else INSTALL_HINT),
        }

    def _command_args(self) -> list[str]:
        return ["--model", str(self.model), "--output_file"]

    def _synthesize_library(self, text: str, output: Path) -> None:
        if not self.module_name:
            raise _BackendFailure("The Piper Python module is not importable.")
        output.unlink(missing_ok=True)
        try:
            module = importlib.import_module(self.module_name)
            voice_class = getattr(module, "PiperVoice", None)
            if voice_class is None:
                raise RuntimeError("PiperVoice is not exported by the module")
            voice = voice_class.load(str(self.model))
            with wave.open(str(output), "wb") as wav_file:
                synthesize_wav = getattr(voice, "synthesize_wav", None)
                if callable(synthesize_wav):
                    synthesize_wav(text, wav_file)
                else:
                    voice.synthesize(text, wav_file)
            self._check_output(output)
        except _BackendFailure:
            output.unlink(missing_ok=True)
            raise
        except Exception as exc:
            output.unlink(missing_ok=True)
            raise _BackendFailure(
                f"{self.module_name} library failed: {exc}",
                blocked=_blocked_exception(exc),
            ) from exc

    def _synthesize_command(
        self, command: list[str], text: str, output: Path, *, backend: str
    ) -> None:
        output.unlink(missing_ok=True)
        argv = [*command, *self._command_args(), str(output)]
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
        except subprocess.TimeoutExpired as exc:
            output.unlink(missing_ok=True)
            raise _BackendFailure(
                f"{backend} timed out after {self.timeout_s}s.",
            ) from exc
        except OSError as exc:
            output.unlink(missing_ok=True)
            raise _BackendFailure(
                f"{backend} could not start: {exc}",
                blocked=_blocked_exception(exc),
            ) from exc
        if completed.returncode != 0:
            raw_detail = (completed.stderr or completed.stdout).strip()
            detail = raw_detail.splitlines()
            message = detail[-1][:300] if detail else "no details"
            output.unlink(missing_ok=True)
            raise _BackendFailure(
                f"{backend} failed (exit {completed.returncode}): {message}",
                blocked=_blocked_text(raw_detail),
            )
        self._check_output(output)

    @staticmethod
    def _check_output(output: Path) -> None:
        if not output.is_file() or output.stat().st_size < 45:
            output.unlink(missing_ok=True)
            raise _BackendFailure("Piper did not produce a usable WAV file.")

    def synthesize(self, text: str, output: Path) -> Path:
        if not self.available:
            hint = BLOCKED_HINT if self._binary_blocked else INSTALL_HINT
            raise TtsError("Piper TTS is not configured.", hint=hint)
        if not text.strip():
            raise TtsError("Voiceover text is empty.")
        output.parent.mkdir(parents=True, exist_ok=True)
        if output.exists():
            raise TtsError(f"Refusing to overwrite voiceover file: {output.name}")

        failures: list[str] = []
        if self.module_name:
            try:
                self._synthesize_library(text, output)
                self._backend = self.module_name
                return output
            except _BackendFailure as exc:
                failures.append(exc.message)
            try:
                backend = f"python -m {self.module_name}"
                self._synthesize_command(
                    [sys.executable, "-m", self.module_name],
                    text,
                    output,
                    backend=backend,
                )
                self._backend = backend
                return output
            except _BackendFailure as exc:
                failures.append(exc.message)

        if self.binary and not self._binary_blocked:
            try:
                self._synthesize_command(
                    [str(self.binary)], text, output, backend=self.binary.name
                )
                self._backend = self.binary.name
                return output
            except _BackendFailure as exc:
                self._binary_blocked = self._binary_blocked or exc.blocked
                failures.append(exc.message)

        detail = " | ".join(failures)[-900:]
        if self._binary_blocked:
            raise TtsError(
                "piper.exe was blocked by Windows Application Control and no "
                "Python Piper backend worked.",
                hint=BLOCKED_HINT,
            )
        raise TtsError(
            f"Piper TTS failed with every available backend: {detail or 'no backend available'}",
            hint=INSTALL_HINT,
        )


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
        self.module_name = _module_name()
        self.module = self.module_name is not None
        self.voices = {
            str(language).lower(): Path(model).expanduser()
            for language, model in voices.items()
            if str(model).strip()
        }
        if fallback_model:
            self.voices.setdefault("en", Path(fallback_model).expanduser())
        self.timeout_s = timeout_s
        self._binary_blocked = False
        self._backend = self.module_name or (self.binary.name if self.binary else "")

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
    def binary_blocked(self) -> bool:
        return self._binary_blocked

    @property
    def backend(self) -> str:
        return self._backend or "unavailable"

    @property
    def available(self) -> bool:
        runner = self.module or bool(self.binary and not self._binary_blocked)
        return bool(runner and any(model.is_file() for model in self.voices.values()))

    @property
    def mode(self) -> str:
        if self._backend in {self.module_name, f"python -m {self.module_name}"}:
            return "python-module"
        if self._backend:
            return "binary"
        return ""

    def languages(self) -> list[str]:
        return sorted(
            language for language, model in self.voices.items() if model.is_file()
        )

    def status(self) -> dict[str, object]:
        return {
            "available": self.available,
            "binary": str(self.binary) if self.binary else "",
            "binary_blocked": self._binary_blocked,
            "module": self.module_name or "",
            "mode": self.mode,
            "backend": self.backend,
            "languages": self.languages(),
            "voices": {key: str(value) for key, value in self.voices.items()},
            "hint": ""
            if self.available
            else (BLOCKED_HINT if self._binary_blocked else INSTALL_HINT),
        }

    def synthesize(self, text: str, output: Path, language: str = "auto") -> Path:
        selected = detect_tts_language(text) if language in {"", "auto"} else language
        model = self.voice_model(selected)
        if model is None:
            raise TtsError(
                f"No Piper voice model is configured for language '{selected}'.",
                hint="Add [voice.models] en/hi model paths in config/config.toml.",
            )
        runner = PiperTTS(self.binary, model, timeout_s=self.timeout_s)
        try:
            result = runner.synthesize(text, output)
        finally:
            self._backend = runner.backend
            self._binary_blocked = runner.binary_blocked
        return result
