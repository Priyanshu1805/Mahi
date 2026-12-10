"""Piper text-to-speech adapter. Missing tools are reported, never faked."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from app.core.config import Settings
from app.core.errors import TtsError

INSTALL_HINT = (
    "Install Piper (pip install piper-tts) and download a voice .onnx model, then set "
    "MAHI_PIPER_BIN and MAHI_PIPER_MODEL (or [voice] in config/config.toml)."
)


class PiperTTS:
    def __init__(
        self,
        binary: str | Path | None,
        model: str | Path | None,
        *,
        timeout_s: int = 180,
    ) -> None:
        self.binary = self._resolve_binary(binary)
        self.model = Path(model).expanduser() if model else None
        self.timeout_s = timeout_s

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
        return bool(
            self.binary
            and self.binary.is_file()
            and self.model
            and self.model.is_file()
        )

    def status(self) -> dict[str, object]:
        return {
            "available": self.available,
            "binary": str(self.binary) if self.binary else "",
            "model": str(self.model) if self.model else "",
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
            str(self.binary),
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
