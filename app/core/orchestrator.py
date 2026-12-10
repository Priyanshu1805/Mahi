"""MAHI orchestrator: wires config, storage, agents, LLM, video, and workflow."""

from __future__ import annotations

import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.agents.registry import AgentRegistry
from app.agents.runner import AgentRunner
from app.assets.library import MEDIA_EXTENSIONS
from app.assets.providers import provider_status
from app.core.config import Settings
from app.core.errors import (
    ApprovalRequired,
    DependencyError,
    LlmUnavailable,
    TaskStateError,
    UsageError,
)
from app.core.logging_setup import get_logger
from app.integrations.export import ExportPackager
from app.llm.ollama import ChatMessage, OllamaClient
from app.memory.db import Database
from app.memory.tasks import Task, TaskStatus, TaskStore
from app.security.paths import PathGuard
from app.video.ffmpeg import FFmpegEngine, discover_tools
from app.voice.status import check_voice_stack
from app.voice.tts import PiperTTS
from app.workflows.content_pipeline import (
    ContentPipeline,
    PipelineOptions,
    PipelineOutcome,
)
from app.workflows.factory_pipeline import FactoryOptions, FactoryPipeline

ASK_SYSTEM_PROMPT = (
    "You are MAHI, a local-first personal AI assistant for video production. "
    "You run on the user's own computer with a small local model. "
    "Be concise and honest. You cannot browse the web, generate video footage, transcribe audio, "
    "or publish to social platforms in this version. If you do not know something, say so. "
    "Never invent sources, statistics, or results."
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
            progress=self._progress,
        )

    # ------------------------------------------------------------- factories
    def build_engine(self) -> FFmpegEngine:
        if self._engine is None:
            tools = discover_tools(self.settings.ffmpeg_path, self.settings.ffprobe_path)
            self._engine = FFmpegEngine(
                tools,
                timeout_s=self.settings.render_timeout_s,
                crf=self.settings.video_crf,
                preset=self.settings.video_preset,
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
        tts = PiperTTS.from_settings(self.settings)
        checks.append(
            Check(
                "tts",
                "ok" if tts.available else "warn",
                "Piper ready" if tts.available else "Piper not configured; reels are silent",
                "" if tts.available else "Set MAHI_PIPER_BIN and MAHI_PIPER_MODEL to add voiceover.",
            )
        )

        checks.append(
            Check(
                "resources",
                "ok",
                f"low_memory={self.settings.low_memory}, one LLM request and one render at a time",
            )
        )

        nvidia = shutil.which("nvidia-smi")
        if nvidia:
            try:
                gpu = subprocess.run(
                    [nvidia, "--query-gpu=name,memory.total", "--format=csv,noheader"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                detail = gpu.stdout.strip().splitlines()[0] if gpu.stdout.strip() else ""
                if gpu.returncode == 0 and detail:
                    checks.append(Check("gpu", "ok", detail))
                else:
                    checks.append(
                        Check("gpu", "warn", "nvidia-smi found but no GPU details returned.")
                    )
            except (OSError, subprocess.TimeoutExpired) as exc:
                checks.append(Check("gpu", "warn", f"GPU check failed: {exc}"))
        else:
            checks.append(
                Check(
                    "gpu",
                    "warn",
                    "No NVIDIA GPU detected; Ollama will use CPU (slower).",
                )
            )

        voice = check_voice_stack(self.settings.root)
        checks.append(
            Check(
                "voice",
                "warn",
                "Optional phase 7; push-to-talk ready"
                if voice["push_to_talk_ready"]
                else "Optional phase 7 not configured (CLI works without it)",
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
        return {
            "root": str(self.settings.root),
            "database": str(self.settings.db_path),
            "schema_version": self.db.schema_version(),
            "model": self.settings.ollama_model,
            "ollama": self.settings.ollama_base_url,
            "video_profile": self.settings.video_profile,
            "ffmpeg": ffmpeg_detail,
            "low_memory": self.settings.low_memory,
            "agents": len(self.registry),
            "asset_providers": [
                row["name"] for row in provider_status(self.settings) if row["enabled"]
            ],
            "task_counts": counts,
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

    def close(self) -> None:
        return None


def build_orchestrator(settings: Settings | None = None) -> Orchestrator:
    resolved = settings or Settings.load()
    return Orchestrator(resolved)

