"""Reference reel analyzer tests using real FFmpeg output."""

from __future__ import annotations

import functools
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.core.errors import VideoError
from app.reference import ReferenceAnalyzer
from app.security.paths import PathGuard


def test_analyzer_writes_stable_profile(settings, sample_clip: Path) -> None:
    analyzer = ReferenceAnalyzer(
        guard=PathGuard([settings.root, sample_clip.parent]),
        download_dir=settings.data_dir / "reference",
        timeout_s=120,
    )
    output = settings.data_dir / "reference" / "profile.json"
    profile = analyzer.analyze(sample_clip, output)

    assert output.is_file()
    assert profile["schema_version"] == 1
    assert profile["source"]["duration_s"] == pytest.approx(4.0, abs=0.2)
    assert profile["source"]["has_audio"] is True
    assert profile["shots"]
    assert set(profile) >= {
        "source",
        "shots",
        "pacing",
        "caption_timing",
        "hook",
        "transitions",
        "visual_density",
        "camera_motion",
        "look",
        "style_profile",
        "recommendations",
    }
    assert profile["recommendations"]["target_shot_s"] > 0


def test_analyzer_rejects_malformed_media(settings, tmp_path: Path) -> None:
    bad = tmp_path / "broken.mp4"
    bad.write_bytes(b"not a real video")
    analyzer = ReferenceAnalyzer(
        guard=PathGuard([tmp_path]),
        download_dir=tmp_path / "ref",
        timeout_s=30,
    )
    with pytest.raises(VideoError):
        analyzer.analyze(bad)


def test_analyzer_downloads_url(settings, sample_clip: Path, tmp_path: Path) -> None:
    handler = functools.partial(SimpleHTTPRequestHandler, directory=str(sample_clip.parent))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        analyzer = ReferenceAnalyzer(
            guard=PathGuard([tmp_path]),
            download_dir=tmp_path / "downloads",
            timeout_s=120,
        )
        profile = analyzer.analyze(f"http://{host}:{port}/{sample_clip.name}", tmp_path / "url.json")
    finally:
        server.shutdown()
        server.server_close()
    assert profile["source"]["downloaded"] is True
    assert profile["source"]["duration_s"] > 0
