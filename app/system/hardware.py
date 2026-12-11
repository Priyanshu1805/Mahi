"""NVIDIA / RTX 3050 detection and conservative performance settings."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class GpuInfo:
    name: str
    memory_mb: int
    driver: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "memory_mb": self.memory_mb,
            "memory_gb": round(self.memory_mb / 1024, 1),
            "driver": self.driver,
        }


def query_gpu(binary: str | None = None, *, timeout_s: int = 10) -> GpuInfo | None:
    executable = binary or shutil.which("nvidia-smi")
    if not executable:
        return None
    try:
        completed = subprocess.run(
            [
                str(executable),
                "--query-gpu=name,memory.total,driver_version",
                "--format=csv,noheader",
            ],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            shell=False,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    first = next((line.strip() for line in completed.stdout.splitlines() if line.strip()), "")
    if not first:
        return None
    parts = [part.strip() for part in first.split(",")]
    if len(parts) < 2:
        return None
    try:
        memory = int(float(parts[1].replace("MiB", "").strip()))
    except ValueError:
        memory = 0
    return GpuInfo(
        name=parts[0],
        memory_mb=memory,
        driver=parts[2] if len(parts) > 2 else "",
    )


def nvenc_available(ffmpeg: str | None = None, *, timeout_s: int = 20) -> bool:
    executable = ffmpeg or shutil.which("ffmpeg")
    if not executable:
        return False
    try:
        completed = subprocess.run(
            [str(executable), "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            shell=False,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return "h264_nvenc" in completed.stdout


def rtx3050_profile(gpu: GpuInfo | None = None) -> dict[str, Any]:
    """Conservative 6-8 GB VRAM profile: 720p, sequential jobs, fp16."""
    name = gpu.name.lower() if gpu else ""
    is_rtx = "rtx" in name or "nvidia" in name
    return {
        "profile": "rtx3050" if is_rtx else "cpu-fallback",
        "gpu": gpu.as_dict() if gpu else None,
        "video_profile": "vertical_720",
        "video_codec": "h264_nvenc" if is_rtx else "libx264",
        "ollama": {
            "num_gpu": 99 if is_rtx else 0,
            "num_ctx": 4096,
            "num_batch": 64,
            "keep_alive": "5m",
        },
        "image": {"device": "cuda" if is_rtx else "cpu", "dtype": "float16", "steps": 24},
        "notes": [
            "One LLM request and one render at a time.",
            "Keep 720p for 6 GB cards; use 1080p only when nothing else uses VRAM.",
            "AI image generation is optional and may not fit beside Ollama on 6 GB.",
        ],
    }


def hardware_status(ffmpeg: str | None = None) -> dict[str, Any]:
    gpu = query_gpu()
    encoder = nvenc_available(ffmpeg)
    profile = rtx3050_profile(gpu)
    if profile["video_codec"] == "h264_nvenc" and not encoder:
        profile["video_codec"] = "libx264"
    return {
        "gpu": gpu.as_dict() if gpu else None,
        "nvenc": bool(gpu and encoder),
        "nvenc_encoder": encoder,
        "profile": profile,
    }
