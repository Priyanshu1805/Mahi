"""Platform-specific publishing metadata with an LLM path and deterministic fallback."""

from __future__ import annotations

import re
from typing import Any

from app.core.errors import MahiError


def _clean(text: str, limit: int) -> str:
    value = " ".join(str(text).split())
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


def _tags(story: str, script: str, limit: int = 12) -> list[str]:
    words = re.findall(r"[a-zA-Z\u0900-\u097F]{4,}", f"{story} {script}".lower())
    stop = {
        "this", "that", "with", "your", "from", "what", "when", "have", "into",
        "video", "reel", "about", "will", "they", "their", "there", "then",
    }
    tags: list[str] = []
    for word in words:
        if word in stop or word in tags:
            continue
        tags.append(word)
        if len(tags) >= limit:
            break
    return tags or ["reels"]


def _normalize(raw: dict[str, Any], story: str, script: str) -> dict[str, Any]:
    youtube = raw.get("youtube") if isinstance(raw.get("youtube"), dict) else {}
    instagram = raw.get("instagram") if isinstance(raw.get("instagram"), dict) else {}
    title = _clean(str(youtube.get("title") or story or "MAHI reel"), 100)
    description = _clean(str(youtube.get("description") or script or story), 5000)
    tags = [
        str(tag).strip().lstrip("#")
        for tag in (youtube.get("tags") or _tags(story, script))
        if str(tag).strip()
    ]
    total = 0
    bounded_tags: list[str] = []
    for tag in tags:
        if total + len(tag) + 1 > 480:
            break
        bounded_tags.append(tag[:60])
        total += len(tag) + 1
    caption = _clean(str(instagram.get("caption") or script or story), 2200)
    hashtags = [
        "#" + str(tag).strip().lstrip("#")
        for tag in (instagram.get("hashtags") or [f"#{tag}" for tag in _tags(story, script, 8)])
        if str(tag).strip()
    ][:30]
    return {
        "youtube": {
            "title": title,
            "description": description,
            "tags": bounded_tags[:30],
        },
        "instagram": {
            "caption": caption,
            "hashtags": hashtags,
        },
    }


def deterministic_metadata(story: str, script: str) -> dict[str, Any]:
    return _normalize({}, story, script)


def generate_metadata(
    runner: Any,
    story: str,
    script: str,
    *,
    platform: str = "instagram",
    duration_seconds: float = 30.0,
    task_id: str | None = None,
) -> dict[str, Any]:
    """Generate metadata from the actual story/script; fall back locally on LLM failure."""
    try:
        result = runner.run(
            "A17",
            {
                "platform": platform,
                "duration_seconds": max(1.0, float(duration_seconds)),
                "current_dimensions": "720x1280",
            },
            task_id=task_id,
            context=(
                "Use the supplied story and script only. Do not invent claims. "
                f"Story: {story}\nScript: {script}"
            ),
            num_predict=700,
        )
        seo = result.output
        raw = {
            "youtube": {
                "title": seo.get("title"),
                "description": seo.get("description"),
                "tags": seo.get("hashtags"),
            },
            "instagram": {
                "caption": seo.get("description"),
                "hashtags": seo.get("hashtags"),
            },
        }
        return _normalize(raw, story, script)
    except MahiError:
        return deterministic_metadata(story, script)
