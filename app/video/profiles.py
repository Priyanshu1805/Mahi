"""Output profiles for social video."""

from __future__ import annotations

from dataclasses import dataclass

from app.core.errors import UsageError


@dataclass(frozen=True)
class VideoProfile:
    name: str
    width: int
    height: int
    aspect_ratio: str
    description: str


PROFILES: dict[str, VideoProfile] = {
    "vertical_720": VideoProfile("vertical_720", 720, 1280, "9:16", "Fast 9:16 for low-memory machines."),
    "vertical_1080": VideoProfile("vertical_1080", 1080, 1920, "9:16", "Full 9:16 social export."),
    "landscape_1080": VideoProfile("landscape_1080", 1920, 1080, "16:9", "Full 16:9 landscape export."),
    "square_1080": VideoProfile("square_1080", 1080, 1080, "1:1", "Square feed export."),
}


def get_profile(name: str) -> VideoProfile:
    try:
        return PROFILES[name]
    except KeyError:
        raise UsageError(
            f"Unknown video profile '{name}'.",
            hint="Choose one of: " + ", ".join(sorted(PROFILES)),
        ) from None


def profile_names() -> list[str]:
    return sorted(PROFILES)
