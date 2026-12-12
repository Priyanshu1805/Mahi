"""Reference reel analyzer tests using real FFmpeg output."""

from __future__ import annotations

import functools
import subprocess
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.core.errors import VideoError
from app.reference import ReferenceAnalyzer
from app.reference.analyzer import _metadata_events
from app.security.paths import PathGuard
from app.video.ffmpeg import ToolPaths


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


def test_metadata_events_parse_stdout_text() -> None:
    events = _metadata_events(
        "frame:0    pts:30720   pts_time:2\nlavfi.scene_score=0.400000\n"
    )
    assert events == [{"pts_time": 2.0, "lavfi.scene_score": 0.4}]


def test_scene_events_use_stdout_not_windows_temp_path() -> None:
    analyzer = ReferenceAnalyzer(tools=ToolPaths(ffmpeg="ffmpeg", ffprobe="ffprobe"))
    captured: list[list[str]] = []

    def fake_run(argv: list[str], *, label: str) -> subprocess.CompletedProcess[str]:
        captured.append(argv)
        return subprocess.CompletedProcess(
            argv,
            0,
            "frame:0    pts:30720   pts_time:2\nlavfi.scene_score=0.400000\n",
            "",
        )

    analyzer._run = fake_run  # type: ignore[method-assign]
    events = analyzer._scene_events(Path("reference.mp4"), threshold=0.12)

    assert events[0]["pts_time"] == 2.0
    assert any("metadata=print:file=-" in arg for arg in captured[0])
    assert not any("metadata=print:file=/" in arg for arg in captured[0])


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
