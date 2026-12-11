"""Safe FFmpeg invocation: argument lists only, one render at a time, validated output."""

from __future__ import annotations

import shutil
import subprocess
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from app.core.errors import DependencyError, VideoError
from app.core.resources import exclusive_compute
from app.video.probe import MediaInfo, probe
from app.video.profiles import VideoProfile

_RENDER_LOCK = threading.Lock()


def escape_filter_path(path: str | Path) -> str:
    """Escape a filesystem path for use inside an FFmpeg filter argument."""
    text = str(path).replace("\\", "/")
    return text.replace(":", r"\:").replace("'", r"\'")

INSTALL_HINT = (
    "Install FFmpeg (Windows: 'winget install --id Gyan.FFmpeg -e') and reopen "
    "PowerShell so ffmpeg and ffprobe are on PATH."
)


@dataclass(frozen=True)
class ToolPaths:
    ffmpeg: str
    ffprobe: str


@dataclass(frozen=True)
class RenderResult:
    output_path: Path
    operations: tuple[str, ...]
    argv: tuple[str, ...]
    validation: dict[str, Any]
    source_unchanged: bool


def discover_tools(ffmpeg_hint: str = "", ffprobe_hint: str = "") -> ToolPaths:
    ffmpeg = ffmpeg_hint or shutil.which("ffmpeg") or ""
    ffprobe = ffprobe_hint or shutil.which("ffprobe") or ""
    missing = [name for name, value in (("ffmpeg", ffmpeg), ("ffprobe", ffprobe)) if not value]
    if missing:
        raise DependencyError(
            f"Missing required tool(s): {', '.join(missing)}.",
            hint=INSTALL_HINT,
        )
    return ToolPaths(ffmpeg=ffmpeg, ffprobe=ffprobe)


