"""Scene rendering: images with motion, video clips, and generated text cards."""

from __future__ import annotations

import re
import textwrap
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from app.assets.models import ChosenAsset
from app.core.errors import VideoError
from app.video.ffmpeg import FFmpegEngine, escape_filter_path
from app.video.profiles import VideoProfile

FONT_CANDIDATES = (
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "C:/Windows/Fonts/Nirmala.ttf",
    "C:/Windows/Fonts/NirmalaB.ttf",
    "C:/Windows/Fonts/mangal.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
)

CARD_COLORS = ("0x0F172A", "0x1E293B", "0x111827", "0x172554", "0x1F2937")
DEVANAGARI = re.compile(r"[\u0900-\u097F]")
DEVANAGARI_FONT_CANDIDATES = (
    "C:/Windows/Fonts/Nirmala.ttf",
    "C:/Windows/Fonts/NirmalaB.ttf",
    "C:/Windows/Fonts/mangal.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf",
)


def find_font(configured: str = "") -> Path | None:
    candidates = [configured, *FONT_CANDIDATES] if configured else list(FONT_CANDIDATES)
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    return None


class SceneRenderer:
    def __init__(self, engine: FFmpegEngine, *, font_file: str = "", fps: int = 30) -> None:
        self.engine = engine
        self.font = find_font(font_file)
        self.configured_font = bool(font_file)
        self.fps = fps

    def render(
        self,
        asset: ChosenAsset,
        scene: dict[str, Any],
        output: Path,
        profile: VideoProfile,
        *,
        text_overlay: bool = True,
    ) -> dict[str, Any]:
        duration = max(0.6, float(scene.get("duration_seconds") or 2))
        index = int(scene.get("index") or asset.scene_index)
        text = str(scene.get("on_screen_text") or "").strip() if text_overlay else ""
        if asset.kind == "video" and asset.path:
            result = self._video(asset.path, output, duration, profile, index, text)
        elif asset.kind == "image" and asset.path:
            result = self._image(asset.path, output, duration, profile, index, text)
        else:
            fallback = asset.fallback_text or str(scene.get("on_screen_text") or "")
            result = self._motion_card(
                output,
                duration,
                profile,
                index,
                fallback if text_overlay else "",
            )
        return {
            "scene_index": index,
            "kind": asset.kind,
            "output_path": str(result.output_path),
            "validation": result.validation,
            "font_used": bool(text and self._font_for(text)),
        }

    def _base_filter(self, profile: VideoProfile) -> str:
        return (
            f"scale={profile.width}:{profile.height}:force_original_aspect_ratio=increase,"
            f"crop={profile.width}:{profile.height}"
        )

    def _font_for(self, text: str) -> Path | None:
        if self.font is None or self.configured_font:
            return self.font
        if DEVANAGARI.search(text):
            for candidate in DEVANAGARI_FONT_CANDIDATES:
                if Path(candidate).is_file():
                    return Path(candidate)
        return self.font

    def _text_filter(self, text: str, work_dir: Path, index: int) -> str:
        font = self._font_for(text)
        if not text or font is None:
            return ""
        wrapped = textwrap.fill(" ".join(text.split()), width=24)
        text_file = work_dir / f"scene-{index:02d}-text.txt"
        text_file.write_text(wrapped, encoding="utf-8")
        return (
            f",drawtext=fontfile='{escape_filter_path(font)}':"
            f"textfile='{escape_filter_path(text_file)}':expansion=none:"
            "fontcolor=white:fontsize=44:line_spacing=12:"
            "box=1:boxcolor=black@0.35:boxborderw=26:"
            "x=(w-text_w)/2:y=h-text_h-140"
        )

    def _image(
        self,
        image: Path,
        output: Path,
        duration: float,
        profile: VideoProfile,
        index: int,
        text: str,
    ) -> Any:
        self.engine._guard_output(image, output)
        work_dir = output.parent
        motion = (
            f"zoompan=z='min(zoom+0.0012,1.12)':"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={profile.width}x{profile.height}:fps={self.fps}"
        )
        vf = (
            f"{self._base_filter(profile)},{motion}"
            f"{self._text_filter(text, work_dir, index)},format=yuv420p"
        )
        argv = [
            self.engine.tools.ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-n",
            "-loop",
            "1",
            "-framerate",
            str(self.fps),
            "-t",
            f"{duration:.3f}",
            "-i",
            str(image),
            "-vf",
            vf,
            "-an",
            "-t",
            f"{duration:.3f}",
            "-r",
            str(self.fps),
            *self.engine._encode_args(),
            str(output),
        ]
        return self.engine._render(
            argv,
            output,
            operations=("scene:image",),
            label=f"scene-{index:02d}",
            profile=profile,
            expect_audio=False,
            source=image,
            min_duration=duration * 0.8,
        )

    def _video(
        self,
        video: Path,
        output: Path,
        duration: float,
        profile: VideoProfile,
        index: int,
        text: str,
    ) -> Any:
        self.engine._guard_output(video, output)
        vf = (
            f"{self._base_filter(profile)},fps={self.fps}"
            f"{self._text_filter(text, output.parent, index)},format=yuv420p"
        )
        argv = [
            self.engine.tools.ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-n",
            "-stream_loop",
            "-1",
            "-i",
            str(video),
            "-t",
            f"{duration:.3f}",
            "-vf",
            vf,
            "-an",
            "-r",
            str(self.fps),
            *self.engine._encode_args(),
            str(output),
        ]
        return self.engine._render(
            argv,
            output,
            operations=("scene:video",),
            label=f"scene-{index:02d}",
            profile=profile,
            expect_audio=False,
            source=video,
            min_duration=duration * 0.8,
        )

    def _motion_card(
        self,
        output: Path,
        duration: float,
        profile: VideoProfile,
        index: int,
        text: str,
    ) -> Any:
        """Animated gradient/typography fallback instead of a static text slide."""
        if output.exists():
            raise VideoError(f"Refusing to overwrite existing file: {output.name}")
        color = CARD_COLORS[(index - 1) % len(CARD_COLORS)]
        accent = "0x5EEAD4" if index % 2 else "0x38BDF8"
        filters = [
            f"drawbox=x=0:y=0:w=iw:h=ih:color={color}@0.20:t=fill",
            f"drawbox=x=48:y=ih*0.17:w=iw-96:h=4:color={accent}@0.9:t=fill",
            f"drawbox=x=48:y=ih*0.83:w=iw-96:h=2:color={accent}@0.55:t=fill",
        ]
        font = self._font_for(text) if text else None
        if text and font is not None:
            text_file = output.parent / f"scene-{index:02d}-motion-text.txt"
            text_file.write_text(textwrap.fill(" ".join(text.split()), width=22), encoding="utf-8")
            filters.append(
                f"drawtext=fontfile='{escape_filter_path(font)}':"
                f"textfile='{escape_filter_path(text_file)}':expansion=none:"
                "fontcolor=white:fontsize=58:line_spacing=14:"
                "x=(w-text_w)/2:y=(h-text_h)/2:"
                "alpha='min(1,t/0.45)'"
            )
        filters.append("format=yuv420p")
        argv = [
            self.engine.tools.ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-n",
            "-f",
            "lavfi",
            "-i",
            (
                f"gradients=s={profile.width}x{profile.height}:"
                f"c0=0x0B1020:c1=0x172554:x0=0:y0=0:"
                f"x1={profile.width}:y1={profile.height}:d={duration:.3f}:r={self.fps}"
            ),
            "-vf",
            ",".join(filters),
            "-an",
            "-t",
            f"{duration:.3f}",
            *self.engine._encode_args(),
            str(output),
        ]
        return self.engine._render(
            argv,
            output,
            operations=("scene:motion_graphic",),
            label=f"scene-{index:02d}",
            profile=profile,
            expect_audio=False,
            source=output,
            min_duration=duration * 0.8,
        )

    def concat(
        self,
        scene_paths: Sequence[Path],
        output: Path,
        profile: VideoProfile,
        *,
        transition: str = "cut",
        transition_duration: float = 0.32,
    ) -> Any:
        if not scene_paths:
            raise VideoError("No scenes were rendered.")
        if transition != "cut" and len(scene_paths) > 1:
            return self._concat_xfade(
                scene_paths, output, profile, transition, transition_duration
            )
        first = scene_paths[0]
        self.engine._guard_output(first, output)
        list_file = output.with_name(output.stem + "-concat.txt")
        lines = []
        for path in scene_paths:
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
            "-an",
            "-r",
            str(self.fps),
            *self.engine._encode_args(),
            str(output),
        ]
        try:
            return self.engine._render(
                argv,
                output,
                operations=("scene:concat",),
                label="concat",
                profile=profile,
                expect_audio=False,
                source=first,
            )
        finally:
            list_file.unlink(missing_ok=True)

    def _concat_xfade(
        self,
        scene_paths: Sequence[Path],
        output: Path,
        profile: VideoProfile,
        transition: str,
        transition_duration: float,
    ) -> Any:
        first = scene_paths[0]
        self.engine._guard_output(first, output)
        supported = {"fade", "dissolve", "slideleft", "wipeleft", "smoothleft"}
        name = transition if transition in supported else "fade"
        duration = max(0.08, min(1.0, float(transition_duration)))
        durations = [self.engine.probe(path).duration_s for path in scene_paths]
        argv = [self.engine.tools.ffmpeg, "-hide_banner", "-nostdin", "-n"]
        for path in scene_paths:
            argv.extend(["-i", str(path)])
        filters: list[str] = []
        current = "[0:v]"
        offset = 0.0
        for index in range(1, len(scene_paths)):
            offset += durations[index - 1] - duration
            target = f"[vx{index}]"
            filters.append(
                f"{current}[{index}:v]xfade=transition={name}:"
                f"duration={duration:.3f}:offset={max(0.0, offset):.3f}{target}"
            )
            current = target
        argv.extend(
            [
                "-filter_complex",
                ";".join(filters),
                "-map",
                current,
                "-an",
                "-r",
                str(self.fps),
                *self.engine._encode_args(),
                str(output),
            ]
        )
        expected = max(0.5, sum(durations) - duration * (len(scene_paths) - 1))
        return self.engine._render(
            argv,
            output,
            operations=("scene:xfade_concat",),
            label="concat-xfade",
            profile=profile,
            expect_audio=False,
            source=first,
            min_duration=expected * 0.75,
        )

    def add_progress_bar(
        self,
        video: Path,
        output: Path,
        profile: VideoProfile,
        *,
        color: str = "0x5EEAD4",
    ) -> Any:
        self.engine._guard_output(video, output)
        duration = max(0.5, self.engine.probe(video).duration_s)
        track_height = max(6, round(profile.height * 0.006))
        marker_width = max(90, round(profile.width * 0.16))
        filter_complex = (
            f"[0:v][1:v]overlay=x=0:y=H-{track_height}:shortest=1[tracked];"
            f"[tracked][2:v]overlay=x='(W-w)*t/{duration:.3f}':"
            f"y=H-{track_height}:shortest=1[out]"
        )
        argv = [
            self.engine.tools.ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-n",
            "-i",
            str(video),
            "-f",
            "lavfi",
            "-i",
            f"color=c=0x334155@0.65:s={profile.width}x{track_height}:d={duration:.3f}:r={self.fps}",
            "-f",
            "lavfi",
            "-i",
            f"color=c={color}@0.95:s={marker_width}x{track_height}:d={duration:.3f}:r={self.fps}",
            "-filter_complex",
            filter_complex,
            "-map",
            "[out]",
            "-map",
            "0:a?",
            "-c:a",
            "copy",
            "-r",
            str(self.fps),
            *self.engine._encode_args(),
            str(output),
        ]
        return self.engine._render(
            argv,
            output,
            operations=("scene:progress_bar",),
            label="progress-bar",
            profile=profile,
            expect_audio=None,
            source=video,
            min_duration=duration * 0.75,
        )

    def add_voiceover(self, video: Path, audio: Path, output: Path) -> Any:
        self.engine._guard_output(video, output)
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
            "-af",
            "apad",
            "-shortest",
            "-movflags",
            "+faststart",
            str(output),
        ]
        return self.engine._render(
            argv,
            output,
            operations=("scene:voiceover",),
            label="voiceover",
            expect_audio=True,
            source=video,
        )
