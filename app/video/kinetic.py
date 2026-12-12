"""ASS caption writer with optional kinetic (pop/fade) styling."""

from __future__ import annotations

import textwrap
from pathlib import Path
from typing import Sequence

from app.video.profiles import VideoProfile
from app.video.subtitles import Cue

_ASS_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: MAHI,{font},{font_size},&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,{outline},1,2,48,48,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def ass_timestamp(seconds: float) -> str:
    total_cs = max(0, round(seconds * 100))
    hours, rem = divmod(total_cs, 360_000)
    minutes, rem = divmod(rem, 6_000)
    secs, cs = divmod(rem, 100)
    return f"{hours}:{minutes:02d}:{secs:02d}.{cs:02d}"


def font_name(path: Path | None) -> str:
    if path is None:
        return "DejaVu Sans"
    name = path.name.lower()
    if "dejavusans" in name:
        return "DejaVu Sans"
    if "segoeuib" in name or "segoeui" in name:
        return "Segoe UI"
    if "arialbd" in name or "arial" in name:
        return "Arial"
    if "nirmala" in name:
        return "Nirmala UI"
    if "mangal" in name:
        return "Mangal"
    if "notosansdevanagari" in name:
        return "Noto Sans Devanagari"
    return path.stem


def _escape(text: str) -> str:
    return (
        str(text)
        .replace("\\", r"\\")
        .replace("{", r"\{")
        .replace("}", r"\}")
        .replace("\n", r"\N")
    )


def _wrapped(text: str, width: int = 24) -> str:
    lines = textwrap.wrap(" ".join(str(text).split()), width=width) or [str(text)]
    return r"\N".join(_escape(line) for line in lines)


def write_ass(
    cues: Sequence[Cue],
    path: Path,
    profile: VideoProfile,
    *,
    font_file: Path | None = None,
    mode: str = "kinetic",
) -> Path:
    """Write an ASS subtitle file. ``mode='kinetic'`` adds a short pop/fade."""
    font_size = max(34, min(68, round(profile.width * 0.075)))
    margin_v = max(110, round(profile.height * 0.12))
    outline = max(3, round(profile.width / 180))
    lines = [
        _ASS_HEADER.format(
            width=profile.width,
            height=profile.height,
            font=font_name(font_file),
            font_size=font_size,
            outline=outline,
            margin_v=margin_v,
        )
    ]
    for cue in cues:
        if cue.end_s <= cue.start_s:
            continue
        effect = ""
        if mode == "kinetic":
            effect = r"{\fad(90,70)\t(0,140,\fscx106\fscy106)}"
        lines.append(
            "Dialogue: 0,{start},{end},MAHI,,0,0,0,,{effect}{text}".format(
                start=ass_timestamp(cue.start_s),
                end=ass_timestamp(cue.end_s),
                effect=effect,
                text=_wrapped(cue.text),
            )
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path
