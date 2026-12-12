"""MAHI orchestrator: wires config, storage, agents, LLM, video, and workflow."""

from __future__ import annotations

import json
import shutil
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.agents.registry import AgentRegistry
from app.agents.runner import AgentRunner
from app.assets.library import MEDIA_EXTENSIONS
from app.assets.providers import provider_status
from app.automation.browser import BrowserSession
from app.automation.windows import WindowsAutomation
from app.core.config import Settings
from app.core.errors import (
    ApprovalRequired,
    DependencyError,
    LlmBadResponse,
    LlmUnavailable,
    TaskStateError,
    UsageError,
)
from app.core.logging_setup import get_logger
from app.images.service import build_image_generator
from app.integrations.export import ExportPackager
from app.llm.ollama import ChatMessage, OllamaClient
from app.memory.db import Database
from app.memory.long_term import MemoryStore
from app.memory.tasks import Task, TaskStatus, TaskStore, utc_now
from app.publishing.service import PublishingService
from app.publishing.webhook import WebhookPublisher
from app.security.paths import PathGuard
from app.system.hardware import hardware_status, nvenc_available, query_gpu
from app.video.ffmpeg import FFmpegEngine, discover_tools
from app.voice.listener import ContinuousListener, SoundDeviceSource
from app.voice.stt import (
    FasterWhisperSTT,
    VoskSTT,
    WhisperCppSTT,
    build_stt,
    detect_language,
)
from app.voice.tts import MultiVoiceTTS
from app.workflows.content_pipeline import (
    ContentPipeline,
    PipelineOptions,
    PipelineOutcome,
)
from app.workflows.factory_pipeline import FactoryOptions, FactoryPipeline

ASK_SYSTEM_PROMPT = (
    "You are MAHI, a local-first personal AI assistant for video production. "
    "You run on the user's own computer with a small local model. "
    "Be concise and honest. You cannot generate video footage. Local speech-to-text, "
    "text-to-speech, browser automation, image generation, and webhook publishing are optional "
    "and only work when the user configured them. Never claim a tool ran unless its output "
    "says so. If you do not know something, say so. Never invent sources, statistics, or results."
)

VOICE_SYSTEM_PROMPT = (
    "You are MAHI, a local voice assistant. Reply in one or two short spoken sentences. "
    "If the user spoke Hindi, reply in Hindi Devanagari; otherwise reply in English. "
    "You may explain what you can do, but never claim you created, rendered, published, "
    "downloaded, or verified anything unless the tool output says so. If a reel request "
    "needs confirmation, say that it can be started from the New Reel form."
)


@dataclass(frozen=True)
class Check:
    name: str
    status: str  # ok | warn | fail
    detail: str
    hint: str = ""

    def as_dict(self) -> dict[str, str]:
        return {
            "name": self.name,
            "status": self.status,
            "detail": self.detail,
            "hint": self.hint,
        }


