"""Configuration loading: TOML defaults, environment overrides, explicit paths.

Core stays dependency-free (tomllib is stdlib on Python 3.11+).
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from app.core.errors import UsageError

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = PROJECT_ROOT / "config" / "config.toml"

_TRUE = {"1", "true", "yes", "on"}


def _env_bool(name: str) -> bool | None:
    raw = os.environ.get(name)
    if raw is None:
        return None
    return raw.strip().lower() in _TRUE


@dataclass(frozen=True)
class Settings:
    root: Path
    input_dir: Path
    output_dir: Path
    data_dir: Path
    logs_dir: Path
    agent_dir: Path
    config_file: Path
    db_path: Path
    allowed_roots: tuple[Path, ...] = field(default_factory=tuple)

    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen2.5:3b"
    ollama_timeout_s: float = 120.0
    ollama_retries: int = 1
    context_length: int = 4096
    keep_alive: str = "5m"
    max_concurrent_llm: int = 1

    video_profile: str = "vertical_720"
    ffmpeg_path: str = ""
    ffprobe_path: str = ""
    render_timeout_s: int = 1800
    video_crf: int = 23
    video_preset: str = "veryfast"

    require_publish_approval: bool = True
    low_memory: bool = True

    assets_dir: Path | None = None
    asset_library_dir: Path | None = None
    asset_cache_dir: Path | None = None
    asset_providers: tuple[str, ...] = ("pexels", "pixabay", "unsplash")
    pexels_api_key: str = ""
    pixabay_api_key: str = ""
    unsplash_api_key: str = ""
    pexels_base_url: str = "https://api.pexels.com"
    pixabay_base_url: str = "https://pixabay.com"
    unsplash_base_url: str = "https://api.unsplash.com"
    asset_max_download_mb: int = 25
    asset_per_page: int = 5
    asset_downloads_per_task: int = 8

    piper_bin: str = ""
    piper_model: str = ""
    tts_enabled: bool = True

    factory_duration_s: float = 30.0
    factory_max_scenes: int = 8
    font_file: str = ""

    def ensure_dirs(self) -> None:
        for path in (self.input_dir, self.output_dir, self.data_dir, self.logs_dir):
            path.mkdir(parents=True, exist_ok=True)
        for path in (self.assets_dir, self.asset_library_dir, self.asset_cache_dir):
            if path is not None:
                path.mkdir(parents=True, exist_ok=True)

    def describe(self) -> dict[str, str]:
        return {
            "root": str(self.root),
            "input_dir": str(self.input_dir),
            "output_dir": str(self.output_dir),
            "data_dir": str(self.data_dir),
            "logs_dir": str(self.logs_dir),
            "db_path": str(self.db_path),
            "ollama_base_url": self.ollama_base_url,
            "ollama_model": self.ollama_model,
            "video_profile": self.video_profile,
            "low_memory": str(self.low_memory),
            "asset_library_dir": str(self.asset_library_dir or ""),
            "asset_cache_dir": str(self.asset_cache_dir or ""),
            "asset_providers": ",".join(self.asset_providers),
        }

    @classmethod
    def load(
        cls,
        root: str | Path | None = None,
        config_file: str | Path | None = None,
    ) -> Settings:
        project_root = Path(
            root or os.environ.get("MAHI_HOME") or PROJECT_ROOT
        ).expanduser().resolve()
        cfg_path = Path(
            config_file
            or os.environ.get("MAHI_CONFIG")
            or project_root / "config" / "config.toml"
        ).expanduser()

        raw: dict = {}
        if cfg_path.is_file():
            try:
                raw = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
            except tomllib.TOMLDecodeError as exc:
                raise UsageError(
                    f"Invalid TOML in {cfg_path}: {exc}",
                    hint="Fix the syntax or restore the shipped config/config.toml.",
                ) from exc

        paths = raw.get("paths", {})
        llm = raw.get("llm", {})
        video = raw.get("video", {})
        safety = raw.get("safety", {})
        app_cfg = raw.get("app", {})
        assets_cfg = raw.get("assets", {})
        voice_cfg = raw.get("voice", {})
        factory_cfg = raw.get("factory", {})

        def resolve_dir(value: str, fallback: str) -> Path:
            candidate = Path(value or fallback).expanduser()
            return (candidate if candidate.is_absolute() else project_root / candidate).resolve()

        input_dir = resolve_dir(paths.get("input", "input"), "input")
        output_dir = resolve_dir(paths.get("output", "output"), "output")
        data_dir = resolve_dir(paths.get("data", "data"), "data")
        logs_dir = resolve_dir(paths.get("logs", "logs"), "logs")
        assets_dir = resolve_dir(paths.get("assets", "assets"), "assets")
        asset_library_dir = resolve_dir(
            assets_cfg.get("library_dir", "assets/library"), "assets/library"
        )
        asset_cache_dir = resolve_dir(
            assets_cfg.get("cache_dir", "cache/assets"), "cache/assets"
        )

        extra_roots = tuple(
            Path(p).expanduser().resolve()
            for p in safety.get("extra_allowed_paths", [])
        )
        allowed = (
            project_root,
            input_dir,
            output_dir,
            data_dir,
            logs_dir,
            assets_dir,
            asset_library_dir,
            asset_cache_dir,
            *extra_roots,
        )

        model = os.environ.get("MAHI_OLLAMA_MODEL") or llm.get("model", "qwen2.5:3b")
        base_url = (
            os.environ.get("MAHI_OLLAMA_URL")
            or llm.get("base_url", "http://127.0.0.1:11434")
        ).rstrip("/")
        low_memory = _env_bool("MAHI_LOW_MEMORY")
        if low_memory is None:
            low_memory = bool(app_cfg.get("low_memory", True))
        settings = cls(
            root=project_root,
            input_dir=input_dir,
            output_dir=output_dir,
            data_dir=data_dir,
            logs_dir=logs_dir,
            agent_dir=(project_root / "config" / "agents").resolve(),
            config_file=cfg_path.resolve(),
            db_path=resolve_dir(paths.get("database", "data/mahi.db"), "data/mahi.db"),
            allowed_roots=allowed,
            ollama_base_url=base_url,
            ollama_model=str(model),
            ollama_timeout_s=float(llm.get("timeout_seconds", 120)),
            ollama_retries=max(0, int(llm.get("retries", 1))),
            context_length=int(llm.get("context_length", 4096)),
            keep_alive=str(llm.get("keep_alive", "5m")),
            max_concurrent_llm=max(1, int(llm.get("max_concurrent_requests", 1))),
            video_profile=os.environ.get("MAHI_VIDEO_PROFILE")
            or video.get("profile", "vertical_720"),
            ffmpeg_path=str(video.get("ffmpeg", "")),
            ffprobe_path=str(video.get("ffprobe", "")),
            render_timeout_s=int(video.get("render_timeout_seconds", 1800)),
            video_crf=int(video.get("crf", 23)),
            video_preset=str(video.get("preset", "veryfast")),
            require_publish_approval=bool(safety.get("require_publish_approval", True)),
            low_memory=low_memory,
            assets_dir=assets_dir,
            asset_library_dir=asset_library_dir,
            asset_cache_dir=asset_cache_dir,
            asset_providers=tuple(
                str(name).strip().lower()
                for name in assets_cfg.get("providers", ["pexels", "pixabay", "unsplash"])
                if str(name).strip()
            ),
            pexels_api_key=os.environ.get("PEXELS_API_KEY")
            or str(assets_cfg.get("pexels_api_key", "")),
            pixabay_api_key=os.environ.get("PIXABAY_API_KEY")
            or str(assets_cfg.get("pixabay_api_key", "")),
            unsplash_api_key=os.environ.get("UNSPLASH_API_KEY")
            or str(assets_cfg.get("unsplash_api_key", "")),
            pexels_base_url=os.environ.get("MAHI_PEXELS_BASE_URL")
            or str(assets_cfg.get("pexels_base_url", "https://api.pexels.com")),
            pixabay_base_url=os.environ.get("MAHI_PIXABAY_BASE_URL")
            or str(assets_cfg.get("pixabay_base_url", "https://pixabay.com")),
            unsplash_base_url=os.environ.get("MAHI_UNSPLASH_BASE_URL")
            or str(assets_cfg.get("unsplash_base_url", "https://api.unsplash.com")),
            asset_max_download_mb=int(assets_cfg.get("max_download_mb", 25)),
            asset_per_page=int(assets_cfg.get("per_page", 5)),
            asset_downloads_per_task=int(assets_cfg.get("downloads_per_task", 8)),
            piper_bin=os.environ.get("MAHI_PIPER_BIN") or str(voice_cfg.get("piper_bin", "")),
            piper_model=os.environ.get("MAHI_PIPER_MODEL")
            or str(voice_cfg.get("piper_model", "")),
            tts_enabled=bool(voice_cfg.get("tts_enabled", True)),
            factory_duration_s=float(factory_cfg.get("duration_seconds", 30)),
            factory_max_scenes=max(2, int(factory_cfg.get("max_scenes", 8))),
            font_file=os.environ.get("MAHI_FONT_FILE")
            or str(video.get("font_file", "")),
        )
        settings.ensure_dirs()
        return settings
