"""Configuration loading: TOML defaults, environment overrides, explicit paths.

Core stays dependency-free (tomllib is stdlib on Python 3.11+).
"""

from __future__ import annotations

import os
import shutil
import tomllib
from dataclasses import dataclass, field, replace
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
    piper_voices: tuple[tuple[str, str], ...] = ()
    tts_enabled: bool = True
    wake_words: tuple[str, ...] = ("hey mahi", "mahi", "friday")
    stt_backend: str = "auto"
    stt_language: str = "auto"
    vosk_model_en: str = ""
    vosk_model_hi: str = ""
    whisper_bin: str = ""
    whisper_model: str = ""
    listen_seconds: float = 6.0
    voice_keep_audio: bool = False
    voice_runtime_enabled: bool = True
    voice_runtime_startup: bool = False

    image_enabled: bool = False
    image_backend: str = "comfyui"
    image_model: str = "sd_xl_base_1.0.safetensors"
    comfyui_url: str = "http://127.0.0.1:8188"
    comfyui_workflow: str = ""
    image_width: int = 1080
    image_height: int = 1920
    image_steps: int = 24
    image_timeout_s: int = 600
    diffusers_model: str = ""
    image_device: str = "cuda"
    image_dtype: str = "float16"

    allowed_apps: tuple[str, ...] = (
        "notepad",
        "calc",
        "explorer",
        "cmd",
        "powershell",
        "code",
        "chrome",
        "msedge",
    )
    allowed_commands: tuple[str, ...] = (
        "python",
        "py",
        "ffmpeg",
        "ffprobe",
        "notepad",
        "calc",
        "explorer",
        "cmd",
        "powershell",
        "code",
    )
    automation_timeout_s: int = 120
    browser_headless: bool = True

    publish_enabled: bool = False
    publish_webhook_url: str = ""
    publish_token: str = ""
    publish_timeout_s: int = 300
    publish_public_base_url: str = ""
    oauth_token_dir: Path | None = None
    youtube_client_id: str = ""
    youtube_client_secret: str = ""
    youtube_redirect_uri: str = "http://127.0.0.1:8766/oauth2callback"
    youtube_privacy: str = "private"
    instagram_app_id: str = ""
    instagram_app_secret: str = ""
    instagram_redirect_uri: str = "http://127.0.0.1:8767/oauth2callback"

    reference_dir: Path | None = None
    reference_timeout_s: int = 600
    reference_scene_threshold: float = 0.22
    reference_caption_threshold: float = 0.08

    gpu_profile: str = "rtx3050"
    video_codec: str = "libx264"
    factory_duration_s: float = 30.0
    factory_max_scenes: int = 20
    font_file: str = ""

    update_enabled: bool = True
    update_remote: str = "origin"
    update_branch: str = "main"
    update_backup_dir: Path | None = None
    update_backup_keep: int = 5
    update_upgrade_dependencies: bool = True
    update_require_clean: bool = True

    def ensure_dirs(self) -> None:
        for path in (self.input_dir, self.output_dir, self.data_dir, self.logs_dir):
            path.mkdir(parents=True, exist_ok=True)
        for path in (
            self.assets_dir,
            self.asset_library_dir,
            self.asset_cache_dir,
            self.reference_dir,
            self.oauth_token_dir,
        ):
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
            "stt_backend": self.stt_backend,
            "image_backend": self.image_backend if self.image_enabled else "disabled",
            "gpu_profile": self.gpu_profile,
            "video_codec": self.video_codec,
            "update_remote": self.update_remote,
            "update_branch": self.update_branch,
            "update_backup_dir": str(self.update_backup_dir or ""),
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
        from app.setup.env_file import apply_env_file

        apply_env_file(project_root / ".env")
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
        images_cfg = raw.get("images", {})
        automation_cfg = raw.get("automation", {})
        publishing_cfg = raw.get("publishing", {})
        youtube_cfg = publishing_cfg.get("youtube", {})
        instagram_cfg = publishing_cfg.get("instagram", {})
        reference_cfg = raw.get("reference", {})
        system_cfg = raw.get("system", {})
        update_cfg = raw.get("update", {})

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
        keep_audio = _env_bool("MAHI_VOICE_KEEP_AUDIO")
        if keep_audio is None:
            keep_audio = bool(voice_cfg.get("keep_audio", False))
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
            piper_voices=tuple(
                (str(lang).strip().lower(), str(path).strip())
                for lang, path in (voice_cfg.get("models") or {}).items()
                if str(path).strip()
            ),
            tts_enabled=bool(voice_cfg.get("tts_enabled", True)),
            wake_words=tuple(
                str(word).strip().lower()
                for word in voice_cfg.get("wake_words", ["hey mahi", "mahi", "friday"])
                if str(word).strip()
            ),
            stt_backend=str(
                os.environ.get("MAHI_STT_BACKEND") or voice_cfg.get("stt_backend", "auto")
            ).lower(),
            stt_language=str(
                os.environ.get("MAHI_STT_LANGUAGE") or voice_cfg.get("language", "auto")
            ).lower(),
            vosk_model_en=str(
                os.environ.get("MAHI_VOSK_MODEL_EN") or voice_cfg.get("vosk_model_en", "")
            ),
            vosk_model_hi=str(
                os.environ.get("MAHI_VOSK_MODEL_HI") or voice_cfg.get("vosk_model_hi", "")
            ),
            whisper_bin=str(
                os.environ.get("MAHI_WHISPER_BIN") or voice_cfg.get("whisper_bin", "")
            ),
            whisper_model=str(
                os.environ.get("MAHI_WHISPER_MODEL") or voice_cfg.get("whisper_model", "")
            ),
            listen_seconds=float(voice_cfg.get("listen_seconds", 6)),
            voice_keep_audio=keep_audio,
            voice_runtime_enabled=bool(voice_cfg.get("runtime_enabled", True)),
            voice_runtime_startup=bool(voice_cfg.get("runtime_startup", False)),
            image_enabled=bool(images_cfg.get("enabled", False)),
            image_backend=str(
                os.environ.get("MAHI_IMAGE_BACKEND") or images_cfg.get("backend", "comfyui")
            ).lower(),
            image_model=str(images_cfg.get("model", "sd_xl_base_1.0.safetensors")),
            comfyui_url=str(
                os.environ.get("MAHI_COMFYUI_URL")
                or images_cfg.get("comfyui_url", "http://127.0.0.1:8188")
            ).rstrip("/"),
            comfyui_workflow=str(images_cfg.get("comfyui_workflow", "")),
            image_width=max(256, int(images_cfg.get("width", 1080))),
            image_height=max(256, int(images_cfg.get("height", 1920))),
            image_steps=max(1, int(images_cfg.get("steps", 24))),
            image_timeout_s=max(30, int(images_cfg.get("timeout_seconds", 600))),
            diffusers_model=str(images_cfg.get("diffusers_model", "")),
            image_device=str(images_cfg.get("device", "cuda")),
            image_dtype=str(images_cfg.get("dtype", "float16")),
            allowed_apps=tuple(
                str(item).strip().lower()
                for item in automation_cfg.get(
                    "allowed_apps",
                    ["notepad", "calc", "explorer", "cmd", "powershell", "code", "chrome", "msedge"],
                )
                if str(item).strip()
            ),
            allowed_commands=tuple(
                str(item).strip().lower()
                for item in automation_cfg.get(
                    "allowed_commands",
                    ["python", "py", "ffmpeg", "ffprobe", "notepad", "calc", "explorer", "cmd", "powershell", "code"],
                )
                if str(item).strip()
            ),
            automation_timeout_s=max(1, int(automation_cfg.get("timeout_seconds", 120))),
            browser_headless=bool(automation_cfg.get("browser_headless", True)),
            publish_enabled=bool(publishing_cfg.get("enabled", False)),
            publish_webhook_url=str(
                os.environ.get("MAHI_PUBLISH_WEBHOOK")
                or publishing_cfg.get("webhook_url", "")
            ),
            publish_token=str(
                os.environ.get("MAHI_PUBLISH_TOKEN") or publishing_cfg.get("token", "")
            ),
            publish_timeout_s=max(10, int(publishing_cfg.get("timeout_seconds", 300))),
            publish_public_base_url=str(
                os.environ.get("MAHI_PUBLISH_PUBLIC_BASE_URL")
                or publishing_cfg.get("public_base_url", "")
            ).rstrip("/"),
            oauth_token_dir=resolve_dir(
                os.environ.get("MAHI_OAUTH_TOKEN_DIR")
                or str(publishing_cfg.get("oauth_token_dir", "data/oauth")),
                "data/oauth",
            ),
            youtube_client_id=os.environ.get("YOUTUBE_CLIENT_ID")
            or str(youtube_cfg.get("client_id", "")),
            youtube_client_secret=os.environ.get("YOUTUBE_CLIENT_SECRET")
            or str(youtube_cfg.get("client_secret", "")),
            youtube_redirect_uri=os.environ.get("YOUTUBE_REDIRECT_URI")
            or str(youtube_cfg.get("redirect_uri", "http://127.0.0.1:8766/oauth2callback")),
            youtube_privacy=str(youtube_cfg.get("privacy", "private")),
            instagram_app_id=os.environ.get("INSTAGRAM_APP_ID")
            or str(instagram_cfg.get("app_id", "")),
            instagram_app_secret=os.environ.get("INSTAGRAM_APP_SECRET")
            or str(instagram_cfg.get("app_secret", "")),
            instagram_redirect_uri=os.environ.get("INSTAGRAM_REDIRECT_URI")
            or str(instagram_cfg.get("redirect_uri", "http://127.0.0.1:8767/oauth2callback")),
            reference_dir=resolve_dir(
                str(reference_cfg.get("dir", "data/reference")), "data/reference"
            ),
            reference_timeout_s=max(30, int(reference_cfg.get("timeout_seconds", 600))),
            reference_scene_threshold=float(reference_cfg.get("scene_threshold", 0.22)),
            reference_caption_threshold=float(reference_cfg.get("caption_threshold", 0.08)),
            gpu_profile=str(system_cfg.get("gpu_profile", "rtx3050")),
            video_codec=str(
                os.environ.get("MAHI_VIDEO_CODEC") or video.get("codec", "libx264")
            ),
            factory_duration_s=float(factory_cfg.get("duration_seconds", 30)),
            factory_max_scenes=max(2, int(factory_cfg.get("max_scenes", 20))),
            font_file=os.environ.get("MAHI_FONT_FILE")
            or str(video.get("font_file", "")),
            update_enabled=bool(update_cfg.get("enabled", True)),
            update_remote=str(
                os.environ.get("MAHI_UPDATE_REMOTE")
                or update_cfg.get("remote", "origin")
            ),
            update_branch=str(
                os.environ.get("MAHI_UPDATE_BRANCH")
                or update_cfg.get("branch", "main")
            ),
            update_backup_dir=resolve_dir(
                os.environ.get("MAHI_UPDATE_BACKUP_DIR")
                or str(update_cfg.get("backup_dir", "data/backups")),
                "data/backups",
            ),
            update_backup_keep=max(1, int(update_cfg.get("backup_keep", 5))),
            update_upgrade_dependencies=bool(update_cfg.get("upgrade_dependencies", True)),
            update_require_clean=bool(update_cfg.get("require_clean_tree", True)),
        )

        def rooted(value: str) -> str:
            if not value.strip():
                return value
            path = Path(value).expanduser()
            if path.is_absolute():
                return str(path)
            if shutil.which(value):
                return value
            return str(project_root / path)

        settings = replace(
            settings,
            piper_bin=rooted(settings.piper_bin),
            piper_model=rooted(settings.piper_model),
            piper_voices=tuple(
                (language, rooted(path)) for language, path in settings.piper_voices
            ),
            vosk_model_en=rooted(settings.vosk_model_en),
            vosk_model_hi=rooted(settings.vosk_model_hi),
            whisper_bin=rooted(settings.whisper_bin),
            whisper_model=rooted(settings.whisper_model),
            comfyui_workflow=rooted(settings.comfyui_workflow),
            font_file=rooted(settings.font_file),
        )
        settings.ensure_dirs()
        return settings
