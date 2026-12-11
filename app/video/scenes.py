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
    ) -> dict[str, Any]:
        duration = max(0.6, float(scene.get("duration_seconds") or 2))
        index = int(scene.get("index") or asset.scene_index)
        text = str(scene.get("on_screen_text") or "").strip()
        if asset.kind == "video" and asset.path:
            result = self._video(asset.path, output, duration, profile, index, text)
        elif asset.kind == "image" and asset.path:
            result = self._image(asset.path, output, duration, profile, index, text)
        else:
            text = asset.fallback_text or text
            result = self._card(output, duration, profile, index, text)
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

    def _card(
        self,
        output: Path,
        duration: float,
        profile: VideoProfile,
        index: int,
        text: str,
    ) -> Any:
        if output.exists():
            raise VideoError(f"Refusing to overwrite existing file: {output.name}")
        color = CARD_COLORS[(index - 1) % len(CARD_COLORS)]
        vf = f"{self._text_filter(text, output.parent, index)},format=yuv420p"
        argv = [
            self.engine.tools.ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-n",
            "-f",
            "lavfi",
            "-i",
            f"color=c={color}:s={profile.width}x{profile.height}:d={duration:.3f}:r={self.fps}",
            "-vf",
            vf.lstrip(","),
            "-an",
            "-t",
            f"{duration:.3f}",
            *self.engine._encode_args(),
            str(output),
        ]
        return self.engine._render(
            argv,
            output,
            operations=("scene:card",),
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
    ) -> Any:
        if not scene_paths:
            raise VideoError("No scenes were rendered.")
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
