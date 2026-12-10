"""Sequential end-to-end content workflow (spec section 6).

Steps run one at a time. Generative steps require a local Ollama model; tool
steps require FFmpeg. Nothing is fabricated when a tool or model is missing.
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.agents.runner import AgentRunner
from app.core.config import Settings
from app.core.errors import ApprovalRequired, MahiError, TaskStateError
from app.core.logging_setup import task_logger
from app.integrations.export import ExportPackager
from app.memory.tasks import StepStatus, Task, TaskStatus, TaskStore
from app.security.paths import PathGuard
from app.video.editor import VideoEditor
from app.video.ffmpeg import FFmpegEngine
from app.video.profiles import get_profile
from app.video.subtitles import build_cues, write_srt

STEPS: tuple[tuple[int, str, str | None], ...] = (
    (1, "plan", None),
    (2, "research", "A02"),
    (3, "verify_sources", "A03"),
    (4, "strategy", "A06"),
    (5, "script", "A09"),
    (6, "fact_check", "A10"),
    (7, "storyboard", "A11"),
    (8, "video_edit", "A15"),
    (9, "subtitles", "A16"),
    (10, "quality_check", "A18"),
    (11, "approval", "A19"),
    (12, "export_package", "A19"),
)

WILL_NOT_DO = [
    "Live web research (no browsing tool is configured)",
    "Generative video or image creation (no local generation model is installed)",
    "Automatic social-media publishing (manual upload only)",
    "Running model inference and video rendering at the same time",
]


@dataclass
class PipelineOptions:
    footage: Path | None = None
    sources: tuple[str, ...] = ()
    source_urls: tuple[str, ...] = ()
    duration_s: float | None = None
    tone: str = "friendly and factual"
    platform: str = "instagram"
    brief: str = ""
    start: str | None = None
    end: str | None = None
    profile: str = "vertical_720"

    def as_dict(self) -> dict[str, Any]:
        return {
            "footage": str(self.footage) if self.footage else None,
            "sources": list(self.sources),
            "source_urls": list(self.source_urls),
            "duration_s": self.duration_s,
            "tone": self.tone,
            "platform": self.platform,
            "brief": self.brief,
            "start": self.start,
            "end": self.end,
            "profile": self.profile,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PipelineOptions:
        footage = data.get("footage")
        return cls(
            footage=Path(footage) if footage else None,
            sources=tuple(data.get("sources") or ()),
            source_urls=tuple(data.get("source_urls") or ()),
            duration_s=data.get("duration_s"),
            tone=data.get("tone") or "friendly and factual",
            platform=data.get("platform") or "instagram",
            brief=data.get("brief") or "",
            start=data.get("start"),
            end=data.get("end"),
            profile=data.get("profile") or "vertical_720",
        )


@dataclass
class PipelineOutcome:
    task: Task
    status: str
    paused: bool
    outputs: dict[int, dict[str, Any]]
    result: dict[str, Any]
    report_path: Path

    def as_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task.id,
            "status": self.status,
            "paused_for_approval": self.paused,
            "report": str(self.report_path),
            "result": self.result,
        }


@dataclass
class _Context:
    task: Task
    options: PipelineOptions
    task_dir: Path
    duration_s: float
    limitations: list[str] = field(default_factory=list)
    outputs: dict[int, dict[str, Any]] = field(default_factory=dict)
    video: dict[str, Any] | None = None
    captions: dict[str, Any] | None = None
    quality: dict[str, Any] | None = None


def _hashtags(text: str, limit: int = 4) -> list[str]:
    words = re.findall(r"[a-zA-Z]{4,}", text.lower())
    seen: list[str] = []
    for word in words:
        if word in {"this", "that", "with", "your", "from", "what", "when", "have", "into"}:
            continue
        tag = f"#{word}"
        if tag not in seen:
            seen.append(tag)
        if len(seen) >= limit:
            break
    return seen or ["#content"]


def _truncate(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


class ContentPipeline:
    def __init__(
        self,
        settings: Settings,
        store: TaskStore,
        runner: AgentRunner,
        guard: PathGuard,
        *,
        engine: FFmpegEngine | None = None,
        engine_factory: Callable[[], FFmpegEngine] | None = None,
        packager: ExportPackager | None = None,
        packager_factory: Callable[[], ExportPackager] | None = None,
        progress: Callable[[str], None] | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.runner = runner
        self.guard = guard
        self.engine = engine
        self._engine_factory = engine_factory
        self.packager = packager
        self._packager_factory = packager_factory
        self._progress = progress or (lambda message: None)

    # -------------------------------------------------------------- public
    def run(
        self, task_id: str, options: PipelineOptions | None = None
    ) -> PipelineOutcome:
        task = self.store.get_task(task_id)
        if task.status in {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}:
            raise TaskStateError(f"Task {task_id} is already {task.status.value}.")
        if task.status == TaskStatus.WAITING_FOR_APPROVAL:
            return self.resume(task_id)

        plan = task.plan or {}
        stored = plan.get("options") if isinstance(plan, dict) else None
        effective = options or (
            PipelineOptions.from_dict(stored) if isinstance(stored, dict) else PipelineOptions()
        )
        if effective.footage is None and task.footage_path:
            effective.footage = Path(task.footage_path)
        if task.status == TaskStatus.QUEUED:
            self.store.set_status(task_id, TaskStatus.RUNNING)
        return self._execute(task_id, effective)

    def resume(self, task_id: str) -> PipelineOutcome:
        task = self.store.get_task(task_id)
        if task.status in {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}:
            raise TaskStateError(f"Task {task_id} is already {task.status.value}.")
        if task.status == TaskStatus.WAITING_FOR_APPROVAL and not self.store.is_approved(task_id):
            raise ApprovalRequired(
                f"Task {task_id} is waiting for your approval.",
                hint=f"Review the draft, then run 'mahi task approve {task_id}'.",
            )
        plan = task.plan or {}
        stored = plan.get("options") if isinstance(plan, dict) else None
        options = PipelineOptions.from_dict(stored) if isinstance(stored, dict) else PipelineOptions()
        if options.footage is None and task.footage_path:
            options.footage = Path(task.footage_path)
        if task.status == TaskStatus.WAITING_FOR_APPROVAL:
            self.store.set_status(task_id, TaskStatus.RUNNING)
        return self._execute(task_id, options)

    # ------------------------------------------------------------- internal
    def _execute(self, task_id: str, options: PipelineOptions) -> PipelineOutcome:
        task = self.store.get_task(task_id)
        task_dir = self.guard.resolve_output_dir(
            Path(task.output_dir) if task.output_dir else self.settings.output_dir / task_id
        )
        duration = options.duration_s or 30.0
        if options.footage and options.duration_s is None:
            try:
                duration = self._require_engine().probe(options.footage).duration_s or 30.0
            except MahiError:
                duration = 30.0
        stored_plan = task.plan if isinstance(task.plan, dict) else {}
        ctx = _Context(
            task=task,
            options=options,
            task_dir=task_dir,
            duration_s=duration,
            limitations=list(stored_plan.get("limitations") or []),
        )
        completed = self.store.completed_step_indices(task_id)
        log = task_logger("workflow", task_id)
        log.info("workflow started: %s (resume_from=%s)", task.command, min(completed) if completed else 1)
        self.store.add_event(task_id, "info", "workflow_started", f"resume_from={min(completed) if completed else 1}")

        for index, name, role_id in STEPS:
            if index in completed:
                ctx.outputs[index] = self._stored_output(task_id, index)
                if index == 8:
                    ctx.video = ctx.outputs[index]
                if index == 9:
                    ctx.captions = ctx.outputs[index]
                if index == 10:
                    ctx.quality = ctx.outputs[index]
                continue
            if self.store.get_task(task_id).status == TaskStatus.CANCELLED:
                raise TaskStateError(f"Task {task_id} was cancelled.")
            if index == 12 and not self.store.is_approved(task_id):
                raise ApprovalRequired(
                    f"Task {task_id} needs approval before export.",
                    hint=f"Run 'mahi task approve {task_id}'.",
                )

            step_id = self.store.start_step(
                task_id, index, name, role_id=role_id, payload=self._step_input(ctx, index)
            )
            log.info("step %d/12 %s started (role=%s)", index, name, role_id or "-")
            self._progress(f"[{index}/12] {name}" + (f" ({role_id})" if role_id else ""))
            try:
                output = self._dispatch(ctx, index)
                if output.get("_skip"):
                    self.store.finish_step(
                        step_id, StepStatus.SKIPPED, output={"reason": output["reason"]}
                    )
                else:
                    self.store.finish_step(step_id, StepStatus.COMPLETED, output=output)
                    ctx.outputs[index] = output
                log.info("step %d %s %s", index, name, "skipped" if output.get("_skip") else "completed")
                self._remember(ctx, index, output, role_id)
            except MahiError as exc:
                log.error("step %d %s failed: %s", index, name, exc.message)
                self.store.finish_step(step_id, StepStatus.FAILED, error=exc.message)
                self.store.set_status(task_id, TaskStatus.FAILED, error=exc.message)
                self.store.add_event(task_id, "error", "workflow_failed", exc.message)
                self._finalise(ctx, failed=True, error=exc.message)
                raise

            if index == 11:
                return self._pause_for_approval(ctx)

        return self._finalise(ctx)

    def _dispatch(self, ctx: _Context, index: int) -> dict[str, Any]:
        handlers: dict[int, Callable[[_Context], dict[str, Any]]] = {
            1: self._step_plan,
            2: self._step_research,
            3: self._step_verify,
            4: self._step_strategy,
            5: self._step_script,
            6: self._step_fact_check,
            7: self._step_storyboard,
            8: self._step_video,
            9: self._step_subtitles,
            10: self._step_quality,
            11: self._step_approval,
            12: self._step_export,
        }
        return handlers[index](ctx)

    def _llm_step(
        self,
        ctx: _Context,
        index: int,
        agent_id: str,
        payload: dict[str, Any],
        *,
        context: str = "",
        temperature: float = 0.3,
    ) -> dict[str, Any]:
        result = self.runner.run(
            agent_id,
            payload,
            task_id=ctx.task.id,
            context=context,
            temperature=temperature,
        )
        return result.output

    def _tool_step(
        self,
        ctx: _Context,
        agent_id: str,
        payload: dict[str, Any],
        executor: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> dict[str, Any]:
        return self.runner.run_tool(
            agent_id, payload, executor, task_id=ctx.task.id
        ).output

    # ----------------------------------------------------------------- steps
    def _step_plan(self, ctx: _Context) -> dict[str, Any]:
        if ctx.options.footage is not None:
            footage = str(self.guard.resolve_input(ctx.options.footage))
        else:
            footage = None
        requested_count = [
            int(value)
            for value in re.findall(
                r"\b(\d{1,3})\s*(?:videos?|reels?|clips?)\b", ctx.task.command, flags=re.IGNORECASE
            )
        ]
        extra_limitations: list[str] = []
        if requested_count and max(requested_count) > 1:
            extra_limitations.append(
                f"The request mentions {max(requested_count)} videos; MAHI v1 renders one "
                "video per task. Create one task per video."
            )
        plan = {
            "task_id": ctx.task.id,
            "workflow": "content",
            "steps": [
                {"step": number, "name": name, "role_id": role_id}
                for number, name, role_id in STEPS
            ],
            "options": {**ctx.options.as_dict(), "footage": footage},
            "will_not_do": WILL_NOT_DO,
            "limitations": [
                *(
                    []
                    if footage
                    else ["No footage supplied: the workflow will skip video rendering."]
                ),
                *extra_limitations,
            ],
        }
        self.store.save_plan(ctx.task.id, plan)
        ctx.limitations = list(plan["limitations"])
        return plan

    def _allowed_sources(self, ctx: _Context) -> list[str]:
        return [*ctx.options.sources, *ctx.options.source_urls]

    def _step_research(self, ctx: _Context) -> dict[str, Any]:
        payload = {
            "topic": ctx.task.command,
            "source_material": list(ctx.options.sources),
            "source_urls": list(ctx.options.source_urls),
        }
        output = self._llm_step(ctx, 2, "A02", payload, context="No live browsing is available.")
        allowed = [s.strip().lower() for s in self._allowed_sources(ctx) if s.strip()]
        neutral = {"unavailable", "user-provided", "hypothesis", "none", ""}
        kept: list[dict[str, Any]] = []
        dropped = 0
        for note in output.get("notes", []):
            source = str(note.get("source", "")).strip().lower()
            if source in neutral:
                kept.append(note)
                continue
            grounded = any(source in item or item in source for item in allowed)
            if grounded:
                kept.append(note)
            else:
                dropped += 1
        if dropped:
            self._add_limitation(
                ctx,
                f"{dropped} research note(s) had no matching supplied source and were discarded.",
            )
            output["notes"] = kept
            output.setdefault("limitations", []).append(
                f"{dropped} unsourced note(s) were discarded by MAHI's grounding check."
            )
        return output

    def _add_limitation(self, ctx: _Context, text: str) -> None:
        if text not in ctx.limitations:
            ctx.limitations.append(text)
        plan = self.store.get_task(ctx.task.id).plan
        if isinstance(plan, dict):
            plan["limitations"] = list(ctx.limitations)
            self.store.save_plan(ctx.task.id, plan)

    def _step_verify(self, ctx: _Context) -> dict[str, Any]:
        research = ctx.outputs[2]
        claims = [
            {"claim": note.get("claim", ""), "source": note.get("source", "")}
            for note in research.get("notes", [])
            if note.get("claim")
        ]
        if not claims:
            self._add_limitation(
                ctx,
                "No grounded claims were available, so source verification had nothing to check.",
            )
        return self._llm_step(
            ctx,
            3,
            "A03",
            {"claims": claims},
            context="Only judge claims against the supplied source strings.",
        )

    def _step_strategy(self, ctx: _Context) -> dict[str, Any]:
        verification = ctx.outputs[3]
        notes = json.dumps(
            {
                "supported": verification.get("supported", []),
                "uncertain": verification.get("uncertain", []),
                "unsupported": verification.get("unsupported", []),
                "notes": verification.get("notes", ""),
            },
            ensure_ascii=False,
        )
        if not verification.get("supported") and not verification.get("uncertain"):
            self._add_limitation(
                ctx, "No verified claims were available; treat all facts in the output as unverified."
            )
        brief = ctx.options.brief or (
            f"Command: {ctx.task.command}. Platform: {ctx.options.platform}. "
            f"Target duration: {ctx.duration_s:.0f}s."
        )
        return self._llm_step(
            ctx, 4, "A06", {"verified_notes": notes, "channel_brief": brief}
        )

    def _step_script(self, ctx: _Context) -> dict[str, Any]:
        strategy = ctx.outputs[4]
        return self._llm_step(
            ctx,
            5,
            "A09",
            {
                "brief": json.dumps(strategy, ensure_ascii=False),
                "angle": strategy.get("angle", ""),
                "duration_seconds": float(max(5, ctx.duration_s)),
                "tone": ctx.options.tone,
            },
            context="Use only the facts present in the brief.",
        )

    def _step_fact_check(self, ctx: _Context) -> dict[str, Any]:
        script = ctx.outputs[5].get("narration", "")
        verification = ctx.outputs[3]
        evidence = [
            *verification.get("supported", []),
            *verification.get("uncertain", []),
            *[note.get("source", "") for note in ctx.outputs[2].get("notes", [])],
        ]
        return self._llm_step(
            ctx,
            6,
            "A10",
            {"script": script, "evidence": [item for item in evidence if item]},
        )

    def _step_storyboard(self, ctx: _Context) -> dict[str, Any]:
        script = ctx.outputs[5]
        return self._llm_step(
            ctx,
            7,
            "A11",
            {
                "script": script.get("narration", ""),
                "duration_seconds": float(max(5, ctx.duration_s)),
            },
        )

    def _require_engine(self) -> FFmpegEngine:
        if self.engine is None and self._engine_factory is not None:
            self.engine = self._engine_factory()
        if self.engine is None:
            raise MahiError("Video engine is not configured.")
        return self.engine

    def _step_video(self, ctx: _Context) -> dict[str, Any]:
        if ctx.options.footage is None:
            reason = "No user-provided footage was supplied, so no video was rendered."
            if ctx.options.start or ctx.options.end:
                reason += " Trim was requested but ignored because there was no footage."
            return {"_skip": True, "reason": reason}
        engine = self._require_engine()
        source = self.guard.resolve_input(ctx.options.footage)
        profile = get_profile(ctx.options.profile)

        def executor(payload: dict[str, Any]) -> dict[str, Any]:
            before = (source.stat().st_size, source.stat().st_mtime_ns)
            current = source
            operations: list[str] = []
            unchanged = True
            if ctx.options.start or ctx.options.end:
                trimmed = self.guard.unique_path(ctx.task_dir / "trimmed.mp4")
                result = VideoEditor(engine).trim(
                    source, trimmed, start=ctx.options.start, end=ctx.options.end
                )
                operations.append("trim")
                unchanged = unchanged and result.source_unchanged
                current = result.output_path
                validation = result.validation
            else:
                validation = engine.validate(current, min_duration=0.1)

            info = engine.probe(current)
            if (info.width, info.height) != (profile.width, profile.height):
                draft = self.guard.unique_path(ctx.task_dir / "draft.mp4")
                result = VideoEditor(engine).to_profile(current, draft, profile.name)
                operations.append(f"resize_pad:{profile.name}")
                unchanged = unchanged and result.source_unchanged
                validation = result.validation
                draft_path = result.output_path
            else:
                draft_path = self.guard.unique_path(ctx.task_dir / "draft.mp4")
                shutil.copy2(current, draft_path)
                operations.append("passthrough")
                validation = engine.validate(draft_path, profile=profile)

            return {
                "output_path": str(draft_path),
                "operations_applied": operations,
                "validation": {
                    "exists": True,
                    "size_bytes": int(validation["size_bytes"]),
                    "duration_seconds": float(validation["duration_seconds"]),
                    "width": int(validation["width"]),
                    "height": int(validation["height"]),
                    "has_video": bool(validation["has_video"]),
                    "has_audio": bool(validation["has_audio"]),
                },
                "source_unchanged": unchanged
                and (source.stat().st_size, source.stat().st_mtime_ns) == before,
                "notes": f"Rendered {profile.width}x{profile.height} from user-supplied footage.",
            }

        payload = {
            "source_file": str(source),
            "operations": ["trim"] if (ctx.options.start or ctx.options.end) else ["profile"],
            "profile": profile.name,
            "start": ctx.options.start or "00:00:00",
            "end": ctx.options.end or "end",
        }
        output = self._tool_step(ctx, "A15", payload, executor)
        ctx.video = output
        ctx.duration_s = float(output["validation"]["duration_seconds"]) or ctx.duration_s
        return output

    def _step_subtitles(self, ctx: _Context) -> dict[str, Any]:
        script = ctx.outputs[5].get("narration", "")
        duration = ctx.duration_s

        def executor(payload: dict[str, Any]) -> dict[str, Any]:
            cues = build_cues(script, duration)
            srt_path = write_srt(cues, self.guard.unique_path(ctx.task_dir / "captions.srt"))
            caption = _truncate(script, 150)
            return {
                "srt_path": str(srt_path),
                "cues": [cue.as_dict() for cue in cues],
                "transcription_performed": False,
                "platform_caption": caption,
                "hashtags": _hashtags(ctx.outputs[4].get("angle", "") + " " + script),
            }

        payload = {
            "script": script,
            "duration_seconds": float(max(1.0, duration)),
            "transcription_enabled": False,
            "platform": ctx.options.platform,
        }
        output = self._tool_step(ctx, "A16", payload, executor)
        ctx.captions = output
        return output

    def _step_quality(self, ctx: _Context) -> dict[str, Any]:
        draft = ctx.video.get("output_path") if ctx.video else ""
        fact = ctx.outputs[6]
        captions = ctx.captions or {}

        def executor(payload: dict[str, Any]) -> dict[str, Any]:
            issues: list[dict[str, str]] = []
            if not draft:
                issues.append(
                    {
                        "area": "technical",
                        "severity": "warning",
                        "detail": "No video was rendered because no footage was supplied.",
                    }
                )
            else:
                engine = self._require_engine()
                try:
                    engine.validate(draft, min_duration=0.2)
                    issues.append(
                        {
                            "area": "technical",
                            "severity": "info",
                            "detail": "Rendered file passed ffprobe validation.",
                        }
                    )
                except MahiError as exc:
                    issues.append(
                        {"area": "technical", "severity": "blocker", "detail": exc.message}
                    )
            for flagged in fact.get("flagged", []):
                issues.append(
                    {"area": "factual", "severity": "warning", "detail": str(flagged)}
                )
            if ctx.options.footage:
                issues.append(
                    {
                        "area": "rights",
                        "severity": "info",
                        "detail": "Footage was supplied by the user; MAHI cannot verify rights.",
                    }
                )
            caption = str(captions.get("platform_caption", ""))
            if len(caption) > 2200:
                issues.append(
                    {
                        "area": "technical",
                        "severity": "warning",
                        "detail": "Caption exceeds 2200 characters.",
                    }
                )
            blockers = [i for i in issues if i["severity"] == "blocker"]
            passed = not blockers
            report_lines = [
                "# Quality report",
                "",
                f"Task: {ctx.task.id}",
                f"Draft: {draft or 'none'}",
                f"Passed: {'yes' if passed else 'no'}",
                "",
                "## Findings",
                "",
                *[
                    f"- [{issue['severity']}] {issue['area']}: {issue['detail']}"
                    for issue in issues
                ],
                "",
                "## Honest limits",
                "",
                "- Technical checks use ffprobe only; they do not judge creative quality.",
                "- Rights and factual checks depend on the supplied evidence.",
                "- No audio transcription was performed.",
            ]
            report = "\n".join(report_lines) + "\n"
            (ctx.task_dir / "qa_report.md").write_text(report, encoding="utf-8")
            return {"issues": issues, "passed": passed, "report": report}

        payload = {
            "draft_path": draft or "",
            "metadata": json.dumps(
                {
                    "caption": captions.get("platform_caption", ""),
                    "hashtags": captions.get("hashtags", []),
                    "platform": ctx.options.platform,
                },
                ensure_ascii=False,
            ),
            "script": ctx.outputs[5].get("narration", ""),
            "sources": [str(s) for s in self._allowed_sources(ctx)] or ["user-provided"],
        }
        output = self._tool_step(ctx, "A18", payload, executor)
        ctx.quality = output
        return output

    def _step_approval(self, ctx: _Context) -> dict[str, Any]:
        def executor(payload: dict[str, Any]) -> dict[str, Any]:
            self.store.request_approval(ctx.task.id, "publish")
            return {
                "status": "waiting_for_approval",
                "package_contents": [],
                "blocked_reason": "Explicit human approval is required before export.",
                "manual_upload_checklist": [
                    "Review the draft video and QA report.",
                    f"Run 'mahi task approve {ctx.task.id}' to approve.",
                    "Upload the exported package manually.",
                ],
            }

        payload = {
            "package_dir": str(ctx.task_dir),
            "platform": ctx.options.platform,
            "approval_status": "pending",
        }
        return self._tool_step(ctx, "A19", payload, executor)

    def _step_export(self, ctx: _Context) -> dict[str, Any]:
        if not ctx.video:
            return {
                "_skip": True,
                "reason": "Nothing to export: no video was rendered in this task.",
            }
        if self.packager is None and self._packager_factory is not None:
            self.packager = self._packager_factory()
        if self.packager is None:
            raise MahiError("Export packager is not configured.")
        captions = ctx.captions or {}
        strategy = ctx.outputs.get(4) or {}
        quality = ctx.quality or {}

        def executor(payload: dict[str, Any]) -> dict[str, Any]:
            result = self.packager.build(
                ctx.task.id,
                video_path=ctx.video["output_path"],
                caption=captions.get("platform_caption", ""),
                hashtags=list(captions.get("hashtags", [])),
                title=_truncate(strategy.get("angle", ""), 90),
                description=captions.get("platform_caption", ""),
                platform=ctx.options.platform,
                srt_path=captions.get("srt_path"),
                qa_report=quality.get("report", ""),
            )
            return {
                "status": "ready",
                "package_contents": list(result.files),
                "blocked_reason": "",
                "manual_upload_checklist": [
                    "Open the package folder.",
                    "Upload final.mp4 manually.",
                    "Paste caption.txt and hashtags.txt.",
                ],
            }

        payload = {
            "package_dir": str(ctx.task_dir),
            "platform": ctx.options.platform,
            "approval_status": "approved",
        }
        return self._tool_step(ctx, "A19", payload, executor)

    # ------------------------------------------------------------- lifecycle
    def _pause_for_approval(self, ctx: _Context) -> PipelineOutcome:
        self.store.set_status(ctx.task.id, TaskStatus.WAITING_FOR_APPROVAL)
        task_logger("workflow", ctx.task.id).info("waiting for user approval")
        result = self._build_result(ctx, status="waiting_for_approval", extra={
            "approval": self.store.latest_approval(ctx.task.id),
        })
        report = self._write_report(ctx, result)
        self.store.save_result(ctx.task.id, result)
        return PipelineOutcome(
            task=self.store.get_task(ctx.task.id),
            status="waiting_for_approval",
            paused=True,
            outputs=ctx.outputs,
            result=result,
            report_path=report,
        )

    def _finalise(
        self, ctx: _Context, *, failed: bool = False, error: str | None = None
    ) -> PipelineOutcome:
        status = "failed" if failed else "completed"
        result = self._build_result(
            ctx,
            status=status,
            extra={"error": error} if error else {},
        )
        report = self._write_report(ctx, result)
        result["report"] = str(report)
        self.store.save_result(ctx.task.id, result)
        if not failed:
            self.store.set_status(ctx.task.id, TaskStatus.COMPLETED)
            self.store.add_event(ctx.task.id, "info", "workflow_completed", str(report))
        task_logger("workflow", ctx.task.id).info("workflow %s: %s", status, report)
        return PipelineOutcome(
            task=self.store.get_task(ctx.task.id),
            status=status,
            paused=False,
            outputs=ctx.outputs,
            result=result,
            report_path=report,
        )

    def _build_result(
        self, ctx: _Context, *, status: str, extra: dict[str, Any]
    ) -> dict[str, Any]:
        artifacts: dict[str, Any] = {}
        if ctx.video:
            artifacts["video"] = ctx.video.get("output_path")
            artifacts["video_validation"] = ctx.video.get("validation")
        if ctx.captions:
            artifacts["subtitles"] = ctx.captions.get("srt_path")
        quality = ctx.quality or {}
        limitations = [*ctx.limitations, *WILL_NOT_DO]
        if not ctx.video:
            limitations.append("No MP4 was rendered because no footage was supplied.")
        if not self.store.is_approved(ctx.task.id):
            limitations.append("Content has not been approved or published.")
        return {
            "task_id": ctx.task.id,
            "status": status,
            "workflow": "content",
            "artifacts": artifacts,
            "quality_passed": quality.get("passed"),
            "limitations": limitations,
            "approval": self.store.latest_approval(ctx.task.id),
            **extra,
        }

    def _write_report(self, ctx: _Context, result: dict[str, Any]) -> Path:
        steps = self.store.steps(ctx.task.id)
        lines = [
            f"# MAHI task report — {ctx.task.id}",
            "",
            f"- Command: {ctx.task.command}",
            f"- Status: {result.get('status')}",
            f"- Created: {ctx.task.created_at}",
            f"- Model: {self.runner.llm.model}",
            f"- Video profile: {ctx.options.profile}",
            "",
            "## Steps",
            "",
            "| # | Step | Role | Status |",
            "|---|------|------|--------|",
            *[
                f"| {step['step_index']} | {step['name']} | {step['role_id'] or '-'} | {step['status']} |"
                for step in steps
            ],
            "",
            "## Artifacts",
            "",
        ]
        artifacts = result.get("artifacts") or {}
        if artifacts:
            lines.extend(f"- {key}: {value}" for key, value in artifacts.items())
        else:
            lines.append("- None produced")
        lines.extend(["", "## Limitations", ""])
        lines.extend(f"- {item}" for item in result.get("limitations", []))
        if result.get("error"):
            lines.extend(["", "## Error", "", str(result["error"])])
        lines.extend(
            [
                "",
                "## Truthfulness note",
                "",
                "MAHI only reports what actually ran. No live web research, video generation,",
                "transcription, or social publishing happened unless a tool above recorded it.",
                "",
            ]
        )
        path = ctx.task_dir / "report.md"
        path.write_text("\n".join(lines), encoding="utf-8")
        return path

    def _remember(
        self, ctx: _Context, index: int, output: dict[str, Any], role_id: str | None
    ) -> None:
        name = dict((number, name) for number, name, _ in STEPS).get(index, str(index))
        content = _truncate(json.dumps(output, ensure_ascii=False, default=str), 1500)
        self.store.add_note(
            task_id=ctx.task.id,
            role_id=role_id,
            kind=f"step_{index}_{name}",
            content=content,
        )

    def _stored_output(self, task_id: str, index: int) -> dict[str, Any]:
        for step in self.store.steps(task_id):
            if step["step_index"] == index and isinstance(step["output"], dict):
                return step["output"]
        return {}

    def _step_input(self, ctx: _Context, index: int) -> dict[str, Any]:
        if index == 1:
            return {
                "command": ctx.task.command,
                "footage": str(ctx.options.footage) if ctx.options.footage else None,
                "sources": list(ctx.options.sources),
                "platform": ctx.options.platform,
            }
        return {"previous_step": index - 1}
