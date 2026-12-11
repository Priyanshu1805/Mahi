"""Free stock-asset providers. No key means the provider is disabled, not broken."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from app.assets.models import AssetCandidate
from app.core.config import Settings
from app.core.errors import AssetError

USER_AGENT = "MAHI-AI/0.1 (local-first video assistant)"
MAX_JSON_BYTES = 2_000_000

LICENSES = {
    "pexels": ("Pexels License", "https://www.pexels.com/license/"),
    "pixabay": ("Pixabay Content License", "https://pixabay.com/service/license-summary/"),
    "unsplash": ("Unsplash License", "https://unsplash.com/license"),
}


def _request_json(url: str, headers: dict[str, str], timeout_s: float) -> Any:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **headers})
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            body = response.read(MAX_JSON_BYTES + 1)
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read(300).decode("utf-8", "replace")
        except OSError:
            detail = ""
        raise AssetError(
            f"Asset provider returned HTTP {exc.code}.",
            hint=detail or "Check the API key, quota, and network connection.",
        ) from exc
    except urllib.error.URLError as exc:
        raise AssetError(
            f"Cannot reach the asset provider: {exc.reason}",
            hint="Check the internet connection, or use the local asset library.",
        ) from exc
    except TimeoutError as exc:
        raise AssetError("Asset provider timed out.", hint="Retry or use local assets.") from exc
    if len(body) > MAX_JSON_BYTES:
        raise AssetError("Asset provider response was too large.")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AssetError("Asset provider returned invalid JSON.") from exc
    if not isinstance(payload, dict):
        raise AssetError("Asset provider returned an unexpected JSON shape.")
    return payload


class StockProvider:
    name = ""
    license_name = ""
    license_url = ""
    kinds: tuple[str, ...] = ("video", "image")

    def __init__(
        self,
        api_key: str,
        base_url: str,
        *,
        per_page: int = 5,
        timeout_s: float = 15.0,
        min_interval_s: float = 0.2,
    ) -> None:
        self.api_key = api_key.strip()
        self.base_url = base_url.rstrip("/")
        self.per_page = max(1, per_page)
        self.timeout_s = timeout_s
        self.min_interval_s = max(0.0, min_interval_s)
        self._last_request = 0.0

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    def supports(self, kind: str) -> bool:
        return kind in self.kinds

    def _throttle(self) -> None:
        if self.min_interval_s <= 0:
            return
        elapsed = time.monotonic() - self._last_request
        if elapsed < self.min_interval_s:
            time.sleep(self.min_interval_s - elapsed)
        self._last_request = time.monotonic()

    def _get(self, path: str, params: dict[str, Any], headers: dict[str, str]) -> Any:
        self._throttle()
        query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        return _request_json(f"{self.base_url}{path}?{query}", headers, self.timeout_s)

    def search(self, query: str, kind: str, per_page: int | None = None) -> list[AssetCandidate]:
        raise NotImplementedError


class PexelsProvider(StockProvider):
    name = "pexels"
    license_name, license_url = LICENSES["pexels"]

    def search(self, query: str, kind: str, per_page: int | None = None) -> list[AssetCandidate]:
        limit = per_page or self.per_page
        headers = {"Authorization": self.api_key}
        if kind == "video":
            payload = self._get(
                "/videos/search",
                {"query": query, "orientation": "portrait", "per_page": limit},
                headers,
            )
            return [
                c
                for item in (payload.get("videos") or [])
                if isinstance(item, dict) and (c := self._video(item, query))
            ]

        payload = self._get(
            "/v1/search",
            {"query": query, "orientation": "portrait", "per_page": limit},
            headers,
        )
        return [
            c
            for item in (payload.get("photos") or [])
            if isinstance(item, dict) and (c := self._photo(item, query))
        ]

    def _video(self, item: dict[str, Any], query: str) -> AssetCandidate | None:
        files = [
            file
            for file in item.get("video_files", [])
            if file.get("file_type") == "video/mp4" and file.get("link")
        ]
        if not files:
            return None
        files.sort(key=lambda file: abs(int(file.get("height") or 0) - 1280))
        best = files[0]
        user = item.get("user") or {}
        return AssetCandidate(
            provider=self.name,
            asset_id=str(item.get("id", "")),
            kind="video",
            download_url=str(best.get("link")),
            page_url=str(item.get("url", "")),
            author=str(user.get("name", "")),
            license=self.license_name,
            width=int(best.get("width") or item.get("width") or 0),
            height=int(best.get("height") or item.get("height") or 0),
            duration_s=float(item.get("duration") or 0),
            query=query,
        )

    def _photo(self, item: dict[str, Any], query: str) -> AssetCandidate | None:
        src = item.get("src") or {}
        url = src.get("large2x") or src.get("large") or src.get("original")
        if not url:
            return None
        return AssetCandidate(
            provider=self.name,
            asset_id=str(item.get("id", "")),
            kind="image",
            download_url=str(url),
            page_url=str(item.get("url", "")),
            author=str(item.get("photographer", "")),
            license=self.license_name,
            width=int(item.get("width") or 0),
            height=int(item.get("height") or 0),
            query=query,
        )


class PixabayProvider(StockProvider):
    name = "pixabay"
    license_name, license_url = LICENSES["pixabay"]

    def search(self, query: str, kind: str, per_page: int | None = None) -> list[AssetCandidate]:
        limit = per_page or self.per_page
        if kind == "video":
            payload = self._get(
                "/api/videos/",
                {
                    "key": self.api_key,
                    "q": query,
                    "video_type": "film",
                    "orientation": "vertical",
                    "per_page": limit,
                    "safesearch": "true",
                },
                {},
            )
            return [
                c
                for item in (payload.get("hits") or [])
                if isinstance(item, dict) and (c := self._video(item, query))
            ]

        payload = self._get(
            "/api/",
            {
                "key": self.api_key,
                "q": query,
                "image_type": "photo",
                "orientation": "vertical",
                "per_page": limit,
                "safesearch": "true",
            },
            {},
        )
        return [
            c
            for item in (payload.get("hits") or [])
            if isinstance(item, dict) and (c := self._photo(item, query))
        ]

    def _video(self, item: dict[str, Any], query: str) -> AssetCandidate | None:
        videos = item.get("videos") or {}
        for key in ("large", "medium", "small", "tiny"):
            file = videos.get(key) or {}
            if file.get("url"):
                return AssetCandidate(
                    provider=self.name,
                    asset_id=str(item.get("id", "")),
                    kind="video",
                    download_url=str(file["url"]),
                    page_url=str(item.get("pageURL", "")),
                    author=str(item.get("user", "")),
                    license=self.license_name,
                    width=int(file.get("width") or 0),
                    height=int(file.get("height") or 0),
                    duration_s=float(item.get("duration") or 0),
                    query=query,
                )
        return None

    def _photo(self, item: dict[str, Any], query: str) -> AssetCandidate | None:
        url = item.get("largeImageURL") or item.get("webformatURL")
        if not url:
            return None
        return AssetCandidate(
            provider=self.name,
            asset_id=str(item.get("id", "")),
            kind="image",
            download_url=str(url),
            page_url=str(item.get("pageURL", "")),
            author=str(item.get("user", "")),
            license=self.license_name,
            width=int(item.get("imageWidth") or 0),
            height=int(item.get("imageHeight") or 0),
            query=query,
        )


class UnsplashProvider(StockProvider):
    name = "unsplash"
    license_name, license_url = LICENSES["unsplash"]
    kinds = ("image",)

    def search(self, query: str, kind: str, per_page: int | None = None) -> list[AssetCandidate]:
        if kind != "image":
            return []
        payload = self._get(
            "/search/photos",
            {"query": query, "orientation": "portrait", "per_page": per_page or self.per_page},
            {"Authorization": f"Client-ID {self.api_key}"},
        )
        candidates: list[AssetCandidate] = []
        for item in payload.get("results") or []:
            if not isinstance(item, dict):
                continue
            urls = item.get("urls") or {}
            url = urls.get("regular") or urls.get("full")
            if not url:
                continue
            user = item.get("user") or {}
            links = item.get("links") or {}
            candidates.append(
                AssetCandidate(
                    provider=self.name,
                    asset_id=str(item.get("id", "")),
                    kind="image",
                    download_url=str(url),
                    page_url=str(links.get("html", "")),
                    author=str(user.get("name", "")),
                    license=self.license_name,
                    width=int(item.get("width") or 0),
                    height=int(item.get("height") or 0),
                    query=query,
                )
            )
        return candidates


PROVIDER_CLASSES = {
    "pexels": PexelsProvider,
    "pixabay": PixabayProvider,
    "unsplash": UnsplashProvider,
}


def build_providers(settings: Settings, *, min_interval_s: float = 0.2) -> list[StockProvider]:
    keys = {
        "pexels": settings.pexels_api_key,
        "pixabay": settings.pixabay_api_key,
        "unsplash": settings.unsplash_api_key,
    }
    bases = {
        "pexels": settings.pexels_base_url,
        "pixabay": settings.pixabay_base_url,
        "unsplash": settings.unsplash_base_url,
    }
    providers: list[StockProvider] = []
    for name in settings.asset_providers:
        cls = PROVIDER_CLASSES.get(name)
        if cls is None:
            continue
        provider = cls(
            keys.get(name, ""),
            bases.get(name, ""),
            per_page=settings.asset_per_page,
            min_interval_s=min_interval_s,
        )
        if provider.enabled:
            providers.append(provider)
    return providers


def provider_status(settings: Settings) -> list[dict[str, Any]]:
    keys = {
        "pexels": settings.pexels_api_key,
        "pixabay": settings.pixabay_api_key,
        "unsplash": settings.unsplash_api_key,
    }
    rows: list[dict[str, Any]] = []
    for name in settings.asset_providers:
        cls = PROVIDER_CLASSES.get(name)
        if cls is None:
            rows.append({"name": name, "enabled": False, "reason": "unknown provider"})
            continue
        key = keys.get(name, "")
        rows.append(
            {
                "name": name,
                "enabled": bool(key),
                "reason": "API key configured" if key else f"set {name.upper()}_API_KEY",
                "license": cls.license_name,
            }
        )
    return rows
