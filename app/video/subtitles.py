"""SRT/VTT caption generation from an approved script (no fake transcription)."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path

from app.core.errors import UsageError, VideoError

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?।])\s+")


@dataclass(frozen=True)
class Cue:
    index: int
    start_s: float
    end_s: float
    text: str

    def as_dict(self) -> dict[str, str | int]:
        return {
            "index": self.index,
            "start": format_timestamp(self.start_s),
            "end": format_timestamp(self.end_s),
            "text": self.text,
        }


def format_timestamp(seconds: float) -> str:
    if seconds < 0:
        raise UsageError("Subtitle timestamps cannot be negative.")
    total_ms = round(seconds * 1000)
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def _wrap(text: str, max_chars: int) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current: list[str] = []
    for word in words:
        candidate = " ".join([*current, word])
        if len(candidate) > max_chars and current:
            lines.append(" ".join(current))
            current = [word]
        else:
            current.append(word)
    if current:
        lines.append(" ".join(current))
    return lines or [text.strip()]


def split_script(text: str, *, max_chars: int = 90) -> list[str]:
    cleaned = " ".join(text.split())
    if not cleaned:
        raise UsageError("Cannot build subtitles from an empty script.")
    chunks: list[str] = []
    for sentence in _SENTENCE_SPLIT.split(cleaned):
        sentence = sentence.strip()
        if not sentence:
            continue
        if len(sentence) <= max_chars:
            chunks.append(sentence)
        else:
            chunks.extend(_wrap(sentence, max_chars))
    return chunks


def build_cues(
    script: str, duration_s: float, *, max_chars: int = 90, min_cue_s: float = 1.0
) -> list[Cue]:
    if duration_s <= 0:
        raise UsageError("Subtitle duration must be positive.")
    chunks = split_script(script, max_chars=max_chars)
    total_ms = max(1, round(duration_s * 1000))
    max_cues = max(1, total_ms // 300)
    if len(chunks) > max_cues:
        size = math.ceil(len(chunks) / max_cues)
        chunks = [" ".join(chunks[i : i + size]) for i in range(0, len(chunks), size)]
        chunks = chunks[:max_cues]
    minimum_ms = max(300, min(round(min_cue_s * 1000), total_ms // len(chunks)))
    weights = [max(len(chunk), 1) for chunk in chunks]
    total_weight = sum(weights)
    cues: list[Cue] = []
    cursor_ms = 0
    remaining_ms = total_ms
    for position, (chunk, weight) in enumerate(zip(chunks, weights, strict=True)):
        scenes_left = len(chunks) - position
        if scenes_left == 1:
            length_ms = remaining_ms
        else:
            length_ms = max(minimum_ms, round(total_ms * weight / total_weight))
            length_ms = min(length_ms, remaining_ms - minimum_ms * (scenes_left - 1))
            length_ms = max(1, length_ms)
        end_ms = cursor_ms + length_ms
        cues.append(Cue(len(cues) + 1, cursor_ms / 1000, end_ms / 1000, chunk))
        cursor_ms = end_ms
        remaining_ms -= length_ms
    return cues


def render_srt(cues: list[Cue]) -> str:
    blocks: list[str] = []
    previous_end = -1.0
    for position, cue in enumerate(cues, start=1):
        if cue.end_s <= cue.start_s:
            raise VideoError(f"Cue {position} has a non-positive duration.")
        if cue.start_s < previous_end:
            raise VideoError(f"Cue {position} overlaps the previous cue.")
        previous_end = cue.end_s
        blocks.append(
            f"{position}\n{format_timestamp(cue.start_s)} --> {format_timestamp(cue.end_s)}\n"
            f"{cue.text}\n"
        )
    return "\n".join(blocks)


def write_srt(cues: list[Cue], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_srt(cues), encoding="utf-8")
    return path


def parse_srt(content: str) -> list[Cue]:
    cues: list[Cue] = []
    blocks = re.split(r"\r?\n\r?\n", content.strip())
    pattern = re.compile(
        r"(\d{2}):(\d{2}):(\d{2}),(\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2}),(\d{3})"
    )
    for block in blocks:
        lines = [line for line in block.splitlines() if line.strip()]
        if len(lines) < 2:
            continue
        match = pattern.search(lines[1])
        if not match:
            raise VideoError(f"Invalid SRT timestamp line: {lines[1]!r}")
        nums = [int(value) for value in match.groups()]
        start = nums[0] * 3600 + nums[1] * 60 + nums[2] + nums[3] / 1000
        end = nums[4] * 3600 + nums[5] * 60 + nums[6] + nums[7] / 1000
        cues.append(Cue(len(cues) + 1, start, end, " ".join(lines[2:])))
    return cues


def to_vtt(cues: list[Cue]) -> str:
    lines = ["WEBVTT", ""]
    for cue in cues:
        lines.append(
            f"{format_timestamp(cue.start_s).replace(',', '.')} --> "
            f"{format_timestamp(cue.end_s).replace(',', '.')}"
        )
        lines.append(cue.text)
        lines.append("")
    return "\n".join(lines)