class Orchestrator:
    def __init__(
        self,
        settings: Settings,
        *,
        llm: OllamaClient | None = None,
        engine: FFmpegEngine | None = None,
        progress: Callable[[str], None] | None = None,
    ) -> None:
        self.settings = settings
        self.guard = PathGuard(settings.allowed_roots)
        self.db = Database(settings.db_path)
        self.store = TaskStore(self.db)
        self.memory = MemoryStore(self.db)
        self.registry = AgentRegistry.load(settings.agent_dir)
        self.llm = llm or OllamaClient(
            base_url=settings.ollama_base_url,
            model=settings.ollama_model,
            timeout_s=settings.ollama_timeout_s,
            retries=settings.ollama_retries,
            context_length=settings.context_length,
            keep_alive=settings.keep_alive,
        )
        if settings.low_memory:
            self.llm.num_predict = min(getattr(self.llm, "num_predict", 512), 384)
            self.llm.context_length = min(self.llm.context_length, 4096)
        self.runner = AgentRunner(self.registry, self.llm, self.store)
        self.publishing = PublishingService(
            settings, self.store, self.guard, runner=self.runner
        )
        self.stt = build_stt(settings)
        self.listener = ContinuousListener(
            SoundDeviceSource(),
            self.stt,
            wake_words=settings.wake_words,
            seconds=settings.listen_seconds,
            language=settings.stt_language,
            keep_audio=settings.voice_keep_audio,
        )
        self.image_generator = build_image_generator(settings)
        self.automation = WindowsAutomation(
            self.guard,
            allowed_apps=settings.allowed_apps,
            allowed_commands=settings.allowed_commands,
            timeout_s=settings.automation_timeout_s,
        )
        self.browser = BrowserSession(self.guard, headless=settings.browser_headless)
        self._engine = engine
        self._progress = progress or (lambda message: None)
        self.pipeline = ContentPipeline(
            settings,
            self.store,
            self.runner,
            self.guard,
            engine=engine,
            engine_factory=self.build_engine,
            packager_factory=self.build_packager,
            progress=self._progress,
        )
        self.factory = FactoryPipeline(
            settings,
            self.store,
            self.runner,
            self.guard,
            engine=engine,
            engine_factory=self.build_engine,
            packager_factory=self.build_packager,
            image_generator=self.image_generator,
            progress=self._progress,
        )

    # ------------------------------------------------------------- factories
    def build_engine(self) -> FFmpegEngine:
        if self._engine is None:
            tools = discover_tools(self.settings.ffmpeg_path, self.settings.ffprobe_path)
            codec = self.settings.video_codec
            if codec == "auto":
                codec = (
                    "h264_nvenc"
                    if query_gpu() is not None and nvenc_available(tools.ffmpeg)
                    else "libx264"
                )
            self._engine = FFmpegEngine(
                tools,
                timeout_s=self.settings.render_timeout_s,
                crf=self.settings.video_crf,
                preset=self.settings.video_preset,
                codec=codec,
                log_dir=self.settings.logs_dir,
                on_progress=self._progress,
            )
        return self._engine

    def build_packager(self) -> ExportPackager:
        try:
            engine = self.build_engine()
        except DependencyError:
            engine = None
        return ExportPackager(self.settings, self.store, self.guard, engine=engine)

    # ---------------------------------------------------------------- health
    def doctor(self) -> dict[str, Any]:
        checks: list[Check] = []

        checks.append(
            Check(
                "environment",
                "ok",
                f"python={sys.executable}; root={self.settings.root}; config={self.settings.config_file}",
            )
        )
        checks.append(
            Check(
                "platform",
                "ok" if sys.platform.startswith("win") else "warn",
                "Windows" if sys.platform.startswith("win") else sys.platform,
                ""
                if sys.platform.startswith("win")
                else "Real microphone and Windows automation verification must run on Windows 10/11.",
            )
        )

        py_ok = sys.version_info >= (3, 12)
        checks.append(
            Check(
                "python",
                "ok" if py_ok else "fail",
                f"Python {sys.version.split()[0]}",
                "" if py_ok else "Install Python 3.12 from https://www.python.org/downloads/.",
            )
        )

        try:
            probe_file = self.settings.data_dir / ".write-test"
            probe_file.write_text("ok", encoding="utf-8")
            probe_file.unlink()
            checks.append(Check("folders", "ok", "Input, output, data, and logs folders are writable."))
        except OSError as exc:
            checks.append(
                Check("folders", "fail", f"Cannot write to data folder: {exc}", "Check folder permissions.")
            )

        try:
            version = self.db.schema_version()
            checks.append(Check("database", "ok", f"SQLite schema version {version} at {self.settings.db_path}"))
        except Exception as exc:  # noqa: BLE001 - report any DB problem
            checks.append(Check("database", "fail", f"SQLite error: {exc}", "Delete data/mahi.db only if you accept losing task history."))

        problems = self.registry.validate_all()
        if problems:
            checks.append(Check("agents", "fail", f"{len(problems)} agent problem(s)", "; ".join(problems[:3])))
        else:
            checks.append(Check("agents", "ok", f"{len(self.registry)} role definitions valid"))

        try:
            tools = discover_tools(self.settings.ffmpeg_path, self.settings.ffprobe_path)
            checks.append(Check("ffmpeg", "ok", f"ffmpeg={tools.ffmpeg}, ffprobe={tools.ffprobe}"))
        except DependencyError as exc:
            checks.append(Check("ffmpeg", "fail", exc.message, exc.hint or ""))

        try:
            models = self.llm.list_models()
            if self.llm.model_present(models):
                checks.append(
                    Check("ollama", "ok", f"Model '{self.settings.ollama_model}' is installed at {self.settings.ollama_base_url}")
                )
            else:
                checks.append(
                    Check(
                        "ollama",
                        "fail",
                        f"Ollama reachable but model '{self.settings.ollama_model}' is missing.",
                        f"Run: ollama pull {self.settings.ollama_model}",
                    )
                )
        except LlmUnavailable as exc:
            checks.append(Check("ollama", "fail", exc.message, exc.hint or ""))

        try:
            free_gb = shutil.disk_usage(self.settings.root).free / (1024**3)
            status = "ok" if free_gb >= 2 else "warn"
            checks.append(
                Check(
                    "disk",
                    status,
                    f"{free_gb:.1f} GB free",
                    "" if status == "ok" else "Free disk space before rendering or downloading models.",
                )
            )
        except OSError as exc:
            checks.append(Check("disk", "warn", f"Could not read disk usage: {exc}"))

        providers = provider_status(self.settings)
        enabled = [row["name"] for row in providers if row["enabled"]]
        library = self.settings.asset_library_dir
        library_count = (
            len(
                [
                    path
                    for path in library.rglob("*")
                    if path.is_file() and path.suffix.lower() in MEDIA_EXTENSIONS
                ]
            )
            if library and library.is_dir()
            else 0
        )
        checks.append(
            Check(
                "assets",
                "ok" if library is not None else "warn",
                f"{len(enabled)} provider(s) enabled"
                + (f" ({', '.join(enabled)})" if enabled else "")
                + f", {library_count} local library file(s)",
                ""
                if enabled
                else "Optional: set PEXELS_API_KEY, PIXABAY_API_KEY, or UNSPLASH_API_KEY; "
                "MAHI also works with local files and text cards.",
            )
        )
        tts = MultiVoiceTTS.from_settings(self.settings)
        checks.append(
            Check(
                "tts",
                "ok" if tts.available else "warn",
                f"Piper ready via {tts.backend} ({', '.join(tts.languages())})"
                if tts.available
                else "Piper not configured; reels are silent",
                ""
                if tts.available
                else "Run 'mahi voice setup --yes' or set MAHI_PIPER_BIN and [voice.models] en/hi.",
            )
        )
        checks.append(
            Check(
                "stt",
                "ok" if self.stt.available else "warn",
                f"{self.stt.name} ready" if self.stt.available else "No local speech-to-text backend",
                "" if self.stt.available else "Run 'mahi voice setup --yes' for Vosk/Whisper.",
            )
        )
        vosk = VoskSTT(
            {"en": self.settings.vosk_model_en, "hi": self.settings.vosk_model_hi},
            root=self.settings.root,
        )
        checks.append(
            Check(
                "vosk",
                "ok" if vosk.available else "warn",
                "models ready" if vosk.available else "Vosk module or model folder is missing",
                "" if vosk.available else "Run 'mahi voice setup --yes'.",
            )
        )
        whisper = WhisperCppSTT(
            self.settings.whisper_bin, self.settings.whisper_model, root=self.settings.root
        )
        checks.append(
            Check(
                "whisper",
                "ok" if whisper.available else "warn",
                "binary and model ready" if whisper.available else "whisper.cpp fallback is not configured",
                "" if whisper.available else "Run 'mahi voice setup --yes'.",
            )
        )
        faster = FasterWhisperSTT()
        checks.append(
            Check(
                "faster-whisper",
                "ok" if faster.available else "warn",
                "installed" if faster.available else "optional fallback not installed",
                "" if faster.available else "Optional: pip install faster-whisper.",
            )
        )
        audio = self.listener.status().get("audio", {})
        mic_ok = bool(audio.get("available"))
        checks.append(
            Check(
                "microphone",
                "ok" if mic_ok else "warn",
                str(audio.get("detail") or audio.get("backend") or "not available"),
                ""
                if mic_ok
                else (
                    f"Install sounddevice into {sys.executable}: "
                    f"{sys.executable} -m pip install sounddevice; then run 'mahi voice test'."
                ),
            )
        )
        if self.image_generator is not None:
            checks.append(
                Check(
                    "images",
                    "ok" if self.image_generator.available else "warn",
                    self.image_generator.name + (" ready" if self.image_generator.available else " not ready"),
                    "" if self.image_generator.available else "Configure ComfyUI or diffusers.",
                )
            )
        else:
            checks.append(
                Check(
                    "images",
                    "warn",
                    "disabled",
                    "Optional: enable images.enabled and configure FLUX/SDXL.",
                )
            )
        browser = self.browser.status()
        checks.append(
            Check(
                "browser",
                "ok" if browser.get("available") else "warn",
                "Playwright ready" if browser.get("available") else "Playwright not installed",
                "" if browser.get("available") else "Run 'mahi setup --browser --yes'.",
            )
        )
        automation = self.automation.status()
        checks.append(
            Check(
                "automation",
                "ok" if automation["platform"] == "windows" else "warn",
                f"platform={automation['platform']}, {len(automation['allowed_apps'])} apps, "
                f"{len(automation['allowed_commands'])} commands",
                "" if automation["platform"] == "windows" else "Windows app/command automation needs Windows.",
            )
        )
        try:
            memory_count = len(self.memory.list(limit=500))
            checks.append(Check("memory", "ok", f"{memory_count} long-term memory item(s)"))
        except Exception as exc:  # noqa: BLE001 - report database problems as a check
            checks.append(Check("memory", "fail", f"Memory store error: {exc}", "Check data/mahi.db."))

        checks.append(
            Check(
                "resources",
                "ok",
                f"low_memory={self.settings.low_memory}, one heavy model/render job at a time",
            )
        )

        hardware = hardware_status()
        gpu = hardware["gpu"]
        checks.append(
            Check(
                "gpu",
                "ok" if gpu else "warn",
                f"{gpu['name']} ({gpu['memory_gb']} GB), NVENC={hardware['nvenc']}"
                if gpu
                else "No NVIDIA GPU detected; Ollama and FFmpeg will use the CPU.",
            )
        )

        voice = {
            "environment": {
                "python": sys.executable,
                "root": str(self.settings.root),
                "config": str(self.settings.config_file),
            },
            "stt": self.stt.status(),
            "tts": MultiVoiceTTS.from_settings(self.settings).status(),
            "listener": self.listener.status(),
            "wake_words": list(self.settings.wake_words),
        }
        voice_ready = self.listener.available and tts.available
        checks.append(
            Check(
                "voice",
                "ok" if voice_ready else "warn",
                "Microphone + STT + Piper ready"
                if voice_ready
                else "Voice loop is not fully configured",
                "" if voice_ready else "Run 'mahi voice setup --yes', then 'mahi voice test --seconds 5'.",
            )
        )
        ok = all(check.status != "fail" for check in checks)
        return {
            "ok": ok,
            "checks": [check.as_dict() for check in checks],
            "settings": self.settings.describe(),
            "voice": voice,
        }

    def status(self) -> dict[str, Any]:
        tasks = self.store.list_tasks(limit=200)
        counts: dict[str, int] = {status.value: 0 for status in TaskStatus}
        for task in tasks:
            counts[task.status.value] = counts.get(task.status.value, 0) + 1
        try:
            ffmpeg = discover_tools(self.settings.ffmpeg_path, self.settings.ffprobe_path)
            ffmpeg_detail = ffmpeg.ffmpeg
        except DependencyError:
            ffmpeg_detail = "not installed"
        hardware = hardware_status()
        return {
            "root": str(self.settings.root),
            "database": str(self.settings.db_path),
            "schema_version": self.db.schema_version(),
            "model": self.settings.ollama_model,
            "ollama": self.settings.ollama_base_url,
            "video_profile": self.settings.video_profile,
            "video_codec": self.settings.video_codec,
            "gpu_profile": self.settings.gpu_profile,
            "gpu": hardware["gpu"],
            "nvenc": hardware["nvenc"],
            "ffmpeg": ffmpeg_detail,
            "low_memory": self.settings.low_memory,
            "agents": len(self.registry),
            "asset_providers": [
                row["name"] for row in provider_status(self.settings) if row["enabled"]
            ],
            "task_counts": counts,
            "memory_count": len(self.memory.list(limit=500)),
            "voice": {"stt": self.stt.name, "available": self.listener.available},
            "image_backend": self.image_generator.status() if self.image_generator else None,
            "recent_tasks": [
                {
                    "id": task.id,
                    "status": task.status.value,
                    "command": task.command,
                    "created_at": task.created_at,
                }
                for task in tasks[:5]
            ],
        }

    # ------------------------------------------------------------------- LLM
    def ask(self, prompt: str) -> str:
        if not prompt.strip():
            raise UsageError("Ask needs a question, e.g. mahi ask \"What can you do?\"")
        reply = self.llm.chat(
            [ChatMessage("system", ASK_SYSTEM_PROMPT), ChatMessage("user", prompt)],
            json_mode=False,
            temperature=0.4,
        )
        self.store.record_agent_run(
            task_id=None,
            role_id="ask",
            model=reply.model,
            status="success",
            prompt=prompt,
            raw_output=reply.content,
        )
        return reply.content

    def voice_answer(self, command: str) -> str:
        """Turn a wake-word command into a short answer suitable for Piper."""
        text = str(command or "").strip()
        if not text:
            return "Yes, I'm listening."
        language = detect_language(text)
        instruction = (
            "The user spoke Hindi. Reply in Hindi Devanagari. "
            if language == "hi"
            else "The user spoke English. Reply in English. "
        )
        reply = self.llm.chat(
            [
                ChatMessage("system", VOICE_SYSTEM_PROMPT),
                ChatMessage("user", instruction + "User said: " + text),
            ],
            json_mode=False,
            temperature=0.3,
            num_predict=160,
        )
        answer = reply.content.strip()
        if not answer:
            raise LlmBadResponse("The local model returned an empty voice response.")
        return answer

    def reload_settings(self) -> None:
        """Reload config and voice components after setup writes new paths."""
        settings = Settings.load(self.settings.root, self.settings.config_file)
        self.settings = settings
        self.stt = build_stt(settings)
        self.listener = ContinuousListener(
            SoundDeviceSource(),
            self.stt,
            wake_words=settings.wake_words,
            seconds=settings.listen_seconds,
            language=settings.stt_language,
            keep_audio=settings.voice_keep_audio,
        )
        self.image_generator = build_image_generator(settings)
        self.automation = WindowsAutomation(
            self.guard,
            allowed_apps=settings.allowed_apps,
            allowed_commands=settings.allowed_commands,
            timeout_s=settings.automation_timeout_s,
        )
        self.browser = BrowserSession(self.guard, headless=settings.browser_headless)
        self.pipeline = ContentPipeline(
            settings,
            self.store,
            self.runner,
            self.guard,
            engine=self._engine,
            engine_factory=self.build_engine,
            packager_factory=self.build_packager,
            progress=self._progress,
        )
        self.factory = FactoryPipeline(
            settings,
            self.store,
            self.runner,
            self.guard,
            engine=self._engine,
            engine_factory=self.build_engine,
            packager_factory=self.build_packager,
            image_generator=self.image_generator,
            progress=self._progress,
        )

    def analyze_metrics(
        self,
        metrics: str,
        *,
        history: Sequence[str] = (),
        task_id: str | None = None,
    ) -> dict[str, Any]:
        if not metrics.strip():
            raise UsageError("Metrics input is empty; supply the numbers you want summarised.")
        result = self.runner.run(
            "A20",
            {"metrics": metrics, "experiment_history": list(history)},
            task_id=task_id,
            context="Use only the numbers supplied. Do not invent metrics.",
        )
        return result.output

    # ------------------------------------------------------------------ tasks
    def create_task(
        self,
        command: str,
        *,
        footage: str | Path | None = None,
        workflow: str = "content",
    ) -> Task:
        if not command.strip():
            raise UsageError("A task needs a request, e.g. mahi task \"Create a reel from input/clip.mp4\"")
        footage_path: Path | None = None
        if footage:
            footage_path = self.guard.resolve_input(footage)
        task = self.store.create_task(
            command.strip(),
            workflow,
            footage_path=str(footage_path) if footage_path else None,
        )
        get_logger("tasks").info(
            "task %s created: %s", task.id, task.command, extra={"task_id": task.id}
        )
        return task

    def _pipeline_for(self, task: Task) -> ContentPipeline | FactoryPipeline:
        return self.factory if task.workflow == "factory" else self.pipeline

    def run_task(
        self,
        task_id: str,
        options: PipelineOptions | FactoryOptions | None = None,
    ) -> PipelineOutcome:
        task = self.store.get_task(task_id)
        return self._pipeline_for(task).run(task_id, options)

    def resume_task(self, task_id: str) -> PipelineOutcome:
        return self._pipeline_for(self.store.get_task(task_id)).resume(task_id)

    def approve_task(self, task_id: str, note: str | None = None) -> PipelineOutcome:
        task = self.store.get_task(task_id)
        approval = self.store.latest_approval(task_id)
        if approval is None:
            raise TaskStateError(
                f"Task {task_id} has not requested approval yet.",
                hint="Run the task first; it pauses at the approval step.",
            )
        if approval["status"] == "approved":
            raise TaskStateError(f"Task {task_id} is already approved.")
        self.store.decide_approval(task_id, "approved", note=note)
        get_logger("tasks").info("task %s approved by user", task_id, extra={"task_id": task_id})
        if task.status == TaskStatus.WAITING_FOR_APPROVAL:
            return self._pipeline_for(task).resume(task_id)
        report = Path(task.output_dir or self.settings.output_dir / task_id) / "report.md"
        return PipelineOutcome(
            task=self.store.get_task(task_id),
            status=task.status.value,
            paused=False,
            outputs={},
            result=task.result or {},
            report_path=report,
        )

    def reject_task(self, task_id: str, note: str | None = None) -> Task:
        approval = self.store.latest_approval(task_id)
        if approval is None or approval["status"] != "pending":
            raise TaskStateError(f"Task {task_id} has no pending approval to reject.")
        self.store.decide_approval(task_id, "rejected", note=note)
        self.store.add_event(task_id, "info", "task_rejected", note)
        get_logger("tasks").info("task %s rejected by user", task_id, extra={"task_id": task_id})
        return self.store.set_status(task_id, TaskStatus.CANCELLED, error="Rejected by user.")

    def cancel_task(self, task_id: str) -> Task:
        return self.store.cancel(task_id)

    def export_package(self, task_id: str, **kwargs: Any) -> dict[str, Any]:
        packager = self.build_packager()
        return packager.build(task_id, **kwargs).as_dict()

    def list_tasks(self, *, limit: int = 20, status: str | None = None) -> list[Task]:
        return self.store.list_tasks(limit=limit, status=status)

    def task_status(self, task_id: str) -> dict[str, Any]:
        task = self.store.get_task(task_id)
        return {
            "task": task.as_dict(),
            "steps": self.store.steps(task_id),
            "approval": self.store.latest_approval(task_id),
            "events": self.store.events(task_id=task_id, limit=20),
        }

    def require_approval(self, task_id: str) -> None:
        if not self.store.is_approved(task_id):
            raise ApprovalRequired(
                f"Task {task_id} is not approved.",
                hint=f"Run 'mahi task approve {task_id}' after reviewing the output.",
            )

    # ------------------------------------------------------------- publishing
    def publish_task(
        self,
        task_id: str,
        *,
        platform: str | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        task = self.store.get_task(task_id)
        if task.status != TaskStatus.COMPLETED:
            raise TaskStateError(
                f"Task {task_id} is {task.status.value}, not completed.",
                hint="Approve and finish the task before publishing.",
            )
        if not self.store.is_approved(task_id):
            raise ApprovalRequired(
                f"Task {task_id} is not approved for publishing.",
                hint=f"Run 'mahi task approve {task_id}' first.",
            )
        if not (self.settings.publish_enabled and self.settings.publish_webhook_url):
            raise TaskStateError(
                "Publishing is not configured.",
                hint="Set publishing.enabled=true and publishing.webhook_url in config/config.toml.",
            )
        result = task.result if isinstance(task.result, dict) else {}
        package_dir = Path(str((result.get("artifacts") or {}).get("package_dir") or ""))
        if not package_dir.is_dir():
            raise TaskStateError(
                "No export package was found for this task.",
                hint="Finish the task and approve it so the package is built.",
            )
        video = package_dir / "final.mp4"
        metadata_path = package_dir / "metadata.json"
        metadata: dict[str, Any] = {}
        if metadata_path.is_file():
            try:
                metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                metadata = {}
        caption = str(metadata.get("caption") or metadata.get("description") or "")
        chosen_platform = platform or str(metadata.get("platform") or "manual")
        publisher = WebhookPublisher(
            self.settings.publish_webhook_url,
            self.settings.publish_token,
            timeout_s=self.settings.publish_timeout_s,
        )
        published = publisher.publish(
            video,
            caption=caption,
            platform=chosen_platform,
            metadata={**metadata, "task_id": task_id, "note": note or ""},
        )
        metadata.update(
            {
                "published": True,
                "publishing_note": f"Published through webhook {published.endpoint}",
                "publish_response": published.body,
            }
        )
        metadata["published_at"] = utc_now()
        metadata_path.write_text(
            json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        self.store.add_event(
            task_id, "info", "published", f"{chosen_platform} via {published.endpoint}"
        )
        self.store.add_note(
            task_id=task_id,
            kind="publish",
            content=json.dumps(published.as_dict(), ensure_ascii=False),
        )
        return {"task_id": task_id, "platform": chosen_platform, **published.as_dict()}

    def publishing_status(self) -> dict[str, Any]:
        return self.publishing.status()

    def authorize_publishing(
        self,
        provider: str,
        *,
        open_browser: bool = True,
        on_url: Any = None,
    ) -> dict[str, Any]:
        return self.publishing.authorize(
            provider, open_browser=open_browser, on_url=on_url
        )

    def publish_platform(
        self,
        task_id: str,
        provider: str,
        *,
        public_url: str = "",
        privacy: str = "",
        note: str = "",
    ) -> dict[str, Any]:
        return self.publishing.publish(
            task_id,
            provider,
            public_url=public_url,
            privacy=privacy,
            note=note,
        )

    def close(self) -> None:
        return None


def build_orchestrator(settings: Settings | None = None) -> Orchestrator:
    resolved = settings or Settings.load()
    return Orchestrator(resolved)

