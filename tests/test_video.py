"""FFmpeg video engine tests using real generated media."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from app.core.config import Settings
from app.core.errors import DependencyError, VideoError
from app.video.editor import VideoEditor
from app.video.ffmpeg import FFmpegEngine, discover_tools, format_duration, parse_time
from app.video.subtitles import build_cues, write_srt
from tests.conftest import FFMPEG

pytestmark = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg is not installed")


@pytest.fixture()
def engine(settings: Settings) -> FFmpegEngine:
    tools = discover_tools()
    return FFmpegEngine(tools, timeout_s=120, log_dir=settings.logs_dir)


@pytest.fixture()
def editor(engine: FFmpegEngine) -> VideoEditor:
    return VideoEditor(engine)


def make_clip(path: Path, size: str = "640x360", seconds: int = 4) -> Path:
    subprocess.run(
        [
            FFMPEG,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=size={size}:rate=30",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440",
            "-t",
            str(seconds),
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(path),
        ],
        check=True,
        capture_output=True,
    )
    return path


def test_discover_tools_missing_binary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("shutil.which", lambda _name: None)
    with pytest.raises(DependencyError) as excinfo:
        discover_tools()
    assert "ffmpeg" in excinfo.value.message.lower()


def test_parse_time_and_format() -> None:
    assert parse_time("00:00:05") == 5
    assert parse_time("01:02:03.5") == 3723.5
    assert parse_time("12") == 12
    assert parse_time(None) is None
    with pytest.raises(VideoError):
        parse_time("bad")
    assert format_duration(3723.5) == "01:02:03.500"


def test_probe_reports_streams(engine: FFmpegEngine, sample_clip: Path) -> None:
    info = engine.probe(sample_clip)
    assert info.has_video and info.has_audio
    assert (info.width, info.height) == (640, 360)
    assert 3.5 <= info.duration_s <= 4.5
    assert info.video_codec == "h264"


def test_probe_missing_file(engine: FFmpegEngine, tmp_path: Path) -> None:
    with pytest.raises(VideoError):
        engine.probe(tmp_path / "nope.mp4")


def test_trim_writes_new_file_and_keeps_source(
    editor: VideoEditor, settings: Settings, sample_clip: Path
) -> None:
    source = settings.input_dir / "clip.mp4"
    shutil.copy2(sample_clip, source)
    before = (source.stat().st_size, source.stat().st_mtime_ns)
    output = settings.output_dir / "trimmed.mp4"

    result = editor.trim(source, output, start="00:00:01", end="00:00:03")
    assert result.output_path.exists()
    assert 1.5 <= result.validation["duration_seconds"] <= 2.5
    assert result.validation["has_video"] is True
    assert result.source_unchanged is True
    assert (source.stat().st_size, source.stat().st_mtime_ns) == before


def test_trim_rejects_invalid_range(editor: VideoEditor, settings: Settings, sample_clip: Path) -> None:
    source = settings.input_dir / "clip.mp4"
    shutil.copy2(sample_clip, source)
    with pytest.raises(VideoError):
        editor.trim(source, settings.output_dir / "x.mp4", start="00:00:03", end="00:00:01")
    with pytest.raises(VideoError):
        editor.trim(source, settings.output_dir / "y.mp4", start="00:00:00", end="00:01:00")


def test_trim_refuses_to_overwrite(editor: VideoEditor, settings: Settings, sample_clip: Path) -> None:
    source = settings.input_dir / "clip.mp4"
    shutil.copy2(sample_clip, source)
    output = settings.output_dir / "exists.mp4"
    output.write_bytes(b"keep me")
    with pytest.raises(VideoError) as excinfo:
        editor.trim(source, output, start="0", end="1")
    assert "Refusing to overwrite" in excinfo.value.message
    assert output.read_bytes() == b"keep me"


def test_trim_refuses_to_write_over_source(editor: VideoEditor, settings: Settings, sample_clip: Path) -> None:
    source = settings.input_dir / "clip.mp4"
    shutil.copy2(sample_clip, source)
    with pytest.raises(VideoError):
        editor.trim(source, source, start="0", end="1")


def test_vertical_profile_dimensions(editor: VideoEditor, settings: Settings, sample_clip: Path) -> None:
    source = settings.input_dir / "clip.mp4"
    shutil.copy2(sample_clip, source)
    result = editor.to_profile(source, settings.output_dir / "vertical.mp4", "vertical_720")
    assert (result.validation["width"], result.validation["height"]) == (720, 1280)
    assert result.source_unchanged is True


def test_merge_two_clips(editor: VideoEditor, settings: Settings, sample_clip: Path) -> None:
    first = settings.input_dir / "one.mp4"
    second = settings.input_dir / "two.mp4"
    shutil.copy2(sample_clip, first)
    shutil.copy2(sample_clip, second)
    result = editor.merge([first, second], settings.output_dir / "merged.mp4")
    assert 7.0 <= result.validation["duration_seconds"] <= 9.0
    assert (result.validation["width"], result.validation["height"]) == (640, 360)


def test_merge_rejects_mismatched_dimensions(editor: VideoEditor, settings: Settings, sample_clip: Path) -> None:
    first = settings.input_dir / "one.mp4"
    second = settings.input_dir / "small.mp4"
    shutil.copy2(sample_clip, first)
    make_clip(second, size="320x240", seconds=2)
    with pytest.raises(VideoError) as excinfo:
        editor.merge([first, second], settings.output_dir / "merged.mp4")
    assert "different dimensions" in excinfo.value.message


def test_burn_subtitles(editor: VideoEditor, settings: Settings, sample_clip: Path) -> None:
    source = settings.input_dir / "clip.mp4"
    shutil.copy2(sample_clip, source)
    srt = write_srt(build_cues("Sour espresso usually means your grind is off.", 4), settings.output_dir / "c.srt")
    result = editor.burn_subtitles(source, srt, settings.output_dir / "burned.mp4")
    assert result.validation["has_video"] is True
    assert result.validation["duration_seconds"] > 0


def test_replace_audio(editor: VideoEditor, settings: Settings, sample_clip: Path) -> None:
    video = settings.input_dir / "clip.mp4"
    shutil.copy2(sample_clip, video)
    audio = settings.input_dir / "music.m4a"
    subprocess.run(
        [
            FFMPEG,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=880",
            "-t",
            "2",
            "-c:a",
            "aac",
            str(audio),
        ],
        check=True,
        capture_output=True,
    )
    result = editor.replace_audio(video, audio, settings.output_dir / "audio.mp4")
    assert result.validation["has_audio"] is True
    assert result.validation["duration_seconds"] <= 2.5
    assert result.source_unchanged is True


def test_validate_rejects_wrong_profile(engine: FFmpegEngine, settings: Settings, sample_clip: Path) -> None:
    source = settings.input_dir / "clip.mp4"
    shutil.copy2(sample_clip, source)
    from app.video.profiles import get_profile

    with pytest.raises(VideoError) as excinfo:
        engine.validate(source, profile=get_profile("vertical_720"))
    assert "expected 720x1280" in excinfo.value.message


def test_invalid_profile_name(editor: VideoEditor, settings: Settings, sample_clip: Path) -> None:
    source = settings.input_dir / "clip.mp4"
    shutil.copy2(sample_clip, source)
    with pytest.raises(Exception) as excinfo:
        editor.to_profile(source, settings.output_dir / "x.mp4", "nope")
    assert "Unknown video profile" in str(excinfo.value)
