"""Story-to-reel factory: script, scenes, assets, voice, captions, render, approval."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.agents.runner import AgentRunner
from app.assets.library import MEDIA_EXTENSIONS
from app.assets.models import AssetSelection, ChosenAsset
from app.assets.service import AssetService
from app.core.config import Settings
from app.core.errors import (
    ApprovalRequired,
    MahiError,
    TaskStateError,
    TtsError,
    UsageError,
)
from app.core.logging_setup import task_logger
from app.images.base import ImageGenerator
from app.integrations.export import ExportPackager
from app.memory.tasks import StepStatus, Task, TaskStatus, TaskStore
from app.reference import ReferenceAnalyzer
from app.security.paths import PathGuard
from app.video.editing import apply_reference_pacing
from app.video.editor import VideoEditor
from app.video.ffmpeg import FFmpegEngine
from app.video.kinetic import write_ass
from app.video.profiles import get_profile
from app.video.scenes import SceneRenderer, find_font
from app.video.subtitles import build_cues, write_srt
from app.voice.tts import MultiVoiceTTS
from app.workflows.content_pipeline import PipelineOutcome

FACTORY_STEPS: tuple[tuple[int, str, str | None], ...] = (
    (1, "plan", None),
    (2, "script", "A09"),
    (3, "scenes", "A11"),
    (4, "asset_plan", "A12"),
    (5, "assets", None),
    (6, "voiceover", "A14"),
    (7, "captions", "A16"),
    (8, "render", "A15"),
    (9, "seo", "A17"),
    (10, "quality", "A18"),
    (11, "approval", "A19"),
    (12, "export_package", "A19"),
)

FACTORY_WILL_NOT_DO = [
    "Live web research (the factory uses the story prompt and supplied notes only)",
    "Generative video (AI images are optional and require FLUX/SDXL or ComfyUI)",
    "Audio transcription (captions come from the script)",
    "Automatic social-media publishing without a configured webhook",
    "Wake-word or continuous listening inside the factory (the voice CLI is separate)",
    "Icons8, YouTube Search, Coqui TTS, or openWakeWord (not bundled)",
    "Running model inference (LLM, STT, or images) and video rendering at the same time",
]


@dataclass
class FactoryOptions:
    story: str = ""
    duration_s: float | None = None
    tone: str = "energetic and clear"
    platform: str = "instagram"
    profile: str = "vertical_720"
    voice: bool = True
    remote_assets: bool = True
    max_scenes: int | None = None
    burn_captions: bool = True
    generate_images: bool = False
    image_model: str = ""
    reference: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "story": self.story,
            "duration_s": self.duration_s,
            "tone": self.tone,
            "platform": self.platform,
            "profile": self.profile,
            "voice": self.voice,
            "remote_assets": self.remote_assets,
            "max_scenes": self.max_scenes,
            "burn_captions": self.burn_captions,
            "generate_images": self.generate_images,
            "image_model": self.image_model,
            "reference": self.reference,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FactoryOptions:
        return cls(
            story=str(data.get("story") or ""),
            duration_s=data.get("duration_s"),
            tone=str(data.get("tone") or "energetic and clear"),
            platform=str(data.get("platform") or "instagram"),
            profile=str(data.get("profile") or "vertical_720"),
            voice=bool(data.get("voice", True)),
            remote_assets=bool(data.get("remote_assets", True)),
            max_scenes=data.get("max_scenes"),
            burn_captions=bool(data.get("burn_captions", True)),
            generate_images=bool(data.get("generate_images", False)),
            image_model=str(data.get("image_model") or ""),
            reference=str(data.get("reference") or ""),
        )


@dataclass
class _Context:
    task: Task
    options: FactoryOptions
    task_dir: Path
    duration_s: float
    reference_profile: dict[str, Any] | None = None
    reference_path: Path | None = None
    limitations: list[str] = field(default_factory=list)
    outputs: dict[int, dict[str, Any]] = field(default_factory=dict)
    scenes: list[dict[str, Any]] = field(default_factory=list)
    descriptions: dict[int, str] = field(default_factory=dict)
    assets: list[ChosenAsset] = field(default_factory=list)
    attribution: Path | None = None
    voiceover: dict[str, Any] | None = None
    voiceover_path: Path | None = None
    voiceover_duration: float = 0.0
    captions: dict[str, Any] | None = None
    video: dict[str, Any] | None = None
    seo: dict[str, Any] | None = None
    quality: dict[str, Any] | None = None


def _truncate(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _hashtags(text: str, limit: int = 5) -> list[str]:
    words = re.findall(r"[a-zA-Z\u0900-\u097F]{4,}", text.lower())
    seen: list[str] = []
    for word in words:
        if word in {"this", "that", "with", "your", "from", "what", "when", "have", "into", "reel", "video"}:
            continue
        tag = f"#{word}"
        if tag not in seen:
            seen.append(tag)
        if len(seen) >= limit:
            break
    return seen or ["#reels"]


def _split_sentences(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"(?<=[.!?।])\s+", text) if part.strip()]


def normalise_scenes(
    raw: Sequence[dict[str, Any]],
    target_duration: float,
    max_scenes: int,
    narration: str,
) -> tuple[list[dict[str, Any]], str | None]:
    max_scenes = max(1, int(max_scenes))
    target_duration = max(1.0, float(target_duration))
    cleaned: list[dict[str, Any]] = []
    for position, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            continue
        try:
            duration = float(item.get("duration_seconds") or 0)
        except (TypeError, ValueError):
            continue
        if duration < 0.5:
            continue
        try:
            index = int(item.get("index") or position)
        except (TypeError, ValueError):
            index = position
        cleaned.append(
            {
                "index": index,
                "duration_seconds": duration,
                "visual": str(item.get("visual") or ""),
                "on_screen_text": str(item.get("on_screen_text") or ""),
                "narration_excerpt": str(item.get("narration_excerpt") or ""),
            }
        )
    cleaned.sort(key=lambda scene: scene["index"])

    split_note: str | None = None
    split_from_single = False
    if len(cleaned) <= 1 and narration.strip():
        sentences = _split_sentences(narration)
        if len(sentences) >= 2:
            count = min(max_scenes, max(2, len(sentences)))
            size = math.ceil(len(sentences) / count)
            groups = [sentences[i : i + size] for i in range(0, len(sentences), size)]
            cleaned = []
            for position, group in enumerate(groups, start=1):
                text = " ".join(group)
                words = max(1, len(text.split()))
                cleaned.append(
                    {
                        "index": position,
                        "duration_seconds": float(words),
                        "visual": text,
                        "on_screen_text": _truncate(text, 42),
                        "narration_excerpt": text,
                    }
                )
            split_from_single = True

    if not cleaned:
        return [], "No usable scenes were produced."
    min_duration = 0.8
    max_by_duration = max(1, int(target_duration // min_duration))
    cleaned = cleaned[: min(max_scenes, max_by_duration)]
    if split_from_single:
        split_note = (
            "The storyboard returned one scene, so MAHI split the narration into "
            f"{len(cleaned)} text-card scenes."
        )
    weights = [scene["duration_seconds"] for scene in cleaned]
    total = sum(weights) or float(len(cleaned))
    remaining = target_duration
    for position, (scene, weight) in enumerate(zip(cleaned, weights, strict=True)):
        scenes_left = len(cleaned) - position
        if scenes_left == 1:
            duration = remaining
        else:
            proportional = target_duration * weight / total
            duration = max(min_duration, proportional)
            duration = min(duration, remaining - min_duration * (scenes_left - 1))
            remaining -= duration
        scene["duration_seconds"] = round(max(min_duration, duration), 3)
    return cleaned, split_note


class FactoryPipeline:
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
        asset_service: AssetService | None = None,
        image_generator: ImageGenerator | None = None,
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
        self.asset_service = asset_service
        self.image_generator = image_generator
        self._progress = progress or (lambda _message: None)

    # -------------------------------------------------------------- public
    def run(self, task_id: str, options: FactoryOptions | None = None) -> PipelineOutcome:
        task = self.store.get_task(task_id)
        if task.status in {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}:
            raise TaskStateError(f"Task {task_id} is already {task.status.value}.")
        if task.status == TaskStatus.WAITING_FOR_APPROVAL:
            return self.resume(task_id)
        stored = (task.plan or {}).get("options") if isinstance(task.plan, dict) else None
        effective = options or (
            FactoryOptions.from_dict(stored) if isinstance(stored, dict) else FactoryOptions()
        )
        if not effective.story:
            effective.story = task.command
        self.validate_options(effective)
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
                hint=f"Review the reel, then run 'mahi task approve {task_id}'.",
            )
        stored = (task.plan or {}).get("options") if isinstance(task.plan, dict) else None
        options = (
            FactoryOptions.from_dict(stored) if isinstance(stored, dict) else FactoryOptions()
        )
        if not options.story:
            options.story = task.command
        self.validate_options(options)
        if task.status == TaskStatus.WAITING_FOR_APPROVAL:
            self.store.set_status(task_id, TaskStatus.RUNNING)
        return self._execute(task_id, options)

    @staticmethod
    def validate_options(options: FactoryOptions) -> None:
        get_profile(options.profile)
        if options.duration_s is not None:
            try:
                options.duration_s = float(options.duration_s)
            except (TypeError, ValueError) as exc:
                raise UsageError("Duration must be a number of seconds.") from exc
            if not math.isfinite(options.duration_s) or options.duration_s < 1:
                raise UsageError("Duration must be a finite number of seconds (at least 1).")
        if options.max_scenes is not None:
            try:
                options.max_scenes = int(options.max_scenes)
            except (TypeError, ValueError) as exc:
                raise UsageError("Max scenes must be a whole number.") from exc
            if options.max_scenes < 1:
                raise UsageError("Max scenes must be at least 1.")

    # ------------------------------------------------------------- internal
    def _execute(self, task_id: str, options: FactoryOptions) -> PipelineOutcome:
        task = self.store.get_task(task_id)
        task_dir = self.guard.resolve_output_dir(
            Path(task.output_dir) if task.output_dir else self.settings.output_dir / task_id
        )
        duration = options.duration_s or self.settings.factory_duration_s
        stored_plan = task.plan if isinstance(task.plan, dict) else {}
        ctx = _Context(
            task=task,
            options=options,
            task_dir=task_dir,
            duration_s=float(duration),
            limitations=list(stored_plan.get("limitations") or []),
        )
        if options.reference:
            self._load_reference(ctx)
        completed = self.store.completed_step_indices(task_id)
        log = task_logger("factory", task_id)
        log.info("factory started: %s (resume_from=%s)", task.command, min(completed) if completed else 1)
        self.store.add_event(
            task_id,
            "info",
            "factory_started",
            f"resume_from={min(completed) if completed else 1}",
        )

        for index, name, role_id in FACTORY_STEPS:
            if index in completed:
                self._hydrate(ctx, index)
                continue
            if self.store.get_task(task_id).status == TaskStatus.CANCELLED:
                raise TaskStateError(f"Task {task_id} was cancelled.")
            if index == 12 and not self.store.is_approved(task_id):
                raise ApprovalRequired(
                    f"Task {task_id} needs approval before export.",
                    hint=f"Run 'mahi task approve {task_id}'.",
                )
            step_id = self.store.start_step(task_id, index, name, role_id=role_id)
            log.info("step %d/12 %s started (role=%s)", index, name, role_id or "-")
            self._progress(f"[{index}/12] {name}" + (f" ({role_id})" if role_id else ""))
            try:
                output = self._dispatch(ctx, index)
                self.store.finish_step(step_id, StepStatus.COMPLETED, output=output)
                ctx.outputs[index] = output
                self._remember(ctx, index, output)
                log.info("step %d %s completed", index, name)
            except MahiError as exc:
                log.error("step %d %s failed: %s", index, name, exc.message)
                self.store.finish_step(step_id, StepStatus.FAILED, error=exc.message)
                self.store.set_status(task_id, TaskStatus.FAILED, error=exc.message)
                self.store.add_event(task_id, "error", "factory_failed", exc.message)
                self._finalise(ctx, failed=True, error=exc.message)
                raise
            except Exception as exc:
                message = f"{type(exc).__name__}: {exc}"
                log.exception("step %d %s crashed", index, name)
                self.store.finish_step(step_id, StepStatus.FAILED, error=message)
                self.store.set_status(task_id, TaskStatus.FAILED, error=message)
                self.store.add_event(task_id, "error", "factory_failed", message)
                self._finalise(ctx, failed=True, error=message)
                raise MahiError(f"Factory step {index} ({name}) failed: {message}") from exc

            if index == 11:
                return self._pause_for_approval(ctx)

        return self._finalise(ctx)

    def _load_reference(self, ctx: _Context) -> None:
        profile_path = ctx.task_dir / "reference_profile.json"
        try:
            if profile_path.is_file():
                ctx.reference_profile = json.loads(profile_path.read_text(encoding="utf-8"))
                ctx.reference_path = profile_path
                return
            analyzer = ReferenceAnalyzer(
                guard=self.guard,
                download_dir=self.settings.reference_dir,
                timeout_s=self.settings.reference_timeout_s,
                scene_threshold=self.settings.reference_scene_threshold,
                caption_threshold=self.settings.reference_caption_threshold,
            )
            ctx.reference_profile = analyzer.analyze(ctx.options.reference, profile_path)
            ctx.reference_path = profile_path
            self._add_limitation(
                ctx,
                f"Reference profile applied: {profile_path.name} "
                f"({ctx.reference_profile.get('source', {}).get('duration_s', '?')}s analyzed).",
            )
        except Exception as exc:
            self._add_limitation(
                ctx,
                f"Reference analysis failed; continuing without reference pacing: {exc}",
            )

    def _dispatch(self, ctx: _Context, index: int) -> dict[str, Any]:
        handlers: dict[int, Callable[[_Context], dict[str, Any]]] = {
            1: self._step_plan,
            2: self._step_script,
            3: self._step_scenes,
            4: self._step_asset_plan,
            5: self._step_assets,
            6: self._step_voiceover,
            7: self._step_captions,
            8: self._step_render,
            9: self._step_seo,
            10: self._step_quality,
            11: self._step_approval,
            12: self._step_export,
        }
        return handlers[index](ctx)

    def _stored_output(self, task_id: str, index: int) -> dict[str, Any]:
        for step in self.store.steps(task_id):
            if step["step_index"] == index and step["status"] == StepStatus.COMPLETED.value:
                return step["output"] or {}
        return {}

    def _hydrate(self, ctx: _Context, index: int) -> None:
        output = self._stored_output(ctx.task.id, index)
        ctx.outputs[index] = output
        if index == 3:
            ctx.scenes = list(output.get("scenes") or [])
        elif index == 4:
            ctx.descriptions = {
                int(item["scene_index"]): str(item.get("description", ""))
                for item in output.get("required_assets") or []
                if item.get("scene_index")
            }
        elif index == 5:
            ctx.assets = [
                ChosenAsset(
                    scene_index=int(item["scene_index"]),
                    kind=str(item["kind"]),
                    path=Path(item["path"]) if item.get("path") else None,
                    provider=str(item.get("provider", "")),
                    page_url=str(item.get("page_url", "")),
                    author=str(item.get("author", "")),
                    license=str(item.get("license", "")),
                    query=str(item.get("query", "")),
                    fallback_text=str(item.get("fallback_text", "")),
                )
                for item in output.get("assets") or []
            ]
            ctx.attribution = Path(output["attribution"]) if output.get("attribution") else None
        elif index == 6:
            ctx.voiceover = output
            candidate = ctx.task_dir / "voiceover.wav"
            if candidate.is_file():
                ctx.voiceover_path = candidate
                try:
                    ctx.voiceover_duration = self._require_engine().probe(candidate).duration_s
                except MahiError:
                    ctx.voiceover_duration = 0.0
        elif index == 7:
            ctx.captions = output
        elif index == 8:
            ctx.video = output
        elif index == 9:
            ctx.seo = output
        elif index == 10:
            ctx.quality = output

    def _remember(self, ctx: _Context, index: int, output: dict[str, Any]) -> None:
        if index == 3:
            ctx.scenes = list(output.get("scenes") or [])
        elif index == 4:
            ctx.descriptions = {
                int(item["scene_index"]): str(item.get("description", ""))
                for item in output.get("required_assets") or []
                if item.get("scene_index")
            }
        elif index == 5:
            ctx.attribution = Path(output["attribution"]) if output.get("attribution") else None
        elif index == 6:
            ctx.voiceover = output
        elif index == 7:
            ctx.captions = output
        elif index == 8:
            ctx.video = output
        elif index == 9:
            ctx.seo = output
        elif index == 10:
            ctx.quality = output

    # ----------------------------------------------------------------- steps
    def _step_plan(self, ctx: _Context) -> dict[str, Any]:
        limitations: list[str] = []
        if not self.settings.asset_providers:
            limitations.append("No stock-asset providers are enabled.")
        if not ctx.options.remote_assets:
            limitations.append("Remote stock assets are disabled for this task.")
        if not (self.settings.tts_enabled and ctx.options.voice):
            limitations.append("Voiceover is disabled for this task; the reel will be silent with captions.")
        elif not MultiVoiceTTS.from_settings(self.settings).available:
            limitations.append(
                "Piper TTS is not configured; the reel will be silent with captions."
            )
        if ctx.options.generate_images:
            if self.image_generator is None:
                limitations.append(
                    "AI image generation was requested but no image backend is configured."
                )
            elif not self.image_generator.available:
                limitations.append(
                    "AI image generation was requested but the backend is not ready."
                )
        if find_font(self.settings.font_file) is None:
            limitations.append(
                "No usable font was found; text cards will render without on-screen text."
            )
        plan = {
            "task_id": ctx.task.id,
            "workflow": "factory",
            "steps": [
                {"step": number, "name": name, "role_id": role_id}
                for number, name, role_id in FACTORY_STEPS
            ],
            "options": {**ctx.options.as_dict(), "story": ctx.options.story or ctx.task.command},
            "will_not_do": FACTORY_WILL_NOT_DO,
            "limitations": limitations,
        }
        self.store.save_plan(ctx.task.id, plan)
        ctx.limitations = list(limitations)
        return plan

    def _add_limitation(self, ctx: _Context, text: str) -> None:
        if text not in ctx.limitations:
            ctx.limitations.append(text)
        plan = self.store.get_task(ctx.task.id).plan
        if isinstance(plan, dict):
            plan["limitations"] = list(ctx.limitations)
            self.store.save_plan(ctx.task.id, plan)

    def _step_script(self, ctx: _Context) -> dict[str, Any]:
        story = ctx.options.story or ctx.task.command
        result = self.runner.run(
            "A09",
            {
                "brief": story,
                "angle": story,
                "duration_seconds": float(max(5, ctx.duration_s)),
                "tone": ctx.options.tone,
            },
            task_id=ctx.task.id,
            context="Write a short social video script for the story. Return JSON only.",
            num_predict=768,
        )
        return result.output

    def _step_scenes(self, ctx: _Context) -> dict[str, Any]:
        narration = str(ctx.outputs[2].get("narration") or "")
        result = self.runner.run(
            "A11",
            {"script": narration, "duration_seconds": float(max(5, ctx.duration_s))},
            task_id=ctx.task.id,
            context=(
                "Create one visual scene per beat. Keep every scene filmable with stock "
                "footage or a text card. Write the visual field in English so stock search "
                "works; keep narration and on-screen text in the story language. "
                f"Return at most {ctx.options.max_scenes or self.settings.factory_max_scenes} scenes."
            ),
            num_predict=1200,
        )
        scenes, split_note = normalise_scenes(
            result.output.get("scenes") or [],
            ctx.duration_s,
            ctx.options.max_scenes or self.settings.factory_max_scenes,
            narration,
        )
        if not scenes:
            raise MahiError("The storyboard produced no usable scenes.")
        if split_note:
            self._add_limitation(ctx, split_note)
        if ctx.reference_profile:
            recommendation = ctx.reference_profile.get("recommendations") or {}
            scenes, reference_note = apply_reference_pacing(
                scenes,
                ctx.duration_s,
                ctx.options.max_scenes or self.settings.factory_max_scenes,
                float(recommendation.get("target_shot_s") or 0) or None,
            )
            if reference_note:
                self._add_limitation(ctx, reference_note)
        return {"scenes": scenes}

    def _step_asset_plan(self, ctx: _Context) -> dict[str, Any]:
        library = self.settings.asset_library_dir
        available = (
            [
                path.name
                for path in sorted(library.rglob("*"))
                if path.is_file() and path.suffix.lower() in MEDIA_EXTENSIONS
            ]
            if library and library.is_dir()
            else []
        )
        result = self.runner.run(
            "A12",
            {
                "storyboard": json.dumps({"scenes": ctx.scenes}, ensure_ascii=False),
                "available_assets": available or ["none"],
            },
            task_id=ctx.task.id,
            context=(
                "Describe the exact stock footage or image needed for each scene in English. "
                "Do not invent file names."
            ),
            num_predict=900,
        )
        return result.output

    def _step_assets(self, ctx: _Context) -> dict[str, Any]:
        service = self.asset_service or AssetService(
            self.settings,
            self.guard,
            providers=None if ctx.options.remote_assets else [],
            progress=self._progress,
        )
        selection = service.choose(
            ctx.scenes,
            ctx.descriptions,
            ctx.task_dir,
            max_downloads=self.settings.asset_downloads_per_task,
        )
        assets = list(selection.assets)
        providers_used = set(selection.providers_used)
        cards = selection.cards
        if ctx.options.generate_images and self.image_generator is not None:
            assets, cards = self._generate_images(ctx, assets, cards)
            if any(asset.provider == self.image_generator.name for asset in assets):
                providers_used.add(self.image_generator.name)
            ctx.attribution = service.write_attribution(ctx.task_dir, assets)
        ctx.assets = assets
        ctx.attribution = ctx.attribution or selection.attribution_path
        for limitation in selection.limitations:
            self._add_limitation(ctx, limitation)
        result = AssetSelection(
            assets=tuple(assets),
            limitations=tuple(selection.limitations),
            downloads=selection.downloads,
            cards=cards,
            attribution_path=selection.attribution_path,
            providers_used=tuple(sorted(providers_used)),
        ).as_dict()
        return result

    def _generate_images(
        self, ctx: _Context, assets: list[ChosenAsset], cards: int
    ) -> tuple[list[ChosenAsset], int]:
        assert self.image_generator is not None
        if not self.image_generator.available:
            self._add_limitation(
                ctx,
                "AI image generation was requested, but the local image backend is not ready; "
                "text cards were kept.",
            )
            return assets, cards
        generated_dir = ctx.task_dir / "generated"
        updated: list[ChosenAsset] = []
        for asset in assets:
            if asset.kind != "card":
                updated.append(asset)
                continue
            scene = next(
                (item for item in ctx.scenes if int(item["index"]) == asset.scene_index), {}
            )
            prompt = (
                ctx.descriptions.get(asset.scene_index)
                or str(scene.get("visual") or "")
                or asset.fallback_text
            )
            output = generated_dir / f"scene-{asset.scene_index:02d}.png"
            try:
                image = self.image_generator.generate(
                    prompt,
                    output,
                    seed=1000 + asset.scene_index,
                )
            except MahiError as exc:
                self._add_limitation(
                    ctx,
                    f"AI image generation failed for scene {asset.scene_index}: {exc.message}",
                )
                updated.append(asset)
                continue
            self._progress(f"generated {image.provider} image for scene {asset.scene_index}")
            updated.append(
                ChosenAsset(
                    scene_index=asset.scene_index,
                    kind="image",
                    path=image.path,
                    provider=image.provider,
                    page_url="",
                    author="local AI model",
                    license="generated locally",
                    query=prompt,
                    fallback_text=asset.fallback_text,
                )
            )
            cards = max(0, cards - 1)
        return updated, cards

    def _step_voiceover(self, ctx: _Context) -> dict[str, Any]:
        narration = str(ctx.outputs[2].get("narration") or "")
        enabled = bool(self.settings.tts_enabled and ctx.options.voice)
        tts = MultiVoiceTTS.from_settings(self.settings)
        available = enabled and tts.available

        def executor(_payload: dict[str, Any]) -> dict[str, Any]:
            if not enabled:
                return {
                    "voiceover_script": narration,
                    "tts_status": "not_run",
                    "notes": "Voiceover disabled for this task.",
                }
            if not tts.available:
                return {
                    "voiceover_script": narration,
                    "tts_status": "unavailable",
                    "notes": "Piper TTS is not configured; no audio was generated.",
                }
            target = ctx.task_dir / "voiceover.wav"
            target.unlink(missing_ok=True)
            try:
                path = tts.synthesize(narration, target, language="auto")
            except TtsError as exc:
                return {
                    "voiceover_script": narration,
                    "tts_status": "unavailable",
                    "notes": f"Piper failed: {exc.message}",
                }
            ctx.voiceover_path = path
            return {
                "voiceover_script": narration,
                "tts_status": "generated",
                "notes": f"Piper generated {path.name}.",
            }

        payload = {"narration": narration, "tts_available": available}
        output = self.runner.run_tool("A14", payload, executor, task_id=ctx.task.id).output
        if output.get("tts_status") == "generated" and ctx.voiceover_path:
            try:
                ctx.voiceover_duration = self._require_engine().probe(ctx.voiceover_path).duration_s
            except MahiError:
                ctx.voiceover_duration = 0.0
        else:
            self._add_limitation(
                ctx,
                "No voiceover was generated; the reel is silent and relies on captions.",
            )
        return output

    def _step_captions(self, ctx: _Context) -> dict[str, Any]:
        narration = str(ctx.outputs[2].get("narration") or "")
        scene_duration = sum(float(scene.get("duration_seconds") or 0) for scene in ctx.scenes)
        duration = ctx.voiceover_duration or scene_duration or ctx.duration_s

        recommendation = (ctx.reference_profile or {}).get("recommendations") or {}
        caption_mode = str(recommendation.get("caption_mode") or "kinetic")

        def executor(_payload: dict[str, Any]) -> dict[str, Any]:
            cues = build_cues(narration, duration)
            srt_path = write_srt(cues, self.guard.unique_path(ctx.task_dir / "captions.srt"))
            ass_path = write_ass(
                cues,
                self.guard.unique_path(ctx.task_dir / "captions.ass"),
                get_profile(ctx.options.profile),
                font_file=find_font(self.settings.font_file),
                mode=caption_mode,
            )
            return {
                "srt_path": str(srt_path),
                "ass_path": str(ass_path),
                "caption_mode": caption_mode,
                "cues": [cue.as_dict() for cue in cues],
                "transcription_performed": False,
                "platform_caption": _truncate(narration, 150),
                "hashtags": _hashtags(ctx.options.story + " " + narration),
            }

        payload = {
            "script": narration,
            "duration_seconds": float(max(1.0, duration)),
            "transcription_enabled": False,
            "platform": ctx.options.platform,
        }
        return self.runner.run_tool("A16", payload, executor, task_id=ctx.task.id).output

    def _require_engine(self) -> FFmpegEngine:
        if self.engine is None and self._engine_factory is not None:
            self.engine = self._engine_factory()
        if self.engine is None:
            raise MahiError("Video engine is not configured.")
        return self.engine

    def _step_render(self, ctx: _Context) -> dict[str, Any]:
        engine = self._require_engine()
        profile = get_profile(ctx.options.profile)
        renderer = SceneRenderer(engine, font_file=self.settings.font_file)
        scene_dir = ctx.task_dir / "scenes"
        scene_dir.mkdir(parents=True, exist_ok=True)
        for stale in [
            *scene_dir.glob("scene-*.mp4"),
            ctx.task_dir / "reel-silent.mp4",
            ctx.task_dir / "reel-voiced.mp4",
            ctx.task_dir / "draft.mp4",
            ctx.task_dir / "final.mp4",
        ]:
            stale.unlink(missing_ok=True)
        recommendation = (ctx.reference_profile or {}).get("recommendations") or {}
        transition = str(recommendation.get("transition") or "fade")
        transition_duration = float(recommendation.get("transition_duration_s") or 0.32)
        progress_bar = bool(recommendation.get("progress_bar", True))
        scene_total = sum(float(scene.get("duration_seconds") or 0) for scene in ctx.scenes)
        if ctx.voiceover_path is not None and ctx.voiceover_duration > scene_total + 0.25 and scene_total > 0:
            factor = ctx.voiceover_duration / scene_total
            for scene in ctx.scenes:
                scene["duration_seconds"] = round(
                    float(scene.get("duration_seconds") or 0) * factor, 3
                )
        by_index = {asset.scene_index: asset for asset in ctx.assets}
        first_scene_index = int(ctx.scenes[0]["index"]) if ctx.scenes else 0
        scene_files: list[Path] = []
        scene_info: list[dict[str, Any]] = []
        font_missing = False
        for scene in ctx.scenes:
            index = int(scene["index"])
            asset = by_index.get(index)
            if asset is None:
                asset = ChosenAsset(
                    scene_index=index,
                    kind="card",
                    path=None,
                    provider="generated",
                    page_url="",
                    author="MAHI",
                    license="local text card",
                    query="",
                    fallback_text=str(scene.get("on_screen_text") or scene.get("visual") or ""),
                )
            output = scene_dir / f"scene-{index:02d}.mp4"
            info = renderer.render(
                asset,
                scene,
                output,
                profile,
                text_overlay=not ctx.options.burn_captions or index == first_scene_index,
            )
            if not info["font_used"] and str(scene.get("on_screen_text") or "").strip():
                font_missing = True
            scene_files.append(output)
            scene_info.append(info)

        silent = ctx.task_dir / "reel-silent.mp4"
        renderer.concat(
            scene_files,
            silent,
            profile,
            transition=transition,
            transition_duration=transition_duration,
        )
        base = silent
        if ctx.voiceover_path is not None:
            voiced = ctx.task_dir / "reel-voiced.mp4"
            renderer.add_voiceover(silent, ctx.voiceover_path, voiced)
            base = voiced

        captions = ctx.captions or {}
        srt_path = captions.get("srt_path")
        ass_path = captions.get("ass_path")
        if ctx.options.burn_captions and (ass_path or srt_path):
            draft = ctx.task_dir / "draft.mp4"
            VideoEditor(engine).burn_subtitles(
                base, Path(str(ass_path or srt_path)), draft
            )
        else:
            draft = base

        if progress_bar:
            final = ctx.task_dir / "final.mp4"
            renderer.add_progress_bar(draft, final, profile)
            draft = final

        validation = engine.validate(
            draft,
            profile=profile,
            expect_audio=ctx.voiceover_path is not None,
            min_duration=0.5,
        )
        if font_missing:
            self._add_limitation(
                ctx, "Some on-screen text was skipped because no usable font was found."
            )
        return {
            "output_path": str(draft),
            "validation": validation,
            "scene_files": [str(path) for path in scene_files],
            "scene_info": scene_info,
            "voiceover_used": ctx.voiceover_path is not None,
            "captions_burned": bool(ctx.options.burn_captions and (ass_path or srt_path)),
            "caption_mode": captions.get("caption_mode") or "kinetic",
            "transition": transition,
            "transition_duration_s": transition_duration,
            "progress_bar": progress_bar,
            "font_used": not font_missing,
            "reference_profile": str(ctx.reference_path) if ctx.reference_path else None,
        }

    def _step_seo(self, ctx: _Context) -> dict[str, Any]:
        video = ctx.video or {}
        validation = video.get("validation") or {}
        duration = float(validation.get("duration_seconds") or ctx.duration_s)
        dimensions = f"{validation.get('width', 0)}x{validation.get('height', 0)}"
        try:
            return self.runner.run(
                "A17",
                {
                    "platform": ctx.options.platform,
                    "duration_seconds": max(1.0, duration),
                    "current_dimensions": dimensions,
                },
                task_id=ctx.task.id,
                context="Recommend metadata for this platform. Do not promise reach or views.",
            ).output
        except MahiError as exc:
            self._add_limitation(ctx, f"SEO agent failed; deterministic metadata was used ({exc.message}).")
            return {
                "recommended_aspect_ratio": "9:16" if ctx.options.profile.startswith("vertical") else "1:1",
                "duration_target": f"{duration:.0f}s",
                "title": _truncate(ctx.options.story, 60),
                "description": _truncate(str(ctx.outputs[2].get("narration") or ""), 200),
                "hashtags": _hashtags(ctx.options.story),
                "checklist": ["Watch with sound", "Check captions", "Upload manually"],
            }

    def _step_quality(self, ctx: _Context) -> dict[str, Any]:
        video = ctx.video or {}
        draft = str(video.get("output_path") or "")
        validation = video.get("validation") or {}
        seo = ctx.seo or {}

        def executor(_payload: dict[str, Any]) -> dict[str, Any]:
            issues: list[dict[str, str]] = []
            if not draft:
                issues.append(
                    {"area": "technical", "severity": "blocker", "detail": "No video was rendered."}
                )
            else:
                try:
                    self._require_engine().validate(
                        draft,
                        profile=get_profile(ctx.options.profile),
                        expect_audio=bool(video.get("voiceover_used")),
                        min_duration=0.5,
                    )
                except MahiError as exc:
                    issues.append(
                        {"area": "technical", "severity": "blocker", "detail": exc.message}
                    )
            if not validation.get("has_audio") and video.get("voiceover_used"):
                issues.append(
                    {"area": "technical", "severity": "blocker", "detail": "Voiceover was expected but audio is missing."}
                )
            if not video.get("captions_burned"):
                issues.append(
                    {"area": "technical", "severity": "warning", "detail": "Captions were not burned into the video."}
                )
            cards = sum(1 for asset in ctx.assets if asset.kind == "card")
            if cards:
                issues.append(
                    {"area": "technical", "severity": "info", "detail": f"{cards} scene(s) use generated text cards."}
                )
            downloads = sum(1 for asset in ctx.assets if asset.provider not in {"library", "generated"})
            if downloads:
                issues.append(
                    {
                        "area": "rights",
                        "severity": "warning",
                        "detail": "Stock assets were used. Check attribution.txt and each provider license before publishing.",
                    }
                )
            if not video.get("font_used"):
                issues.append(
                    {"area": "technical", "severity": "warning", "detail": "A font was missing, so some on-screen text was skipped."}
                )
            passed = all(issue["severity"] != "blocker" for issue in issues)
            report = "\n".join(
                [
                    "# Factory QA report",
                    "",
                    f"- Video: {draft or 'none'}",
                    f"- Duration: {validation.get('duration_seconds', 'unknown')}s",
                    f"- Dimensions: {validation.get('width', '?')}x{validation.get('height', '?')}",
                    f"- Audio: {'yes' if validation.get('has_audio') else 'no'}",
                    f"- Captions burned: {'yes' if video.get('captions_burned') else 'no'}",
                    f"- Title: {seo.get('title', '')}",
                    "",
                    "## Issues",
                    *[f"- [{issue['severity']}] {issue['area']}: {issue['detail']}" for issue in issues],
                    "",
                    "Rights note: MAHI does not verify ownership. Confirm every stock asset and",
                    "music track against its license before publishing.",
                ]
            )
            return {"issues": issues, "passed": passed, "report": report}

        payload = {
            "draft_path": draft,
            "metadata": json.dumps(seo, ensure_ascii=False),
            "script": str(ctx.outputs[2].get("narration") or ""),
            "sources": [
                asset.page_url or f"{asset.provider}:{asset.author}"
                for asset in ctx.assets
                if asset.kind != "card"
            ],
        }
        return self.runner.run_tool("A18", payload, executor, task_id=ctx.task.id).output

    def _step_approval(self, ctx: _Context) -> dict[str, Any]:
        def executor(_payload: dict[str, Any]) -> dict[str, Any]:
            self.store.request_approval(ctx.task.id, "publish")
            return {
                "status": "waiting_for_approval",
                "package_contents": [],
                "blocked_reason": "Explicit human approval is required before export.",
                "manual_upload_checklist": [
                    "Watch the reel once with sound and once muted.",
                    "Check captions, stock-asset licenses, and attribution.txt.",
                    f"Run 'mahi task approve {ctx.task.id}' to approve and export.",
                    "Upload the package manually.",
                ],
            }

        payload = {
            "package_dir": str(ctx.task_dir),
            "platform": ctx.options.platform,
            "approval_status": "pending",
        }
        return self.runner.run_tool("A19", payload, executor, task_id=ctx.task.id).output

    def _step_export(self, ctx: _Context) -> dict[str, Any]:
        if not ctx.video:
            raise MahiError("Nothing to export: no video was rendered.")
        if self.packager is None and self._packager_factory is not None:
            self.packager = self._packager_factory()
        if self.packager is None:
            raise MahiError("Export packager is not configured.")
        captions = ctx.captions or {}
        seo = ctx.seo or {}
        extras: dict[str, Path] = {}
        if ctx.attribution and ctx.attribution.is_file():
            extras["attribution.txt"] = ctx.attribution
        result = self.packager.build(
            ctx.task.id,
            video_path=ctx.video["output_path"],
            caption=str(captions.get("platform_caption") or ""),
            hashtags=list(seo.get("hashtags") or captions.get("hashtags") or []),
            title=str(seo.get("title") or ""),
            description=str(seo.get("description") or ""),
            platform=ctx.options.platform,
            srt_path=captions.get("srt_path"),
            qa_report=str((ctx.quality or {}).get("report") or ""),
            extras=extras,
            metadata_extra={
                "factory": {
                    "story": ctx.options.story,
                    "scenes": len(ctx.scenes),
                    "voiceover": ctx.voiceover_path is not None,
                    "assets": [asset.as_dict() for asset in ctx.assets],
                    "editing": {
                        "caption_mode": (ctx.video or {}).get("caption_mode"),
                        "transition": (ctx.video or {}).get("transition"),
                        "progress_bar": (ctx.video or {}).get("progress_bar"),
                    },
                    "reference_profile": str(ctx.reference_path) if ctx.reference_path else None,
                }
            },
        )
        return {
            "package_dir": str(result.package_dir),
            "files": list(result.files),
            "approval_status": result.approval_status,
            "video": ctx.video["output_path"],
        }

    # --------------------------------------------------------------- result
    def _build_result(self, ctx: _Context, status: str) -> dict[str, Any]:
        artifacts: dict[str, Any] = {}
        if ctx.video:
            artifacts["video"] = ctx.video.get("output_path")
            artifacts["video_validation"] = ctx.video.get("validation")
        if ctx.captions and ctx.captions.get("srt_path"):
            artifacts["subtitles"] = ctx.captions["srt_path"]
        if ctx.captions and ctx.captions.get("ass_path"):
            artifacts["kinetic_captions"] = ctx.captions["ass_path"]
        if ctx.reference_path and ctx.reference_path.is_file():
            artifacts["reference_profile"] = str(ctx.reference_path)
        if ctx.attribution and ctx.attribution.is_file():
            artifacts["attribution"] = str(ctx.attribution)
        package = ctx.outputs.get(12) or {}
        if package.get("package_dir"):
            artifacts["package_dir"] = package["package_dir"]
            artifacts["package_files"] = package.get("files") or []
        limitations = list(ctx.limitations)
        if status != "completed":
            limitations.append("Content has not been approved or published.")
        video = ctx.video or {}
        cards = sum(1 for asset in ctx.assets if asset.kind == "card")
        production_ready = bool(
            video.get("output_path")
            and ctx.voiceover_path is not None
            and cards == 0
            and (ctx.quality or {}).get("passed")
        )
        return {
            "workflow": "factory",
            "status": status,
            "story": ctx.options.story or ctx.task.command,
            "duration_seconds": video.get("validation", {}).get("duration_seconds"),
            "scene_count": len(ctx.scenes),
            "voiceover": ctx.voiceover_path is not None,
            "captions_burned": bool(video.get("captions_burned")),
            "assets": [asset.as_dict() for asset in ctx.assets],
            "artifacts": artifacts,
            "seo": ctx.seo or {},
            "quality": ctx.quality or {},
            "editing": {
                "caption_mode": video.get("caption_mode"),
                "transition": video.get("transition"),
                "transition_duration_s": video.get("transition_duration_s"),
                "progress_bar": video.get("progress_bar"),
                "reference_profile": video.get("reference_profile"),
                "fallback_cards": cards,
            },
            "production_ready": production_ready,
            "limitations": limitations,
        }

    def _write_report(self, ctx: _Context, status: str, error: str | None = None) -> Path:
        steps = self.store.steps(ctx.task.id)
        lines = [
            f"# MAHI factory report — {ctx.task.id}",
            "",
            f"- Story: {ctx.options.story or ctx.task.command}",
            f"- Status: {status}",
            f"- Target duration: {ctx.duration_s:.0f}s",
            f"- Scenes: {len(ctx.scenes)}",
            f"- Voiceover: {'yes' if ctx.voiceover_path else 'no'}",
            f"- Reference profile: {ctx.reference_path.name if ctx.reference_path else 'none'}",
            f"- Model: {self.runner.llm.model}",
        ]
        if error:
            lines.append(f"- Error: {error}")
        lines += [
            "",
            "## Steps",
            "",
            "| # | Step | Role | Status |",
            "|---|------|------|--------|",
        ]
        for step in steps:
            lines.append(
                f"| {step['step_index']} | {step['name']} | {step['role_id'] or '-'} | {step['status']} |"
            )
        if ctx.assets:
            lines += [
                "",
                "## Assets",
                "",
                "| Scene | Kind | Provider | Author | License |",
                "|-------|------|----------|--------|---------|",
            ]
            for asset in ctx.assets:
                lines.append(
                    f"| {asset.scene_index} | {asset.kind} | {asset.provider} | "
                    f"{asset.author or '-'} | {asset.license or '-'} |"
                )
        if ctx.seo:
            lines += [
                "",
                "## Suggested metadata",
                "",
                f"- Title: {ctx.seo.get('title', '')}",
                f"- Description: {ctx.seo.get('description', '')}",
                f"- Hashtags: {' '.join(ctx.seo.get('hashtags') or [])}",
            ]
        result = self._build_result(ctx, status)
        artifacts = result.get("artifacts") or {}
        if artifacts:
            lines += ["", "## Artifacts", ""]
            for key, value in artifacts.items():
                if key == "video_validation":
                    continue
                lines.append(f"- {key}: {value}")
        if ctx.limitations:
            lines += ["", "## Limitations", ""]
            for item in ctx.limitations:
                lines.append(f"- {item}")
        lines += [
            "",
            "## Truthfulness note",
            "",
            "MAHI only reports what actually ran. Text cards are generated locally. Stock",
            "assets are recorded in attribution.txt. No voiceover, transcription, research,",
            "or publishing happened unless this report and the task steps say so.",
        ]
        path = ctx.task_dir / "report.md"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def _finalise(self, ctx: _Context, failed: bool = False, error: str | None = None) -> PipelineOutcome:
        status = "failed" if failed else "completed"
        result = self._build_result(ctx, status)
        self.store.save_result(ctx.task.id, result)
        if not failed:
            self.store.set_status(ctx.task.id, TaskStatus.COMPLETED)
            self.store.add_event(ctx.task.id, "info", "factory_completed")
        report = self._write_report(ctx, status, error)
        task = self.store.get_task(ctx.task.id)
        return PipelineOutcome(
            task=task,
            status=status,
            paused=False,
            outputs=ctx.outputs,
            result=result,
            report_path=report,
        )

    def _pause_for_approval(self, ctx: _Context) -> PipelineOutcome:
        self.store.set_status(ctx.task.id, TaskStatus.WAITING_FOR_APPROVAL)
        task_logger("factory", ctx.task.id).info("waiting for user approval")
        result = self._build_result(ctx, "waiting_for_approval")
        self.store.save_result(ctx.task.id, result)
        report = self._write_report(ctx, "waiting_for_approval")
        return PipelineOutcome(
            task=self.store.get_task(ctx.task.id),
            status="waiting_for_approval",
            paused=True,
            outputs=ctx.outputs,
            result=result,
            report_path=report,
        )
