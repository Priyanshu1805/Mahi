"""Asset selection: local library first, then optional free stock providers."""

from __future__ import annotations

import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from app.assets.library import keywords, match_library
from app.assets.models import AssetCandidate, AssetSelection, ChosenAsset
from app.assets.providers import (
    USER_AGENT,
    StockProvider,
    build_providers,
    provider_status,
)
from app.assets.ranker import rank
from app.core.config import Settings
from app.core.errors import AssetError
from app.security.paths import PathGuard
from app.video.editing import scene_context_query

_EXTENSIONS = {
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/quicktime": ".mov",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}


def _safe_name(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-")
    return (cleaned or "asset")[:80]


def _extension(candidate: AssetCandidate, content_type: str) -> str:
    suffix = Path(urllib.parse.urlparse(candidate.download_url).path).suffix.lower()
    if suffix in {".mp4", ".webm", ".mov", ".jpg", ".jpeg", ".png", ".webp"}:
        return ".jpg" if suffix == ".jpeg" else suffix
    return _EXTENSIONS.get(content_type.split(";")[0].strip().lower(), ".mp4" if candidate.kind == "video" else ".jpg")


class AssetService:
    def __init__(
        self,
        settings: Settings,
        guard: PathGuard,
        *,
        providers: Sequence[StockProvider] | None = None,
        progress: Callable[[str], None] | None = None,
        min_interval_s: float = 0.2,
    ) -> None:
        self.settings = settings
        self.guard = guard
        self.providers = (
            list(providers)
            if providers is not None
            else build_providers(settings, min_interval_s=min_interval_s)
        )
        self._progress = progress or (lambda _message: None)

    def status(self) -> dict[str, Any]:
        library = self.settings.asset_library_dir
        files = [
            path
            for path in library.rglob("*")
            if path.is_file() and path.suffix.lower() in {".mp4", ".mov", ".mkv", ".webm", ".jpg", ".jpeg", ".png", ".webp"}
        ] if library and library.is_dir() else []
        cache = self.settings.asset_cache_dir
        cached = [
            path for path in cache.rglob("*") if path.is_file()
        ] if cache and cache.is_dir() else []
        return {
            "providers": provider_status(self.settings),
            "library_dir": str(library or ""),
            "library_files": len(files),
            "cache_dir": str(cache or ""),
            "cached_files": len(cached),
        }

    def search(
        self,
        query: str,
        kind: str = "video",
        *,
        remote: bool = True,
        per_page: int | None = None,
    ) -> list[AssetCandidate]:
        query = keywords(query) if query else "abstract"
        found = list(match_library(query, self.settings.asset_library_dir))
        if remote:
            for provider in self.providers:
                if not provider.supports(kind):
                    continue
                try:
                    found.extend(provider.search(query, kind, per_page=per_page))
                except AssetError:
                    continue
        return rank(found, query)

    def _download(self, candidate: AssetCandidate) -> Path:
        if not candidate.download_url:
            raise AssetError("Asset has no download URL.")
        scheme = urllib.parse.urlparse(candidate.download_url).scheme.lower()
        if scheme not in {"http", "https"}:
            raise AssetError("Asset download URL must use http or https.")
        cache_dir = self.settings.asset_cache_dir
        if cache_dir is None:
            raise AssetError("Asset cache directory is not configured.")
        cache_dir.mkdir(parents=True, exist_ok=True)
        prefix = _safe_name(f"{candidate.provider}-{candidate.asset_id}")
        existing = sorted(cache_dir.glob(f"{prefix}.*"))
        for path in existing:
            if path.is_file() and path.stat().st_size > 1024:
                return path

        max_bytes = max(1, self.settings.asset_max_download_mb) * 1024 * 1024
        request = urllib.request.Request(
            candidate.download_url, headers={"User-Agent": USER_AGENT}
        )
        partial: Path | None = None
        size = 0
        target: Path | None = None
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                content_type = (response.headers.get("Content-Type") or "").lower()
                expected = "video/" if candidate.kind == "video" else "image/"
                if not content_type.startswith(expected) and content_type != "application/octet-stream":
                    raise AssetError(
                        f"Provider returned {content_type or 'unknown content type'} for a {candidate.kind}."
                    )
                extension = _extension(candidate, content_type)
                target = cache_dir / f"{prefix}{extension}"
                partial = target.with_suffix(target.suffix + ".part")
                size = 0
                with partial.open("wb") as handle:
                    while True:
                        chunk = response.read(262_144)
                        if not chunk:
                            break
                        size += len(chunk)
                        if size > max_bytes:
                            raise AssetError(
                                f"Asset is larger than {self.settings.asset_max_download_mb} MB.",
                                hint="Raise assets.max_download_mb or choose a smaller asset.",
                            )
                        handle.write(chunk)
        except AssetError:
            if partial is not None:
                partial.unlink(missing_ok=True)
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if partial is not None:
                partial.unlink(missing_ok=True)
            raise AssetError(f"Asset download failed: {exc}") from exc

        if partial is None or target is None or size < 1024:
            if partial is not None:
                partial.unlink(missing_ok=True)
            raise AssetError("Downloaded asset is empty or too small.")
        partial.replace(target)
        self._progress(f"downloaded {candidate.provider} {candidate.kind} for '{candidate.query}'")
        return target

    def choose(
        self,
        scenes: Sequence[dict[str, Any]],
        descriptions: dict[int, str],
        task_dir: Path,
        *,
        max_downloads: int | None = None,
    ) -> AssetSelection:
        limit = self.settings.asset_downloads_per_task if max_downloads is None else max_downloads
        limitations: list[str] = []
        chosen_assets: list[ChosenAsset] = []
        downloads = 0
        cards = 0
        providers_used: set[str] = set()
        failed_providers: set[str] = set()

        def note(text: str) -> None:
            if text not in limitations:
                limitations.append(text)

        if not self.providers:
            note(
                "No stock-asset API keys are configured, so MAHI used the local library and "
                "generated text cards only."
            )

        scene_list = list(scenes)
        for position, scene in enumerate(scene_list):
            index = int(scene.get("index", len(chosen_assets) + 1))
            description = str(descriptions.get(index) or scene.get("visual") or "")
            neighbor = " ".join(
                str(item.get("visual") or "")
                for item in scene_list[max(0, position - 1) : position + 2]
                if item is not scene
            )
            query = scene_context_query(
                {**scene, "visual": f"{description} {scene.get('visual') or ''}"},
                neighbor,
            )
            target_duration = float(scene.get("duration_seconds") or 0)
            fallback = (
                str(scene.get("on_screen_text") or "").strip()
                or str(scene.get("narration_excerpt") or "").strip()
                or str(scene.get("visual") or "").strip()
                or f"Scene {index}"
            )

            candidates = list(match_library(query, self.settings.asset_library_dir))
            if not candidates and self.providers:
                for provider in self.providers:
                    if provider.name in failed_providers:
                        continue
                    for kind in ("video", "image"):
                        if not provider.supports(kind):
                            continue
                        try:
                            candidates.extend(provider.search(query, kind))
                        except AssetError as exc:
                            failed_providers.add(provider.name)
                            note(f"{provider.name} search failed: {exc.message}")
                            break

            ranked = rank(candidates, query, target_duration_s=target_duration)
            chosen: ChosenAsset | None = None
            for candidate in ranked[:3]:
                if candidate.local_path is not None:
                    chosen = ChosenAsset(
                        scene_index=index,
                        kind=candidate.kind,
                        path=candidate.local_path,
                        provider="library",
                        page_url="",
                        author="user-provided",
                        license="user-provided",
                        query=query,
                        fallback_text=fallback,
                    )
                    break
                if downloads >= limit:
                    note(
                        f"Stopped after {limit} downloads; remaining scenes use text cards."
                    )
                    break
                try:
                    path = self._download(candidate)
                except AssetError as exc:
                    note(f"Could not download {candidate.provider} asset: {exc.message}")
                    continue
                downloads += 1
                providers_used.add(candidate.provider)
                chosen = ChosenAsset(
                    scene_index=index,
                    kind=candidate.kind,
                    path=path,
                    provider=candidate.provider,
                    page_url=candidate.page_url,
                    author=candidate.author,
                    license=candidate.license,
                    query=query,
                    fallback_text=fallback,
                )
                break

            if chosen is None:
                cards += 1
                chosen = ChosenAsset(
                    scene_index=index,
                    kind="card",
                    path=None,
                    provider="generated",
                    page_url="",
                    author="MAHI",
                    license="local text card",
                    query=query,
                    fallback_text=fallback,
                )
            chosen_assets.append(chosen)

        attribution = self._write_attribution(task_dir, chosen_assets)
        if cards:
            note(f"{cards} scene(s) use generated text cards because no matching asset was available.")
        return AssetSelection(
            assets=tuple(chosen_assets),
            limitations=tuple(limitations),
            downloads=downloads,
            cards=cards,
            attribution_path=attribution,
            providers_used=tuple(sorted(providers_used)),
        )

    def write_attribution(
        self, task_dir: Path, assets: Sequence[ChosenAsset]
    ) -> Path | None:
        return self._write_attribution(task_dir, assets)

    def _write_attribution(
        self, task_dir: Path, assets: Sequence[ChosenAsset]
    ) -> Path | None:
        if not assets:
            return None
        lines = [
            "MAHI asset attribution",
            "=====================",
            "Stock assets are free-license files downloaded from the provider named below.",
            "Check the provider page and license before publishing. Text cards are generated",
            "locally by MAHI and carry no stock license.",
            "",
        ]
        for asset in assets:
            if asset.kind == "card":
                lines.append(f"Scene {asset.scene_index}: generated text card (MAHI)")
            elif asset.provider == "library":
                lines.append(
                    f"Scene {asset.scene_index}: local library file '{asset.path.name if asset.path else ''}' "
                    "(user-provided)"
                )
            else:
                lines.append(
                    f"Scene {asset.scene_index}: {asset.provider} | {asset.author or 'unknown author'} | "
                    f"{asset.page_url or 'no page URL'} | {asset.license}"
                )
        path = task_dir / "attribution.txt"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path
