"""ffprobe-based media inspection."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.errors import DependencyError, VideoError


@dataclass(frozen=True)
class MediaInfo:
    path: str
    size_bytes: int
    duration_s: float
    width: int
    height: int
    video_codec: str | None
    audio_codec: str | None
    format_name: str
    bit_rate: int | None = None

    @property
    def has_video(self) -> bool:
        return self.video_codec is not None

    @property
    def has_audio(self) -> bool:
        return self.audio_codec is not None

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "size_bytes": self.size_bytes,
            "duration_seconds": round(self.duration_s, 3),
            "width": self.width,
            "height": self.height,
            "video_codec": self.video_codec,
            "audio_codec": self.audio_codec,
            "format": self.format_name,
            "bit_rate": self.bit_rate,
            "has_video": self.has_video,
            "has_audio": self.has_audio,
        }


def _float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def probe(ffprobe_path: str, path: str | Path, *, timeout_s: float = 60) -> MediaInfo:
    media = Path(path)
    if not media.is_file():
        raise VideoError(f"Media file not found: {media}")
    argv = [
        ffprobe_path,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(media),
    ]
    try:
        completed = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            shell=False,
            check=False,
        )
    except FileNotFoundError as exc:
        raise DependencyError(
            f"ffprobe not found at '{ffprobe_path}'.",
            hint="Install FFmpeg and ensure ffprobe is on PATH (https://ffmpeg.org/download.html).",
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise VideoError(f"ffprobe timed out after {timeout_s:.0f}s on {media.name}.") from exc

    if completed.returncode != 0:
        raise VideoError(
            f"ffprobe could not read '{media.name}': {completed.stderr.strip()[:400]}",
            hint="Confirm the file is a valid media file and is not still downloading.",
        )
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise VideoError("ffprobe returned output that is not valid JSON.") from exc

    streams = payload.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    container = payload.get("format") or {}

    duration = _float(container.get("duration"))
    if duration <= 0 and video is not None:
        duration = _float(video.get("duration"))

    return MediaInfo(
        path=str(media),
        size_bytes=media.stat().st_size,
        duration_s=duration,
        width=int(video.get("width") or 0) if video else 0,
        height=int(video.get("height") or 0) if video else 0,
        video_codec=video.get("codec_name") if video else None,
        audio_codec=audio.get("codec_name") if audio else None,
        format_name=str(container.get("format_name") or ""),
        bit_rate=int(container["bit_rate"]) if container.get("bit_rate") else None,
    )
