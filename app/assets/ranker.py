"""Deterministic asset ranking. No model call, no hidden preferences."""

from __future__ import annotations

from app.assets.models import AssetCandidate


def score(
    candidate: AssetCandidate,
    query: str,
    *,
    target_duration_s: float = 0.0,
    prefer_vertical: bool = True,
    context: str = "",
) -> float:
    tokens = [token for token in f"{query} {context}".lower().split() if token]
    haystack = " ".join(
        [
            candidate.asset_id,
            candidate.query,
            candidate.local_path.name if candidate.local_path else "",
            candidate.local_path.parent.name if candidate.local_path else "",
        ]
    ).lower()
    overlap = sum(1 for token in tokens if token in haystack)
    value = (overlap / max(1, len(tokens))) * 2.0

    # Prefer a candidate whose own query phrase appears in the scene query.
    query_phrase = " ".join(candidate.query.lower().split())
    if query_phrase and query_phrase in query.lower():
        value += 0.6
    if candidate.provider == "library":
        value += 0.75
    if candidate.kind == "video":
        value += 0.35
    if candidate.width and candidate.height:
        portrait = candidate.height >= candidate.width
        value += 0.4 if portrait == prefer_vertical else -0.15
        value += min(1.0, candidate.height / 1280) * 0.25
    if target_duration_s > 0 and candidate.duration_s > 0:
        value -= min(1.0, abs(candidate.duration_s - target_duration_s) / target_duration_s) * 0.3
    return round(value, 4)


def rank(
    candidates: list[AssetCandidate],
    query: str,
    *,
    target_duration_s: float = 0.0,
    prefer_vertical: bool = True,
    context: str = "",
) -> list[AssetCandidate]:
    return sorted(
        candidates,
        key=lambda candidate: score(
            candidate,
            query,
            target_duration_s=target_duration_s,
            prefer_vertical=prefer_vertical,
            context=context,
        ),
        reverse=True,
    )
