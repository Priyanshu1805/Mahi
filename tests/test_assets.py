"""Asset provider, library, ranking, and download tests with a local HTTP server."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from app.assets.library import keywords, match_library
from app.assets.providers import provider_status
from app.assets.ranker import rank
from app.assets.service import AssetService
from app.core.config import Settings
from app.security.paths import PathGuard


class FakeStockServer:
    def __init__(self, clip: Path, image: Path) -> None:
        self.clip = clip
        self.image = image
        self.requests: list[str] = []
        self.fail = False
        self._server: ThreadingHTTPServer | None = None

    @property
    def url(self) -> str:
        assert self._server is not None
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> FakeStockServer:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                return

            def _json(self, payload: dict[str, Any]) -> None:
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _media(self, path: Path, content_type: str) -> None:
                body = path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                outer.requests.append(self.path)
                if outer.fail:
                    self.send_response(500)
                    self.end_headers()
                    return
                base = outer.url
                if self.path.startswith("/media/clip.mp4"):
                    self._media(outer.clip, "video/mp4")
                elif self.path.startswith("/media/image.jpg"):
                    self._media(outer.image, "image/jpeg")
                elif self.path.startswith("/videos/search"):
                    self._json(
                        {
                            "videos": [
                                {
                                    "id": 11,
                                    "width": 1080,
                                    "height": 1920,
                                    "duration": 4,
                                    "url": "https://example.test/video/11",
                                    "user": {"name": "Video Author"},
                                    "video_files": [
                                        {
                                            "file_type": "video/mp4",
                                            "width": 1080,
                                            "height": 1920,
                                            "link": f"{base}/media/clip.mp4",
                                        }
                                    ],
                                }
                            ]
                        }
                    )
                elif self.path.startswith("/v1/search"):
                    self._json(
                        {
                            "photos": [
                                {
                                    "id": 12,
                                    "width": 1080,
                                    "height": 1920,
                                    "url": "https://example.test/photo/12",
                                    "photographer": "Photo Author",
                                    "src": {"large2x": f"{base}/media/image.jpg"},
                                }
                            ]
                        }
                    )
                elif self.path.startswith("/api/videos/"):
                    self._json(
                        {
                            "hits": [
                                {
                                    "id": 21,
                                    "pageURL": "https://example.test/pixabay/21",
                                    "user": "Pixabay Author",
                                    "duration": 4,
                                    "videos": {
                                        "large": {
                                            "url": f"{base}/media/clip.mp4",
                                            "width": 1080,
                                            "height": 1920,
                                        }
                                    },
                                }
                            ]
                        }
                    )
                elif self.path.startswith("/api/"):
                    self._json(
                        {
                            "hits": [
                                {
                                    "id": 22,
                                    "pageURL": "https://example.test/pixabay/22",
                                    "user": "Pixabay Author",
                                    "largeImageURL": f"{base}/media/image.jpg",
                                    "imageWidth": 1080,
                                    "imageHeight": 1920,
                                }
                            ]
                        }
                    )
                elif self.path.startswith("/search/photos"):
                    self._json(
                        {
                            "results": [
                                {
                                    "id": "u1",
                                    "width": 1080,
                                    "height": 1920,
                                    "urls": {"regular": f"{base}/media/image.jpg"},
                                    "user": {"name": "Unsplash Author"},
                                    "links": {"html": "https://example.test/unsplash/u1"},
                                }
                            ]
                        }
                    )
                else:
                    self.send_response(404)
                    self.end_headers()

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None


@pytest.fixture()
def stock_server(sample_clip: Path, sample_image: Path) -> FakeStockServer:
    server = FakeStockServer(sample_clip, sample_image).start()
    yield server
    server.stop()


def _settings_with_keys(settings: Settings, server: FakeStockServer) -> Settings:
    return replace(
        settings,
        pexels_api_key="pexels-key",
        pixabay_api_key="pixabay-key",
        unsplash_api_key="unsplash-key",
        pexels_base_url=server.url,
        pixabay_base_url=server.url,
        unsplash_base_url=server.url,
    )


def test_keywords_remove_filler() -> None:
    assert keywords("Close-up of espresso pouring") == "espresso pouring"


def test_rank_prefers_matching_library(sample_image: Path) -> None:
    from app.assets.models import AssetCandidate

    library = AssetCandidate(
        "library", "espresso", "image", "", local_path=sample_image, width=1080, height=1920
    )
    remote = AssetCandidate(
        "pexels", "other", "video", "https://x", width=1920, height=1080, duration_s=30
    )
    ranked = rank([remote, library], "espresso pouring", target_duration_s=4)
    assert ranked[0] is library


def test_library_match_uses_filename(sample_image: Path, settings: Settings) -> None:
    target = settings.asset_library_dir / "espresso-pouring.jpg"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(sample_image.read_bytes())
    matches = match_library("espresso pouring", settings.asset_library_dir)
    assert [candidate.local_path for candidate in matches] == [target]


def test_no_keys_reports_disabled(settings: Settings) -> None:
    rows = provider_status(settings)
    assert rows and all(not row["enabled"] for row in rows)
    service = AssetService(settings, PathGuard(settings.allowed_roots))
    assert service.providers == []


def test_downloads_pexels_video(
    settings: Settings, stock_server: FakeStockServer
) -> None:
    configured = _settings_with_keys(settings, stock_server)
    service = AssetService(
        configured, PathGuard(configured.allowed_roots), min_interval_s=0
    )
    selection = service.choose(
        [{"index": 1, "duration_seconds": 3, "visual": "espresso pouring"}],
        {1: "espresso pouring"},
        configured.output_dir,
    )
    assert selection.downloads == 1
    asset = selection.assets[0]
    assert asset.provider == "pexels"
    assert asset.kind == "video"
    assert asset.path is not None and asset.path.is_file()
    assert asset.path.stat().st_size > 1024
    attribution = selection.attribution_path
    assert attribution is not None and "Pexels" in attribution.read_text(encoding="utf-8")


def test_downloads_unsplash_image(
    settings: Settings, stock_server: FakeStockServer
) -> None:
    configured = replace(
        _settings_with_keys(settings, stock_server),
        pexels_api_key="",
        pixabay_api_key="",
    )
    service = AssetService(
        configured, PathGuard(configured.allowed_roots), min_interval_s=0
    )
    selection = service.choose(
        [{"index": 1, "duration_seconds": 3, "visual": "espresso pouring"}],
        {1: "espresso pouring"},
        configured.output_dir,
    )
    asset = selection.assets[0]
    assert asset.provider == "unsplash"
    assert asset.kind == "image"
    assert asset.path is not None and asset.path.suffix in {".jpg", ".jpeg"}


def test_provider_failure_falls_back_to_card(
    settings: Settings, stock_server: FakeStockServer
) -> None:
    stock_server.fail = True
    configured = _settings_with_keys(settings, stock_server)
    service = AssetService(
        configured, PathGuard(configured.allowed_roots), min_interval_s=0
    )
    selection = service.choose(
        [{"index": 1, "duration_seconds": 3, "visual": "espresso pouring"}],
        {1: "espresso pouring"},
        configured.output_dir,
    )
    assert selection.cards == 1
    assert selection.assets[0].kind == "card"
    assert any("search failed" in item for item in selection.limitations)


def test_local_library_is_used_without_network(
    settings: Settings, sample_image: Path
) -> None:
    target = settings.asset_library_dir / "espresso-pouring.jpg"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(sample_image.read_bytes())
    service = AssetService(settings, PathGuard(settings.allowed_roots), providers=[])
    selection = service.choose(
        [{"index": 1, "duration_seconds": 3, "visual": "espresso pouring"}],
        {1: "espresso pouring"},
        settings.output_dir,
    )
    asset = selection.assets[0]
    assert asset.provider == "library"
    assert asset.path == target
    assert selection.downloads == 0
