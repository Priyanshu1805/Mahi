"""Local speech-to-text adapters: Vosk first, whisper.cpp / faster-whisper fallback."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import tempfile
import wave
from dataclasses import dataclass
from functools import wraps
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.core.errors import DependencyError, SttError
from app.core.resources import exclusive_compute

DEVANAGARI = re.compile(r"[\u0900-\u097F]")


def detect_language(text: str, fallback: str = "en") -> str:
    if DEVANAGARI.search(str(text or "")):
        return "hi"
    return fallback


def _module_present(name: str) -> bool:
    importlib.invalidate_caches()
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def discover_vosk_model(root: str | Path, language: str) -> Path | None:
    """Find a Vosk model even when setup wrote no config or used a custom folder."""
    models_dir = Path(root).expanduser() / "models"
    exact = models_dir / f"vosk-{language}"
    if (exact / "conf").is_dir():
        return exact
    if not models_dir.is_dir():
        return None
    tokens = {
        "en": ("en-us", "en_us", "-en-", "_en_", "english"),
        "hi": ("hi-in", "hi_in", "-hi-", "_hi_", "hindi"),
    }.get(language.lower(), ())
    matches = []
    for conf in sorted(models_dir.rglob("conf")):
        if not conf.is_dir():
            continue
        model = conf.parent
        name = model.name.lower()
        if any(token in name for token in tokens):
            matches.append(model)
    if matches:
        return matches[0]
    return None


def serialized_stt(method: Any) -> Any:
    @wraps(method)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        with exclusive_compute():
            return method(*args, **kwargs)

    return wrapper


@dataclass(frozen=True)
class Transcript:
    text: str
    language: str
    backend: str
    duration_s: float = 0.0
    raw: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "language": self.language,
            "backend": self.backend,
            "duration_seconds": self.duration_s,
        }


class SpeechToText:
    name = "none"

    @property
    def available(self) -> bool:
        return False

    def status(self) -> dict[str, Any]:
        return {"backend": self.name, "available": self.available, "hint": ""}

    def transcribe(self, audio: Path, language: str = "auto") -> Transcript:
        raise DependencyError(
            "No local speech-to-text backend is configured.",
            hint="Install Vosk or whisper.cpp, then run 'mahi voice status'.",
        )


class UnavailableSTT(SpeechToText):
    name = "unavailable"

    def __init__(self, reason: str, hint: str = "") -> None:
        self.reason = reason
        self.hint = hint

    def status(self) -> dict[str, Any]:
        return {
            "backend": self.name,
            "available": False,
            "reason": self.reason,
            "hint": self.hint,
        }

    def transcribe(self, audio: Path, language: str = "auto") -> Transcript:
        raise DependencyError(self.reason, hint=self.hint or None)


class WhisperCppSTT(SpeechToText):
    name = "whisper.cpp"

    def __init__(
        self,
        binary: str | Path | None,
        model: str | Path | None,
        *,
        root: str | Path | None = None,
        timeout_s: int = 300,
    ) -> None:
        self.root = Path(root).expanduser() if root else None
        self.binary = self._resolve_binary(binary, self.root)
        self.model = self._resolve_model(model, self.root)
        self.timeout_s = timeout_s

    @staticmethod
    def _resolve_binary(binary: str | Path | None, root: Path | None = None) -> Path | None:
        if binary:
            path = Path(binary).expanduser()
            if not path.is_absolute() and root is not None:
                path = root / path
            if path.is_file():
                return path
            found = shutil.which(str(binary))
            if found:
                return Path(found)
        if root is not None:
            tools = root / "tools" / "whisper.cpp"
            if tools.is_dir():
                for name in ("whisper-cli.exe", "whisper-cli", "main.exe"):
                    found = next((p for p in sorted(tools.rglob(name)) if p.is_file()), None)
                    if found is not None:
                        return found
        for candidate in ("whisper-cli", "whisper", "main"):
            found = shutil.which(candidate)
            if found:
                return Path(found)
        return None

    @staticmethod
    def _resolve_model(model: str | Path | None, root: Path | None = None) -> Path | None:
        if model:
            path = Path(model).expanduser()
            if not path.is_absolute() and root is not None:
                path = root / path
            if path.is_file():
                return path
        if root is not None:
            models = root / "models"
            for name in ("ggml-base.bin", "ggml-base.en.bin", "ggml-small.bin"):
                path = models / name
                if path.is_file():
                    return path
        return None

    @property
    def available(self) -> bool:
        return bool(self.binary and self.binary.is_file() and self.model and self.model.is_file())

    def status(self) -> dict[str, Any]:
        return {
            "backend": self.name,
            "available": self.available,
            "binary": str(self.binary or ""),
            "model": str(self.model or ""),
            "languages": ["auto", "en", "hi"],
        }

    @serialized_stt
    def transcribe(self, audio: Path, language: str = "auto") -> Transcript:
        if not self.available:
            raise DependencyError(
                "whisper.cpp is not configured.",
                hint="Set MAHI_WHISPER_BIN and MAHI_WHISPER_MODEL to a ggml model.",
            )
        if not audio.is_file():
            raise SttError(f"Audio file not found: {audio}")
        lang = "auto" if language in {"", "auto"} else language
        with tempfile.TemporaryDirectory(prefix="mahi-whisper-") as tmp:
            base = Path(tmp) / "transcript"
            argv = [
                str(self.binary),
                "-m",
                str(self.model),
                "-f",
                str(audio),
                "-l",
                lang,
                "-nt",
                "-oj",
                "-of",
                str(base),
            ]
            try:
                completed = subprocess.run(
                    argv,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=self.timeout_s,
                    shell=False,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise SttError(
                    f"whisper.cpp timed out after {self.timeout_s}s.",
                    hint="Use a smaller model or a shorter recording.",
                ) from exc
            except OSError as exc:
                raise SttError(f"Could not run whisper.cpp: {exc}") from exc
            if completed.returncode != 0:
                detail = (completed.stderr or completed.stdout).strip().splitlines()
                raise SttError(
                    f"whisper.cpp failed (exit {completed.returncode}): "
                    f"{detail[-1][:300] if detail else 'no details'}"
                )
            text = ""
            json_path = Path(str(base) + ".json")
            if json_path.is_file():
                try:
                    payload = json.loads(json_path.read_text(encoding="utf-8"))
                    text = self._extract(payload)
                except (OSError, json.JSONDecodeError):
                    text = ""
            if not text:
                text = completed.stdout.strip()
            text = " ".join(text.split())
            if not text:
                raise SttError("whisper.cpp produced no text.")
            return Transcript(
                text=text,
                language=detect_language(text, "en" if lang == "auto" else lang),
                backend=self.name,
                raw=completed.stdout,
            )

    @staticmethod
    def _extract(payload: Any) -> str:
        if isinstance(payload, dict):
            if isinstance(payload.get("text"), str):
                return payload["text"]
            rows = payload.get("transcription")
            if isinstance(rows, list):
                return " ".join(str(row.get("text", "")) for row in rows if isinstance(row, dict))
        return ""


class VoskSTT(SpeechToText):
    name = "vosk"

    def __init__(
        self,
        models: dict[str, str | Path],
        *,
        root: str | Path | None = None,
        sample_rate: int = 16000,
    ) -> None:
        self.root = Path(root).expanduser() if root else None
        self.models = {}
        for language, path in models.items():
            language = str(language).lower()
            if str(path).strip():
                candidate = Path(path).expanduser()
                if not candidate.is_absolute() and self.root is not None:
                    candidate = self.root / candidate
                if candidate.is_dir():
                    self.models[language] = candidate
                    continue
            if self.root is not None:
                discovered = discover_vosk_model(self.root, language)
                if discovered is not None:
                    self.models[language] = discovered
        self.sample_rate = sample_rate
        self._cache: dict[str, Any] = {}

    @property
    def available(self) -> bool:
        return _module_present("vosk") and any(path.is_dir() for path in self.models.values())

    def model_for(self, language: str) -> Path | None:
        if language in self.models:
            model = self.models[language]
            return model if model.is_dir() else None
        if language in {"en", "hi"}:
            return None
        for candidate in ("en", "hi"):
            if candidate in self.models and self.models[candidate].is_dir():
                return self.models[candidate]
        return None

    def status(self) -> dict[str, Any]:
        return {
            "backend": self.name,
            "available": self.available,
            "module": _module_present("vosk"),
            "models": {key: str(value) for key, value in self.models.items()},
            "hint": ""
            if self.available
            else "pip install vosk and download en/hi model folders; set MAHI_VOSK_MODEL_EN/HI.",
        }

    @serialized_stt
    def transcribe(self, audio: Path, language: str = "auto") -> Transcript:
        if not self.available:
            raise DependencyError(
                "Vosk is not configured.",
                hint="pip install vosk and download a model folder; set MAHI_VOSK_MODEL_EN or _HI.",
            )
        if not audio.is_file():
            raise SttError(f"Audio file not found: {audio}")
        import vosk  # optional dependency

        model_path = self.model_for(language)
        if model_path is None:
            raise SttError(f"No Vosk model is available for language '{language}'.")
        key = str(model_path)
        if key not in self._cache:
            self._cache[key] = vosk.Model(str(model_path))
        recognizer = vosk.KaldiRecognizer(self._cache[key], self.sample_rate)
        recognizer.SetWords(False)
        with wave.open(str(audio), "rb") as handle:
            if handle.getnchannels() != 1 or handle.getsampwidth() != 2:
                raise SttError("Vosk needs 16-bit mono WAV audio.")
            if handle.getframerate() != self.sample_rate:
                raise SttError(
                    f"Vosk needs {self.sample_rate} Hz audio; got {handle.getframerate()} Hz."
                )
            while True:
                chunk = handle.readframes(4000)
                if not chunk:
                    break
                recognizer.AcceptWaveform(chunk)
        payload = json.loads(recognizer.FinalResult() or "{}")
        text = " ".join(str(payload.get("text", "")).split())
        if not text:
            raise SttError("Vosk produced no text.")
        return Transcript(
            text=text,
            language=detect_language(text, "en" if language == "auto" else language),
            backend=self.name,
        )


class FasterWhisperSTT(SpeechToText):
    name = "faster-whisper"

    def __init__(self, model: str = "small", *, device: str = "auto", compute_type: str = "int8"):
        self.model_name = model
        self.device = device
        self.compute_type = compute_type
        self._model: Any = None

    @property
    def available(self) -> bool:
        return _module_present("faster_whisper")

    def status(self) -> dict[str, Any]:
        return {
            "backend": self.name,
            "available": self.available,
            "model": self.model_name,
            "hint": "" if self.available else "pip install faster-whisper",
        }

    @serialized_stt
    def transcribe(self, audio: Path, language: str = "auto") -> Transcript:
        if not self.available:
            raise DependencyError(
                "faster-whisper is not installed.",
                hint="pip install faster-whisper, then retry.",
            )
        from faster_whisper import WhisperModel  # optional dependency

        if self._model is None:
            self._model = WhisperModel(
                self.model_name, device=self.device, compute_type=self.compute_type
            )
        segments, info = self._model.transcribe(
            str(audio), language=None if language in {"", "auto"} else language
        )
        text = " ".join(segment.text.strip() for segment in segments).strip()
        if not text:
            raise SttError("faster-whisper produced no text.")
        return Transcript(
            text=text,
            language=detect_language(text, getattr(info, "language", "en") or "en"),
            backend=self.name,
        )


class FallbackSTT(SpeechToText):
    """Try local backends in order; only report success when one produced text."""

    name = "fallback"

    def __init__(self, backends: list[SpeechToText]) -> None:
        self.backends = [backend for backend in backends if backend.available]

    @property
    def available(self) -> bool:
        return bool(self.backends)

    def status(self) -> dict[str, Any]:
        return {
            "backend": self.name,
            "available": self.available,
            "backends": [backend.status() for backend in self.backends],
            "hint": "" if self.available else "Install Vosk, whisper.cpp, or faster-whisper.",
        }

    def transcribe(self, audio: Path, language: str = "auto") -> Transcript:
        errors: list[str] = []
        for backend in self.backends:
            try:
                return backend.transcribe(audio, language)
            except (DependencyError, SttError) as exc:
                errors.append(f"{backend.name}: {exc}")
        raise SttError(
            "No local speech-to-text backend produced a transcript."
            + (f" Tried: {'; '.join(errors)}" if errors else "")
        )


def build_stt(settings: Settings) -> SpeechToText:
    backend = settings.stt_backend
    vosk = VoskSTT(
        {"en": settings.vosk_model_en, "hi": settings.vosk_model_hi}, root=settings.root
    )
    whisper = WhisperCppSTT(
        settings.whisper_bin, settings.whisper_model, root=settings.root
    )
    faster = FasterWhisperSTT()
    if backend == "vosk":
        return vosk if vosk.available else UnavailableSTT(
            "Vosk was selected but is not ready.",
            "pip install vosk and set MAHI_VOSK_MODEL_EN / MAHI_VOSK_MODEL_HI.",
        )
    if backend in {"whisper", "whisper.cpp"}:
        return whisper if whisper.available else UnavailableSTT(
            "whisper.cpp was selected but is not ready.",
            "Set MAHI_WHISPER_BIN and MAHI_WHISPER_MODEL.",
        )
    if backend == "faster-whisper":
        return faster if faster.available else UnavailableSTT(
            "faster-whisper was selected but is not installed.",
            "pip install faster-whisper.",
        )
    ready = [candidate for candidate in (vosk, whisper, faster) if candidate.available]
    if len(ready) > 1:
        return FallbackSTT(ready)
    if ready:
        return ready[0]
    return UnavailableSTT(
        "No local speech-to-text backend is ready.",
        "Install Vosk or whisper.cpp, or pip install faster-whisper.",
    )
