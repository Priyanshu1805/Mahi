"""Asset value objects shared by providers, ranking, and the factory workflow."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class AssetCandidate:
    provider: str
    asset_id: str
    kind: str  # "video" | "image"
    download_url: str
    page_url: str = ""
    author: str = ""
    license: str = ""
    width: int = 0
    height: int = 0
    duration_s: float = 0.0
    query: str = ""
    local_path: Path | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "id": self.asset_id,
            "kind": self.kind,
            "download_url": self.download_url,
            "page_url": self.page_url,
            "author": self.author,
            "license": self.license,
            "width": self.width,
            "height": self.height,
            "duration_seconds": self.duration_s,
            "query": self.query,
            "local_path": str(self.local_path) if self.local_path else None,
        }


@dataclass(frozen=True)
class ChosenAsset:
    scene_index: int
    kind: str  # "video" | "image" | "card"
    path: Path | None
    provider: str
    page_url: str
    author: str
    license: str
    query: str
    fallback_text: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "scene_index": self.scene_index,
            "kind": self.kind,
            "path": str(self.path) if self.path else None,
            "provider": self.provider,
            "page_url": self.page_url,
            "author": self.author,
            "license": self.license,
            "query": self.query,
            "fallback_text": self.fallback_text,
        }


@dataclass(frozen=True)
class AssetSelection:
    assets: tuple[ChosenAsset, ...]
    limitations: tuple[str, ...]
    downloads: int
    cards: int
    attribution_path: Path | None
    providers_used: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "assets": [asset.as_dict() for asset in self.assets],
            "limitations": list(self.limitations),
            "downloads": self.downloads,
            "cards": self.cards,
            "attribution": str(self.attribution_path) if self.attribution_path else None,
            "providers_used": list(self.providers_used),
        }
