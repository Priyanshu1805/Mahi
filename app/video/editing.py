"""Story-aware editing helpers: reference pacing and scene context."""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from typing import Any

from app.assets.library import keywords


def _truncate(text: str, limit: int = 42) -> str:
    cleaned = " ".join(str(text).split())
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1].rstrip() + "…"


def _split_text(text: str) -> tuple[str, str] | None:
    sentences = [part.strip() for part in re.split(r"(?<=[.!?।])\s+", text) if part.strip()]
    if len(sentences) >= 2:
        middle = math.ceil(len(sentences) / 2)
        return " ".join(sentences[:middle]), " ".join(sentences[middle:])
    words = text.split()
    if len(words) >= 8:
        middle = math.ceil(len(words) / 2)
        return " ".join(words[:middle]), " ".join(words[middle:])
    return None


def apply_reference_pacing(
    scenes: Sequence[dict[str, Any]],
    target_duration: float,
    max_scenes: int,
    target_shot_s: float | None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Split overly long scenes so the edit follows the reference shot rhythm."""
    if not scenes or not target_shot_s or target_shot_s <= 0:
        return [dict(scene) for scene in scenes], None
    desired = max(1, min(max_scenes, round(target_duration / max(0.8, target_shot_s))))
    working = [dict(scene) for scene in scenes]
    split_count = 0
    while len(working) < desired:
        candidates = sorted(
            range(len(working)),
            key=lambda index: float(working[index].get("duration_seconds") or 0),
            reverse=True,
        )
        split_done = False
        for index in candidates:
            scene = working[index]
            source = str(
                scene.get("narration_excerpt")
                or scene.get("on_screen_text")
                or scene.get("visual")
                or ""
            ).strip()
            halves = _split_text(source)
            if halves is None:
                continue
            left, right = halves
            first = dict(scene)
            second = dict(scene)
            first["narration_excerpt"] = left
            first["on_screen_text"] = _truncate(left)
            second["narration_excerpt"] = right
            second["on_screen_text"] = _truncate(right)
            duration = max(1.0, float(scene.get("duration_seconds") or 2.0))
            first["duration_seconds"] = duration / 2
            second["duration_seconds"] = duration / 2
            working[index : index + 1] = [first, second]
            split_count += 1
            split_done = True
            break
        if not split_done:
            break
    for index, scene in enumerate(working, start=1):
        scene["index"] = index
    total = sum(float(scene.get("duration_seconds") or 0) for scene in working) or 1.0
    scale = target_duration / total
    for scene in working:
        scene["duration_seconds"] = round(
            max(0.8, float(scene.get("duration_seconds") or 0) * scale), 3
        )
    note = None
    if split_count:
        note = (
            f"Reference pacing split {split_count} scene(s) to target "
            f"{target_shot_s:.1f}s shots ({len(working)} scenes total)."
        )
    return working, note


def scene_context_query(scene: dict[str, Any], neighbor_text: str = "") -> str:
    """Build a B-roll query from visual intent, narration, and adjacent context."""
    parts = [
        str(scene.get("visual") or ""),
        str(scene.get("narration_excerpt") or ""),
        str(scene.get("on_screen_text") or ""),
        neighbor_text,
    ]
    query = keywords(" ".join(parts), limit=10)
    return query or "abstract background"
