"""Deterministic video editing operations built on FFmpeg."""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

from app.core.errors import VideoError
from app.video.ffmpeg import (
    FFmpegEngine,
    RenderResult,
    escape_filter_path,
    format_duration,
    parse_time,
)
from app.video.profiles import get_profile

DEVANAGARI = re.compile(r"[\u0900-\u097F]")


class VideoEditor:
    def __init__(self, engine: FFmpegEngine) -> None:
        self.engine = engine

    def trim(
        self,
        source: Path,
        output: Path,
        *,
        start: str | float | None = None,
        end: str | float | None = None,
    ) -> RenderResult:
        self.engine._guard_output(source, output)
        info = self.engine.probe(source)
        if not info.has_video:
            raise VideoError(f"'{source.name}' has no video stream to trim.")
        start_s = parse_time(start) or 0.0
        end_s = parse_time(end)
        if end_s is None:
            end_s = info.duration_s
        if end_s <= start_s:
            raise VideoError(
                f"End time ({format_duration(end_s)}) must be after start "
                f"({format_duration(start_s)})."
            )
        if info.duration_s and start_s >= info.duration_s:
            raise VideoError(
                f"Start time {format_duration(start_s)} is beyond the clip "
                f"duration {format_duration(info.duration_s)}."
            )
        if info.duration_s and end_s > info.duration_s + 0.05:
            raise VideoError(
                f"End time {format_duration(end_s)} exceeds the clip duration "
                f"{format_duration(info.duration_s)}.",
                hint="Use 'mahi video probe' to check the real duration.",
            )
        duration = end_s - start_s
        argv = [
            self.engine.tools.ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-n",
            "-i",
            str(source),
            "-ss",
            f"{start_s:.3f}",
            "-t",
            f"{duration:.3f}",
            "-map",
            "0:v:0",
            "-map",
            "0:a?",
            *self.engine._encode_args(),
            str(output),
        ]
        return self.engine._render(
            argv,
            output,
            operations=("trim",),
            label="trim",
            expect_audio=None,
            source=source,
            min_duration=min(duration, 0.2),
        )

    def to_profile(self, source: Path, output: Path, profile_name: str) -> RenderResult:
        profile = get_profile(profile_name)
        self.engine._guard_output(source, output)
        info = self.engine.probe(source)
        if not info.has_video:
            raise VideoError(f"'{source.name}' has no video stream.")
        scale = (
            f"scale={profile.width}:{profile.height}:force_original_aspect_ratio=decrease,"
            f"pad={profile.width}:{profile.height}:(ow-iw)/2:(oh-ih)/2:color=black"
        )
        argv = [
            self.engine.tools.ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-n",
            "-i",
            str(source),
            "-vf",
            scale,
            "-map",
            "0:v:0",
            "-map",
            "0:a?",
            *self.engine._encode_args(),
            str(output),
        ]
        return self.engine._render(
            argv,
            output,
            operations=(f"resize_pad:{profile.name}",),
            label="profile",
            profile=profile,
            expect_audio=None,
            source=source,
        )

    def merge(
        self, sources: Sequence[Path], output: Path, *, profile_name: str | None = None
    ) -> RenderResult:
        if len(sources) < 2:
            raise VideoError("Merging needs at least two source files.")
        first = sources[0]
        self.engine._guard_output(first, output)
        infos = [self.engine.probe(path) for path in sources]
        for path, info in zip(sources, infos, strict=True):
            if not info.has_video:
                raise VideoError(f"'{path.name}' has no video stream.")
        sizes = {(info.width, info.height) for info in infos}
        if len(sizes) > 1:
            raise VideoError(
                "Merge inputs have different dimensions: "
                + ", ".join(f"{w}x{h}" for w, h in sorted(sizes)),
                hint="Convert each clip to the same profile with 'mahi video vertical' first.",
            )
        if len({info.has_audio for info in infos}) > 1:
            raise VideoError(
                "Merge inputs mix clips with and without audio.",
                hint="Add audio to the silent clip or remove audio before merging.",
            )

        list_file = output.with_name(output.stem + "-concat.txt")
        lines = []
        for path in sources:
            escaped = path.resolve().as_posix().replace("'", r"'\''")
            lines.append(f"file '{escaped}'")
        list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

        argv = [
            self.engine.tools.ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-n",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(list_file),
            *self.engine._encode_args(),
            str(output),
        ]
        profile = get_profile(profile_name) if profile_name else None
        try:
            return self.engine._render(
                argv,
                output,
                operations=("merge",),
                label="merge",
                profile=profile,
                expect_audio=infos[0].has_audio,
                source=first,
            )
        finally:
            list_file.unlink(missing_ok=True)

    def replace_audio(self, video: Path, audio: Path, output: Path) -> RenderResult:
        self.engine._guard_output(video, output)
        video_info = self.engine.probe(video)
        audio_info = self.engine.probe(audio)
        if not video_info.has_video:
            raise VideoError(f"'{video.name}' has no video stream.")
        if not audio_info.has_audio:
            raise VideoError(f"'{audio.name}' has no audio stream.")
        argv = [
            self.engine.tools.ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-n",
            "-i",
            str(video),
            "-i",
            str(audio),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-shortest",
            "-movflags",
            "+faststart",
            str(output),
        ]
        return self.engine._render(
            argv,
            output,
            operations=("replace_audio",),
            label="audio",
            expect_audio=True,
            source=video,
        )

    def burn_subtitles(self, video: Path, subtitles: Path, output: Path) -> RenderResult:
        self.engine._guard_output(video, output)
        if not subtitles.is_file():
            raise VideoError(f"Subtitle file not found: {subtitles}")
        if not self.engine.probe(video).has_video:
            raise VideoError(f"'{video.name}' has no video stream.")
        is_ass = subtitles.suffix.lower() == ".ass"
        subtitle_filter = (
            f"ass='{escape_filter_path(subtitles)}'"
            if is_ass
            else f"subtitles='{escape_filter_path(subtitles)}'"
        )
        if not is_ass and DEVANAGARI.search(
            subtitles.read_text(encoding="utf-8", errors="ignore")
        ):
            subtitle_filter += ":force_style='FontName=Nirmala UI,FontSize=20'"
        argv = [
            self.engine.tools.ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-n",
            "-i",
            str(video),
            "-vf",
            subtitle_filter,
            *self.engine._encode_args(),
            str(output),
        ]
        return self.engine._render(
            argv,
            output,
            operations=("burn_subtitles",),
            label="subtitles",
            expect_audio=None,
            source=video,
        )
