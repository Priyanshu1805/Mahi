"""GPU/NVENC detection and RTX 3050 profile tests."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from app.system.hardware import GpuInfo, nvenc_available, query_gpu, rtx3050_profile
from app.video.ffmpeg import FFmpegEngine, ToolPaths


def _script(path: Path, body: str) -> Path:
    if os.name != "posix":
        pytest.skip("executable-script fixture is POSIX-only")
    path.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def test_parses_nvidia_smi_output(tmp_path: Path) -> None:
    binary = _script(
        tmp_path / "nvidia-smi",
        'print("NVIDIA GeForce RTX 3050, 6144 MiB, 555.99")',
    )
    gpu = query_gpu(str(binary))
    assert gpu is not None
    assert gpu.name == "NVIDIA GeForce RTX 3050"
    assert gpu.memory_mb == 6144
    assert gpu.driver == "555.99"


def test_missing_gpu_returns_none(tmp_path: Path) -> None:
    assert query_gpu(str(tmp_path / "missing")) is None


def test_nvenc_detection(tmp_path: Path) -> None:
    ffmpeg = _script(tmp_path / "ffmpeg", 'print(" V....D h264_nvenc NVIDIA NVENC")')
    assert nvenc_available(str(ffmpeg)) is True
    plain = _script(tmp_path / "ffmpeg-plain", 'print(" V....D libx264")')
    assert nvenc_available(str(plain)) is False


def test_rtx_profile_is_conservative() -> None:
    gpu = GpuInfo("NVIDIA GeForce RTX 3050", 6144, "555.99")
    profile = rtx3050_profile(gpu)
    assert profile["profile"] == "rtx3050"
    assert profile["video_profile"] == "vertical_720"
    assert profile["video_codec"] == "h264_nvenc"
    assert profile["ollama"]["num_ctx"] == 4096
    assert profile["image"]["dtype"] == "float16"


def test_cpu_fallback_profile() -> None:
    profile = rtx3050_profile(None)
    assert profile["profile"] == "cpu-fallback"
    assert profile["video_codec"] == "libx264"


def test_ffmpeg_nvenc_arguments() -> None:
    engine = FFmpegEngine(ToolPaths("/bin/true", "/bin/true"), codec="h264_nvenc")
    args = engine._encode_args()
    assert args[:2] == ["-c:v", "h264_nvenc"]
    assert "-cq" in args
    assert "libx264" not in args
