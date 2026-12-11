"""Pinned, free local dependency and model catalog.

Every URL is a direct HTTPS download from the official project or the official
Hugging Face mirror. Sizes are sanity checks, not exact byte assertions.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DownloadItem:
    id: str
    label: str
    url: str
    destination: str
    group: str = "voice"
    language: str = "all"
    sha256: str = ""
    min_bytes: int = 0
    archive: str = ""
    archive_find: str = ""
    approx_mb: int = 0

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "label": self.label,
            "url": self.url,
            "destination": self.destination,
            "group": self.group,
            "language": self.language,
            "approx_mb": self.approx_mb,
            "archive": self.archive,
        }


VOSK_EN = DownloadItem(
    "vosk-en",
    "Vosk English small model",
    "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip",
    "models/vosk-en",
    group="vosk",
    language="en",
    min_bytes=35_000_000,
    archive="zip-model",
    archive_find="conf",
    approx_mb=40,
)
VOSK_HI = DownloadItem(
    "vosk-hi",
    "Vosk Hindi small model",
    "https://alphacephei.com/vosk/models/vosk-model-small-hi-0.22.zip",
    "models/vosk-hi",
    group="vosk",
    language="hi",
    min_bytes=38_000_000,
    archive="zip-model",
    archive_find="conf",
    approx_mb=43,
)
WHISPER_BIN = DownloadItem(
    "whisper-bin",
    "whisper.cpp Windows x64 binary (v1.8.4)",
    "https://github.com/ggml-org/whisper.cpp/releases/download/v1.8.4/whisper-bin-x64.zip",
    "tools/whisper.cpp",
    group="whisper",
    min_bytes=3_000_000,
    sha256="74f973345cb52ef5ba3ec9e7e7af8e48cc8c71722d1528603b80588a11f82e3e",
    archive="zip-tool",
    archive_find="whisper-cli.exe",
    approx_mb=4,
)
WHISPER_MODEL = DownloadItem(
    "whisper-model",
    "Whisper multilingual base model (ggml)",
    "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.bin",
    "models/ggml-base.bin",
    group="whisper",
    min_bytes=140_000_000,
    approx_mb=141,
)
PIPER_EN_MODEL = DownloadItem(
    "piper-en-model",
    "Piper English voice (lessac medium)",
    "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx",
    "models/piper/en_US-lessac-medium.onnx",
    group="piper",
    language="en",
    min_bytes=60_000_000,
    approx_mb=61,
)
PIPER_EN_CONFIG = DownloadItem(
    "piper-en-config",
    "Piper English voice config",
    "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx.json",
    "models/piper/en_US-lessac-medium.onnx.json",
    group="piper",
    language="en",
    min_bytes=1_000,
)
PIPER_HI_MODEL = DownloadItem(
    "piper-hi-model",
    "Piper Hindi voice (pratham medium)",
    "https://huggingface.co/rhasspy/piper-voices/resolve/main/hi/hi_IN/pratham/medium/hi_IN-pratham-medium.onnx",
    "models/piper/hi_IN-pratham-medium.onnx",
    group="piper",
    language="hi",
    min_bytes=60_000_000,
    approx_mb=61,
)
PIPER_HI_CONFIG = DownloadItem(
    "piper-hi-config",
    "Piper Hindi voice config",
    "https://huggingface.co/rhasspy/piper-voices/resolve/main/hi/hi_IN/pratham/medium/hi_IN-pratham-medium.onnx.json",
    "models/piper/hi_IN-pratham-medium.onnx.json",
    group="piper",
    language="hi",
    min_bytes=1_000,
)

VOICE_ITEMS = (
    VOSK_EN,
    VOSK_HI,
    WHISPER_BIN,
    WHISPER_MODEL,
    PIPER_EN_MODEL,
    PIPER_EN_CONFIG,
    PIPER_HI_MODEL,
    PIPER_HI_CONFIG,
)

PIP_PACKAGES: dict[str, tuple[str, ...]] = {
    "voice": ("vosk>=0.3.45", "sounddevice>=0.4", "piper-tts>=1.2"),
    "browser": ("playwright>=1.40",),
    "images": ("torch", "diffusers", "transformers", "accelerate"),
    "faster-whisper": ("faster-whisper>=1.0",),
}

SYSTEM_PACKAGES: dict[str, dict[str, str]] = {
    "ffmpeg": {
        "winget_id": "Gyan.FFmpeg",
        "label": "FFmpeg",
        "url": "https://www.gyan.dev/ffmpeg/builds/",
    },
    "ollama": {
        "winget_id": "Ollama.Ollama",
        "label": "Ollama",
        "url": "https://ollama.com/download/windows",
    },
    "git": {
        "winget_id": "Git.Git",
        "label": "Git",
        "url": "https://git-scm.com/download/win",
    },
}

# Optional local image models are deliberately not auto-downloaded: SDXL and
# FLUX repositories are multi-gigabyte and some are licence-gated. Setup checks
# them, prints the exact local path, and lets the user opt in from ComfyUI or
# diffusers instead of silently pulling a huge model.
IMAGE_MODEL_HINTS = {
    "sdxl": {
        "label": "SDXL base",
        "repo": "stabilityai/stable-diffusion-xl-base-1.0",
        "note": "Licence-gated on Hugging Face; download through your account or ComfyUI.",
    },
    "flux": {
        "label": "FLUX.1-schnell",
        "repo": "black-forest-labs/FLUX.1-schnell",
        "note": "Large model and licence-gated; configure ComfyUI or diffusers manually.",
    },
}


def items_for(
    *,
    languages: tuple[str, ...] = ("en", "hi"),
    groups: tuple[str, ...] = ("vosk", "whisper", "piper"),
) -> tuple[DownloadItem, ...]:
    wanted_languages = {"all", *[language.lower() for language in languages]}
    wanted_groups = {group.lower() for group in groups}
    selected = []
    for item in VOICE_ITEMS:
        if item.group not in wanted_groups:
            continue
        if item.language != "all" and item.language not in wanted_languages:
            continue
        selected.append(item)
    return tuple(selected)


def download_plan(items: tuple[DownloadItem, ...]) -> dict[str, object]:
    return {
        "items": [item.as_dict() for item in items],
        "approx_mb": sum(item.approx_mb for item in items),
        "count": len(items),
    }
