"""Scene rendering tests: images, clips, cards, concat, voiceover, subtitles."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from app.assets.models import ChosenAsset
from app.video.editor import VideoEditor
from app.video.ffmpeg import FFmpegEngine, discover_tools
from app.video.profiles import get_profile
from app.video.scenes import SceneRenderer
from app.video.subtitles import build_cues, write_srt
from tests.conftest import FFMPEG


@pytest.fixture()
def engine() -> FFmpegEngine:
    if not FFMPEG:
        pytest.skip("ffmpeg is not installed")
    return FFmpegEngine(discover_tools())


def _audio(path: Path, seconds: float) -> Path:
    completed = subprocess.run(
        [
            str(FFMPEG),
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={seconds}",
            "-c:a",
            "pcm_s16le",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return path


def test_image_scene_has_profile_and_duration(
    engine: FFmpegEngine, sample_image: Path, tmp_path: Path
) -> None:
    renderer = SceneRenderer(engine)
    output = tmp_path / "scene-01.mp4"
    info = renderer.render(
        ChosenAsset(1, "image", sample_image, "library", "", "user", "user-provided", "", "AI"),
        {"index": 1, "duration_seconds": 2, "on_screen_text": "AI JOBS"},
        output,
        get_profile("vertical_720"),
    )
    assert info["kind"] == "image"
    assert output.is_file()
    assert info["validation"]["width"] == 720
    assert info["validation"]["height"] == 1280
    assert info["validation"]["duration_seconds"] >= 1.8


def test_video_scene_loops_and_mutes(
    engine: FFmpegEngine, sample_clip: Path, tmp_path: Path
) -> None:
    renderer = SceneRenderer(engine)
    output = tmp_path / "scene-01.mp4"
    info = renderer.render(
        ChosenAsset(1, "video", sample_clip, "library", "", "user", "user-provided", "", ""),
        {"index": 1, "duration_seconds": 1.5},
        output,
        get_profile("vertical_720"),
    )
    assert info["validation"]["width"] == 720
    assert info["validation"]["duration_seconds"] >= 1.3
    assert info["validation"]["has_audio"] is False


def test_card_scene_renders_without_asset(engine: FFmpegEngine, tmp_path: Path) -> None:
    renderer = SceneRenderer(engine)
    output = tmp_path / "scene-01.mp4"
    info = renderer.render(
        ChosenAsset(1, "card", None, "generated", "", "MAHI", "local text card", "", "Learn AI"),
        {"index": 1, "duration_seconds": 1.5, "on_screen_text": "Learn AI"},
        output,
        get_profile("vertical_720"),
    )
    assert info["kind"] == "card"
    assert output.is_file()
    assert info["validation"]["duration_seconds"] >= 1.3


def test_concat_voiceover_and_subtitles(
    engine: FFmpegEngine, sample_image: Path, tmp_path: Path
) -> None:
    renderer = SceneRenderer(engine)
    profile = get_profile("vertical_720")
    paths = []
    for index in (1, 2):
        output = tmp_path / f"scene-{index:02d}.mp4"
        renderer.render(
            ChosenAsset(index, "image", sample_image, "library", "", "user", "user-provided", "", ""),
            {"index": index, "duration_seconds": 1.5, "on_screen_text": ""},
            output,
            profile,
        )
        paths.append(output)
    silent = tmp_path / "silent.mp4"
    renderer.concat(paths, silent, profile)
    assert engine.probe(silent).duration_s >= 2.8

    voiced = tmp_path / "voiced.mp4"
    renderer.add_voiceover(silent, _audio(tmp_path / "voice.wav", 3), voiced)
    assert engine.probe(voiced).has_audio

    cues = build_cues("First line. Second line.", 3)
    srt = write_srt(cues, tmp_path / "captions.srt")
    draft = tmp_path / "draft.mp4"
    VideoEditor(engine).burn_subtitles(voiced, srt, draft)
    final = engine.probe(draft)
    assert final.width == 720
    assert final.height == 1280
    assert final.has_audio
