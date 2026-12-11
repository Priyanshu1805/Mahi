"""Local asset library: user-supplied images and clips, matched by filename."""

from __future__ import annotations

import re
from pathlib import Path

from app.assets.models import AssetCandidate

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
MEDIA_EXTENSIONS = IMAGE_EXTENSIONS | VIDEO_EXTENSIONS

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "in", "into",
    "is", "it", "of", "on", "or", "that", "the", "to", "with", "your", "you",
    "this", "these", "those", "shot", "close", "up", "view", "scene", "video",
    "image", "photo", "footage", "clip", "showing", "shows", "person", "people",
    "एक", "का", "की", "के", "को", "में", "पर", "से", "और", "है", "हैं", "यह", "वह",
}


def keywords(text: str, limit: int = 6) -> str:
    words = re.findall(r"[a-zA-Z\u0900-\u097F][a-zA-Z0-9\u0900-\u097F']+", str(text).lower())
    seen: list[str] = []
    for word in words:
        if word in STOPWORDS or word in seen:
            continue
        seen.append(word)
        if len(seen) >= limit:
            break
    return " ".join(seen) or "abstract"


def scan_library(directory: Path | None) -> list[AssetCandidate]:
    if directory is None or not directory.is_dir():
        return []
    candidates: list[AssetCandidate] = []
    for path in sorted(directory.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in MEDIA_EXTENSIONS:
            continue
        kind = "video" if path.suffix.lower() in VIDEO_EXTENSIONS else "image"
        candidates.append(
            AssetCandidate(
                provider="library",
                asset_id=path.stem,
                kind=kind,
                download_url="",
                page_url="",
                author="user-provided",
                license="user-provided",
                local_path=path,
                query="",
            )
        )
    return candidates


def match_library(query: str, directory: Path | None) -> list[AssetCandidate]:
    tokens = [token for token in query.lower().split() if token]
    if not tokens:
        return []
    matches: list[AssetCandidate] = []
    for candidate in scan_library(directory):
        haystack = candidate.local_path.as_posix().lower() if candidate.local_path else ""
        hits = sum(1 for token in tokens if token in haystack)
        if hits:
            matches.append(
                AssetCandidate(
                    provider=candidate.provider,
                    asset_id=candidate.asset_id,
                    kind=candidate.kind,
                    download_url="",
                    page_url="",
                    author=candidate.author,
                    license=candidate.license,
                    local_path=candidate.local_path,
                    query=query,
                )
            )
    return matches