def parse_time(value: str | float | None) -> float | None:
    """Parse 'SS', 'MM:SS', 'HH:MM:SS[.mmm]' or seconds into float seconds."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        seconds = float(value)
    else:
        text = str(value).strip()
        if not text:
            return None
        parts = text.split(":")
        if len(parts) > 3:
            raise VideoError(f"Invalid timestamp '{value}'.")
        try:
            numbers = [float(part) for part in parts]
        except ValueError as exc:
            raise VideoError(f"Invalid timestamp '{value}'.") from exc
        seconds = 0.0
        for number in numbers:
            seconds = seconds * 60 + number
    if seconds < 0:
        raise VideoError("Timestamps cannot be negative.")
    return seconds


def format_duration(seconds: float) -> str:
    total_ms = round(seconds * 1000)
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{ms:03d}"


class FFmpegEngine:
    def __init__(
        self,
        tools: ToolPaths,
        *,
        timeout_s: int = 1800,
        crf: int = 23,
        preset: str = "veryfast",
        codec: str = "libx264",
        log_dir: Path | None = None,
        on_progress: Callable[[str], None] | None = None,
    ) -> None:
        self.tools = tools
        self.timeout_s = timeout_s
        self.crf = crf
        self.preset = preset
        self.codec = codec
        self.log_dir = log_dir
        self.on_progress = on_progress or (lambda message: None)

    # ------------------------------------------------------------- plumbing
    def probe(self, path: str | Path) -> MediaInfo:
        return probe(self.tools.ffprobe, path)

    def _run(self, argv: Sequence[str], *, label: str) -> subprocess.CompletedProcess[str]:
        self.on_progress(f"{label}: started")
        try:
            completed = subprocess.run(
                list(argv),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_s,
                shell=False,
                check=False,
            )
        except FileNotFoundError as exc:
            raise DependencyError(
                f"ffmpeg not found at '{self.tools.ffmpeg}'.", hint=INSTALL_HINT
            ) from exc
        except OSError as exc:
            raise DependencyError(f"Could not start FFmpeg: {exc}", hint=INSTALL_HINT) from exc
        except subprocess.TimeoutExpired as exc:
            self._write_failure_log(label, argv, f"Timed out after {self.timeout_s}s")
            raise VideoError(
                f"FFmpeg timed out after {self.timeout_s}s during {label}.",
                hint="Use the 720p profile or trim the clip before rendering.",
            ) from exc

        if completed.returncode != 0:
            log_path = self._write_failure_log(label, argv, completed.stderr)
            raise VideoError(
                f"FFmpeg failed during {label} (exit {completed.returncode}): "
                f"{completed.stderr.strip().splitlines()[-1][:300] if completed.stderr.strip() else 'no details'}",
                hint=f"Full log: {log_path}",
            )
        self.on_progress(f"{label}: finished")
        return completed

    def _write_failure_log(
        self, label: str, argv: Sequence[str], stderr: str
    ) -> Path | None:
        if self.log_dir is None:
            return None
        self.log_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = self.log_dir / f"ffmpeg-{label}-{stamp}.log"
        path.write_text(
            "Command:\n"
            + " ".join(str(part) for part in argv)
            + "\n\nOutput:\n"
            + (stderr or "")
            + "\n",
            encoding="utf-8",
        )
        return path

    def _guard_output(self, source: Path, output: Path) -> None:
        if output.exists():
            raise VideoError(
                f"Refusing to overwrite existing file: {output.name}",
                hint="MAHI always writes a new unique output file.",
            )
        if source.exists() and output.resolve() == source.resolve():
            raise VideoError("Refusing to write over the source media file.")

    def _encode_args(self) -> list[str]:
        if self.codec == "h264_nvenc":
            video = [
                "-c:v",
                "h264_nvenc",
                "-preset",
                "p4",
                "-cq",
                str(self.crf),
                "-pix_fmt",
                "yuv420p",
            ]
        else:
            video = [
                "-c:v",
                "libx264",
                "-preset",
                self.preset,
                "-crf",
                str(self.crf),
                "-pix_fmt",
                "yuv420p",
            ]
        return [
            *video,
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
        ]

    def _render(
        self,
        argv: Sequence[str],
        output: Path,
        *,
        operations: Sequence[str],
        label: str,
        profile: VideoProfile | None = None,
        expect_audio: bool | None = None,
        source: Path,
        min_duration: float = 0.1,
    ) -> RenderResult:
        before = (source.stat().st_size, source.stat().st_mtime_ns) if source.exists() else None
        if not _RENDER_LOCK.acquire(timeout=5):
            raise VideoError(
                "Another render is already running.",
                hint="MAHI renders one video at a time by default on 8 GB machines.",
            )
        try:
            with exclusive_compute():
                self._run(argv, label=label)
            validation = self.validate(
                output,
                profile=profile,
                expect_audio=expect_audio,
                min_duration=min_duration,
            )
        except Exception:
            output.unlink(missing_ok=True)
            raise
        finally:
            _RENDER_LOCK.release()

        after = (source.stat().st_size, source.stat().st_mtime_ns) if source.exists() else None
        source_unchanged = before is not None and before == after
        return RenderResult(
            output_path=output,
            operations=tuple(operations),
            argv=tuple(str(part) for part in argv),
            validation=validation,
            source_unchanged=source_unchanged,
        )

    def validate(
        self,
        path: str | Path,
        *,
        profile: VideoProfile | None = None,
        expect_audio: bool | None = None,
        min_duration: float = 0.1,
    ) -> dict[str, Any]:
        media_path = Path(path)
        if not media_path.exists():
            raise VideoError(f"Expected output was not created: {media_path}")
        if media_path.stat().st_size <= 0:
            raise VideoError(f"Output file is empty: {media_path.name}")

        info = self.probe(media_path)
        if not info.has_video:
            raise VideoError(f"Output has no video stream: {media_path.name}")
        if info.duration_s < min_duration:
            raise VideoError(
                f"Output duration {info.duration_s:.2f}s is shorter than {min_duration:.2f}s."
            )
        if profile is not None and (info.width, info.height) != (profile.width, profile.height):
            raise VideoError(
                f"Output is {info.width}x{info.height}; expected "
                f"{profile.width}x{profile.height} for {profile.name}."
            )
        if expect_audio is True and not info.has_audio:
            raise VideoError("Output is missing the expected audio stream.")

        return {
            "exists": True,
            "size_bytes": info.size_bytes,
            "duration_seconds": round(info.duration_s, 3),
            "width": info.width,
            "height": info.height,
            "has_video": info.has_video,
            "has_audio": info.has_audio,
            "video_codec": info.video_codec,
            "audio_codec": info.audio_codec,
        }
