"""MAHI command-line interface (PowerShell first)."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import traceback
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from app import __version__
from app.assets.service import AssetService
from app.core.config import Settings
from app.core.errors import ApprovalRequired, MahiError, UsageError
from app.core.logging_setup import setup_logging
from app.core.orchestrator import Orchestrator
from app.memory.tasks import TaskStatus
from app.scheduler.jobs import Scheduler
from app.security.shell import confirm
from app.video.profiles import profile_names
from app.voice.status import check_voice_stack
from app.workflows.content_pipeline import STEPS, PipelineOptions, PipelineOutcome
from app.workflows.factory_pipeline import FACTORY_STEPS, FactoryOptions

MEDIA_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".mpg", ".mpeg"}

COMMANDS = {
    "help",
    "doctor",
    "status",
    "ask",
    "agents",
    "task",
    "tasks",
    "video",
    "memory",
    "logs",
    "schedule",
    "export",
    "analytics",
    "voice",
    "factory",
    "assets",
    "dashboard",
    "version",
}

TASK_SUBCOMMANDS = {"status", "cancel", "approve", "reject", "resume"}


# --------------------------------------------------------------------- output
def _print_json(payload: Any) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


def _print_doctor(report: dict[str, Any]) -> None:
    print("MAHI doctor")
    print("=" * 60)
    for check in report["checks"]:
        marker = {"ok": "[ok]  ", "warn": "[warn]", "fail": "[FAIL]"}[check["status"]]
        print(f"{marker} {check['name']}: {check['detail']}")
        if check["hint"]:
            print(f"       hint: {check['hint']}")
    print("=" * 60)
    print("Result:", "ready" if report["ok"] else "action required")


def _print_status(report: dict[str, Any]) -> None:
    print("MAHI status")
    print("=" * 60)
    print(f"root          : {report['root']}")
    print(f"database      : {report['database']} (schema {report['schema_version']})")
    print(f"model         : {report['model']} @ {report['ollama']}")
    print(f"ffmpeg        : {report['ffmpeg']}")
    print(f"video profile : {report['video_profile']}")
    print(f"low memory    : {report['low_memory']}")
    print(f"agents        : {report['agents']}")
    print("tasks         : " + ", ".join(f"{k}={v}" for k, v in report["task_counts"].items()))
    if report["recent_tasks"]:
        print("recent        :")
        for task in report["recent_tasks"]:
            print(f"  {task['id']}  {task['status']:<20} {task['command'][:60]}")


def _print_task_outcome(outcome: PipelineOutcome) -> None:
    task = outcome.task
    print()
    print(f"Task {task.id}: {task.status.value}")
    print(f"Report: {outcome.report_path}")
    result = outcome.result or {}
    artifacts = result.get("artifacts") or {}
    if artifacts:
        print("Artifacts:")
        for key, value in artifacts.items():
            if key == "video_validation":
                continue
            print(f"  {key}: {value}")
    if outcome.paused:
        print()
        print("Review the draft, then run one of:")
        print(f"  mahi task approve {task.id}")
        print(f"  mahi task reject {task.id} --note \"what to change\"")
    limitations = result.get("limitations") or []
    if limitations:
        print()
        print("Limitations (honest):")
        for item in limitations:
            print(f"  - {item}")


def _print_tasks(tasks: Sequence[Any]) -> None:
    if not tasks:
        print("No tasks yet. Run: mahi task \"Create a reel from input/clip.mp4\"")
        return
    print(f"{'ID':<26} {'STATUS':<22} {'CREATED':<22} COMMAND")
    for task in tasks:
        print(f"{task.id:<26} {task.status.value:<22} {task.created_at:<22} {task.command[:50]}")


def _print_agents(agents: Sequence[Any]) -> None:
    print(f"{'ID':<4} {'GROUP':<12} {'EXEC':<6} NAME")
    for agent in agents:
        print(f"{agent.id:<4} {agent.group:<12} {agent.execution:<6} {agent.name}")


def _print_agent(agent: Any) -> None:
    print(f"{agent.id} — {agent.name}")
    print(f"group      : {agent.group}")
    print(f"purpose    : {agent.purpose}")
    print(f"execution  : {agent.execution}")
    print(f"tools      : {', '.join(agent.allowed_tools)}")
    print(f"timeout    : {agent.timeout_seconds:.0f}s")
    print(f"retry      : {agent.retry.max_attempts} attempt(s), {agent.retry.backoff_seconds}s backoff")
    print(f"version    : {agent.version}")
    print("forbidden  :")
    for item in agent.forbidden_actions:
        print(f"  - {item}")
    print("tests      :")
    for item in agent.tests:
        print(f"  - {item}")
    print("input schema:")
    print(json.dumps(agent.input_schema, indent=2, ensure_ascii=False))
    print("output schema:")
    print(json.dumps(agent.output_schema, indent=2, ensure_ascii=False))


# ---------------------------------------------------------------------- parser
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mahi",
        description="MAHI AI — local-first personal video-production assistant.",
        epilog=(
            "Exit codes: 0 ok, 1 error, 2 usage, 3 missing dependency, "
            "4 approval required, 5 path rejected.\n"
            "Examples:\n"
            "  mahi doctor\n"
            "  mahi ask \"Explain what you can do\"\n"
            "  mahi task \"Create a reel from input/clip.mp4\" --yes\n"
            "  mahi video vertical input/clip.mp4\n"
            "  mahi factory \"30 second reel about AI jobs\"\n"
            "  mahi assets status\n"
            "  mahi \"create a reel from this folder\""
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"MAHI {__version__}")
    sub = parser.add_subparsers(dest="command")

    help_parser = sub.add_parser("help", help="Show this help.")
    help_parser.set_defaults(handler=lambda _args, _p=parser: _p.print_help())

    doctor = sub.add_parser("doctor", help="Check the environment and dependencies.")
    doctor.add_argument("--json", action="store_true", help="Machine-readable output.")

    status = sub.add_parser("status", help="Show configuration, database, and task counts.")
    status.add_argument("--json", action="store_true")

    ask = sub.add_parser("ask", help="Ask the local Ollama model a question.")
    ask.add_argument("question", nargs="+")

    agents = sub.add_parser("agents", help="List or inspect agent role definitions.")
    agents.set_defaults(agents_command=None, group=None, json=False)
    agents_sub = agents.add_subparsers(dest="agents_command")
    agents_list = agents_sub.add_parser("list", help="List all 20 roles.")
    agents_list.add_argument("--group")
    agents_list.add_argument("--json", action="store_true")
    agents_show = agents_sub.add_parser("show", help="Show one role definition.")
    agents_show.add_argument("agent_id")
    agents_show.add_argument("--json", action="store_true")

    task = sub.add_parser("task", help="Create and run a content task.")
    task.add_argument("request", help="What to produce.")
    _add_task_options(task)

    factory = sub.add_parser(
        "factory", help="Story prompt to a complete reel with assets, captions, and render."
    )
    factory.add_argument("story", nargs="+", help="Story or topic for the reel.")
    factory.add_argument("--duration", type=float, default=None, help="Target seconds.")
    factory.add_argument("--tone", default="energetic and clear")
    factory.add_argument("--platform", default="instagram")
    factory.add_argument("--profile", default=None, choices=profile_names())
    factory.add_argument(
        "--voice", action=argparse.BooleanOptionalAction, default=True, help="Use Piper TTS if installed."
    )
    factory.add_argument(
        "--remote",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Allow free stock-asset providers when API keys are set.",
    )
    factory.add_argument(
        "--burn-captions",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Burn captions into the video.",
    )
    factory.add_argument("--max-scenes", type=int, default=None)
    factory.add_argument("--yes", action="store_true", help="Skip the confirmation prompt.")
    factory.add_argument("--json", action="store_true")

    assets = sub.add_parser("assets", help="Inspect the local library and free stock providers.")
    assets.set_defaults(assets_command=None, json=False)
    assets_sub = assets.add_subparsers(dest="assets_command")
    assets_status = assets_sub.add_parser("status", help="Show provider keys, library, and cache.")
    assets_status.add_argument("--json", action="store_true")
    assets_search = assets_sub.add_parser("search", help="Search local and remote assets.")
    assets_search.add_argument("query", nargs="+")
    assets_search.add_argument("--kind", choices=["video", "image"], default="video")
    assets_search.add_argument("--local-only", action="store_true")
    assets_search.add_argument("--limit", type=int, default=10)
    assets_search.add_argument("--json", action="store_true")
    assets_list = assets_sub.add_parser("list", help="List files in the local asset library.")
    assets_list.add_argument("--json", action="store_true")

    dashboard = sub.add_parser("dashboard", help="Open the local browser dashboard.")
    dashboard.add_argument("--host", default="127.0.0.1", help="Bind address (localhost by default).")
    dashboard.add_argument("--port", type=int, default=8765)
    dashboard.add_argument("--open", action="store_true", help="Open the browser automatically.")

    tasks = sub.add_parser("tasks", help="List tasks.")
    tasks.set_defaults(tasks_command=None, limit=20, status=None, json=False)
    tasks_sub = tasks.add_subparsers(dest="tasks_command")
    tasks_list = tasks_sub.add_parser("list", help="List recent tasks.")
    tasks_list.add_argument("--status", choices=[s.value for s in TaskStatus])
    tasks_list.add_argument("--limit", type=int, default=20)
    tasks_list.add_argument("--json", action="store_true")

    video = sub.add_parser("video", help="Inspect and edit video with FFmpeg.")
    video.set_defaults(video_command=None)
    video_sub = video.add_subparsers(dest="video_command")

    probe = video_sub.add_parser("probe", help="Inspect streams and duration.")
    probe.add_argument("path")
    probe.add_argument("--json", action="store_true")

    trim = video_sub.add_parser("trim", help="Cut a clip to a new file.")
    trim.add_argument("path")
    trim.add_argument("--start", default="00:00:00")
    trim.add_argument("--end", default=None)
    trim.add_argument("--out")
    trim.add_argument("--json", action="store_true")

    vertical = video_sub.add_parser("vertical", help="Convert to a vertical/square/landscape profile.")
    vertical.add_argument("path")
    vertical.add_argument("--profile", default=None, choices=profile_names())
    vertical.add_argument("--out")
    vertical.add_argument("--json", action="store_true")

    merge = video_sub.add_parser("merge", help="Concatenate clips with matching dimensions.")
    merge.add_argument("paths", nargs="+")
    merge.add_argument("--out", required=True)
    merge.add_argument("--profile", default=None, choices=profile_names())
    merge.add_argument("--json", action="store_true")

    replace_audio = video_sub.add_parser("replace-audio", help="Replace the audio track.")
    replace_audio.add_argument("video")
    replace_audio.add_argument("audio")
    replace_audio.add_argument("--out")
    replace_audio.add_argument("--json", action="store_true")

    burn = video_sub.add_parser("burn-subs", help="Burn an SRT file into a video.")
    burn.add_argument("video")
    burn.add_argument("srt")
    burn.add_argument("--out")
    burn.add_argument("--json", action="store_true")

    memory = sub.add_parser("memory", help="Show stored notes and audit events.")
    memory.set_defaults(memory_command=None, task=None, limit=20, json=False)
    memory_sub = memory.add_subparsers(dest="memory_command")
    memory_show = memory_sub.add_parser("show", help="Show notes and events.")
    memory_show.add_argument("--task")
    memory_show.add_argument("--limit", type=int, default=20)
    memory_show.add_argument("--json", action="store_true")

    logs = sub.add_parser("logs", help="Show the tail of the MAHI log.")
    logs.add_argument("--lines", type=int, default=50)

    schedule = sub.add_parser("schedule", help="Manage local scheduled tasks.")
    schedule.set_defaults(schedule_command=None)
    schedule_sub = schedule.add_subparsers(dest="schedule_command")
    schedule_add = schedule_sub.add_parser("add", help="Add a job.")
    schedule_add.add_argument("name")
    schedule_add.add_argument("--command", required=True, help="Task request to run.")
    group = schedule_add.add_mutually_exclusive_group(required=True)
    group.add_argument("--every", type=int, metavar="MINUTES")
    group.add_argument("--daily", metavar="HH:MM")
    schedule_list = schedule_sub.add_parser("list", help="List jobs.")
    schedule_list.add_argument("--json", action="store_true")
    schedule_remove = schedule_sub.add_parser("remove", help="Remove a job.")
    schedule_remove.add_argument("name")
    schedule_run = schedule_sub.add_parser("run", help="Run due jobs while the PC is on.")
    schedule_run.add_argument("--poll", type=int, default=30, help="Seconds between checks.")
    schedule_run.add_argument("--once", action="store_true", help="Check once and exit.")

    export = sub.add_parser("export", help="Build a manual-upload package for an approved task.")
    export.add_argument("task_id")
    export.add_argument("--video", required=True)
    export.add_argument("--caption", required=True)
    export.add_argument("--title", default="")
    export.add_argument("--description", default="")
    export.add_argument("--platform", default="manual")
    export.add_argument("--srt")
    export.add_argument("--thumbnail")
    export.add_argument("--hashtag", action="append", default=[])
    export.add_argument("--json", action="store_true")

    analytics = sub.add_parser("analytics", help="Summarise metrics you supply (no invented data).")
    analytics.add_argument("--metrics", required=True, help="Text/CSV file with your metrics.")
    analytics.add_argument("--history", action="append", default=[], help="Previously tried experiment.")
    analytics.add_argument("--task", default=None, help="Optional task ID to link the analysis.")
    analytics.add_argument("--json", action="store_true")

    voice = sub.add_parser("voice", help="Check optional voice components.")
    voice.set_defaults(voice_command=None, json=False)
    voice_sub = voice.add_subparsers(dest="voice_command")
    voice_status = voice_sub.add_parser("status", help="Report voice readiness honestly.")
    voice_status.add_argument("--json", action="store_true")

    return parser


def _add_task_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--footage", help="User-provided video file inside input/.")
    parser.add_argument(
        "--sources", action="append", default=[], help="Text file with source material (repeatable)."
    )
    parser.add_argument("--url", action="append", default=[], help="Source URL label (repeatable).")
    parser.add_argument("--duration", type=float, default=None, help="Target duration in seconds.")
    parser.add_argument("--tone", default="friendly and factual")
    parser.add_argument("--platform", default="instagram")
    parser.add_argument("--brief", default="")
    parser.add_argument("--profile", default=None, choices=profile_names())
    parser.add_argument("--start", default=None)
    parser.add_argument("--end", default=None)
    parser.add_argument("--yes", action="store_true", help="Skip the confirmation prompt.")
    parser.add_argument("--json", action="store_true")


# ------------------------------------------------------------------- handlers
def _confirm(prompt: str, assume_yes: bool) -> None:
    try:
        confirm(prompt, assume_yes=assume_yes)
    except EOFError as exc:
        raise ApprovalRequired(
            "No confirmation could be read (non-interactive session).",
            hint="Re-run with --yes to confirm.",
        ) from exc


def _detect_footage(request: str, settings: Settings, orchestrator: Orchestrator) -> Path | None:
    tokens = re.findall(r'"[^"]+"|\'[^\']+\'|\S+', request)
    for token in tokens:
        candidate = token.strip("\"'")
        if Path(candidate).suffix.lower() in MEDIA_EXTENSIONS:
            try:
                return orchestrator.guard.resolve_input(candidate)
            except MahiError:
                continue
    if settings.input_dir.is_dir():
        files = sorted(
            path for path in settings.input_dir.iterdir() if path.suffix.lower() in MEDIA_EXTENSIONS
        )
        if len(files) == 1:
            return files[0]
    return None


def _read_sources(paths: Sequence[str], orchestrator: Orchestrator) -> list[str]:
    texts: list[str] = []
    for raw in paths:
        path = orchestrator.guard.resolve_input(raw)
        texts.append(path.read_text(encoding="utf-8", errors="replace"))
    return texts


def _task_options(args: argparse.Namespace, orchestrator: Orchestrator) -> PipelineOptions:
    footage = orchestrator.guard.resolve_input(args.footage) if args.footage else None
    return PipelineOptions(
        footage=footage,
        sources=tuple(_read_sources(args.sources, orchestrator)),
        source_urls=tuple(args.url),
        duration_s=args.duration,
        tone=args.tone,
        platform=args.platform,
        brief=args.brief,
        start=args.start,
        end=args.end,
        profile=args.profile or orchestrator.settings.video_profile,
    )


def _show_plan(request: str, options: PipelineOptions, *, file=None) -> None:
    stream = file or sys.stdout
    print("Planned content workflow", file=stream)
    print("=" * 60, file=stream)
    print(f"request : {request}", file=stream)
    print(f"footage : {options.footage or 'none (video rendering will be skipped)'}", file=stream)
    print(f"profile : {options.profile}", file=stream)
    print(f"duration: {options.duration_s or 'auto from footage'}s", file=stream)
    print(f"platform: {options.platform}", file=stream)
    print("steps   :", file=stream)
    for number, name, role in STEPS:
        print(f"  {number:>2}. {name:<16} {role or '-'}", file=stream)
    print("This will run a local model sequentially and may render video with FFmpeg.", file=stream)


def _handle_task(args: argparse.Namespace, orchestrator: Orchestrator, natural: bool) -> int:
    options = _task_options(args, orchestrator)
    if options.footage is None and not args.footage:
        options.footage = _detect_footage(args.request, orchestrator.settings, orchestrator)
    if natural or not args.yes:
        _show_plan(args.request, options, file=sys.stderr if args.json else sys.stdout)
        _confirm("Run this workflow now?", args.yes)
    task = orchestrator.create_task(args.request, footage=options.footage)
    outcome = orchestrator.run_task(task.id, options)
    if args.json:
        _print_json(outcome.as_dict())
    else:
        _print_task_outcome(outcome)
    return 0


def _handle_task_sub(command: str, argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog=f"mahi task {command}")
    parser.add_argument("task_id")
    parser.add_argument("--note", default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    orchestrator = _orchestrator(quiet_progress=args.json)

    if command == "status":
        payload = orchestrator.task_status(args.task_id)
        if args.json:
            _print_json(payload)
        else:
            task = payload["task"]
            print(f"Task {task['id']}: {task['status']}")
            print(f"Command : {task['command']}")
            print(f"Created : {task['created_at']}")
            if task.get("error"):
                print(f"Error   : {task['error']}")
            print("Steps:")
            for step in payload["steps"]:
                print(
                    f"  {step['step_index']:>2}. {step['name']:<16} "
                    f"{step['status']:<10} {step['role_id'] or '-'}"
                )
                if step.get("error"):
                    print(f"      error: {step['error']}")
            approval = payload.get("approval")
            if approval:
                print(f"Approval: {approval['status']} ({approval['kind']})")
            if task["status"] == "waiting_for_approval":
                print(f"\nNext: mahi task approve {task['id']}")
        return 0

    if command == "cancel":
        task = orchestrator.cancel_task(args.task_id)
        print(f"Task {task.id} is now {task.status.value}.")
        return 0

    if command == "approve":
        outcome = orchestrator.approve_task(args.task_id, args.note)
        if args.json:
            _print_json(outcome.as_dict())
        else:
            print(f"Approved. Task {outcome.task.id} is now {outcome.task.status.value}.")
            _print_task_outcome(outcome)
        return 0

    if command == "reject":
        task = orchestrator.reject_task(args.task_id, args.note)
        print(f"Rejected. Task {task.id} is now {task.status.value}.")
        return 0

    if command == "resume":
        outcome = orchestrator.resume_task(args.task_id)
        if args.json:
            _print_json(outcome.as_dict())
        else:
            _print_task_outcome(outcome)
        return 0

    raise UsageError(f"Unknown task subcommand '{command}'.")


def _video_output(orchestrator: Orchestrator, requested: str | None, default_name: str) -> Path:
    if requested:
        candidate = orchestrator.guard.resolve(requested)
    else:
        candidate = orchestrator.settings.output_dir / default_name
    return orchestrator.guard.unique_path(candidate)


def _print_render(result: Any) -> None:
    print(f"Output : {result.output_path}")
    print(f"Ops    : {', '.join(result.operations)}")
    print(
        "Valid  : {width}x{height}, {duration_seconds}s, video={has_video}, audio={has_audio}, "
        "{size_bytes} bytes".format(**result.validation)
    )
    print(f"Source unchanged: {result.source_unchanged}")


def _handle_video(args: argparse.Namespace, orchestrator: Orchestrator) -> int:
    if not args.video_command:
        raise UsageError("Choose a video command: probe, trim, vertical, merge, replace-audio, burn-subs.")
    engine = orchestrator.build_engine()
    editor = None

    def get_editor():
        nonlocal editor
        if editor is None:
            from app.video.editor import VideoEditor

            editor = VideoEditor(engine)
        return editor

    if args.video_command == "probe":
        info = engine.probe(orchestrator.guard.resolve_input(args.path))
        if args.json:
            _print_json(info.as_dict())
        else:
            for key, value in info.as_dict().items():
                print(f"{key:<16}: {value}")
        return 0

    if args.video_command == "trim":
        source = orchestrator.guard.resolve_input(args.path)
        output = _video_output(
            orchestrator, args.out, f"trim-{source.stem}.mp4"
        )
        result = get_editor().trim(source, output, start=args.start, end=args.end)
    elif args.video_command == "vertical":
        source = orchestrator.guard.resolve_input(args.path)
        output = _video_output(orchestrator, args.out, f"vertical-{source.stem}.mp4")
        result = get_editor().to_profile(
            source, output, args.profile or orchestrator.settings.video_profile
        )
    elif args.video_command == "merge":
        sources = [orchestrator.guard.resolve_input(path) for path in args.paths]
        output = _video_output(orchestrator, args.out, "merged.mp4")
        result = get_editor().merge(sources, output, profile_name=args.profile)
    elif args.video_command == "replace-audio":
        video = orchestrator.guard.resolve_input(args.video)
        audio = orchestrator.guard.resolve_input(args.audio)
        output = _video_output(orchestrator, args.out, f"audio-{video.stem}.mp4")
        result = get_editor().replace_audio(video, audio, output)
    elif args.video_command == "burn-subs":
        source = orchestrator.guard.resolve_input(args.video)
        subtitles = orchestrator.guard.resolve_input(args.srt)
        output = _video_output(orchestrator, args.out, f"subtitled-{source.stem}.mp4")
        result = get_editor().burn_subtitles(source, subtitles, output)
    else:
        raise UsageError("Choose a video command: probe, trim, vertical, merge, replace-audio, burn-subs.")

    if args.json:
        _print_json(
            {
                "output_path": str(result.output_path),
                "operations": list(result.operations),
                "validation": result.validation,
                "source_unchanged": result.source_unchanged,
            }
        )
    else:
        _print_render(result)
    return 0


def _scheduled_runner(orchestrator: Orchestrator):
    def run(command: str) -> str:
        options = PipelineOptions(
            footage=_detect_footage(command, orchestrator.settings, orchestrator),
            profile=orchestrator.settings.video_profile,
        )
        task = orchestrator.create_task(command, footage=options.footage)
        orchestrator.run_task(task.id, options)
        return task.id

    return run


def _handle_schedule(args: argparse.Namespace, orchestrator: Orchestrator) -> int:
    scheduler = Scheduler(orchestrator.db, _scheduled_runner(orchestrator))
    if args.schedule_command == "add":
        job = scheduler.add(
            args.name, args.command, interval_minutes=args.every, daily_at=args.daily
        )
        print(f"Added job '{job.name}' (next run {job.next_run_at}).")
        return 0
    if args.schedule_command == "list":
        jobs = scheduler.list()
        if args.json:
            _print_json([job.as_dict() for job in jobs])
        elif not jobs:
            print("No scheduled jobs.")
        else:
            for job in jobs:
                schedule = f"every {job.interval_minutes}m" if job.interval_minutes else f"daily {job.daily_at}"
                print(
                    f"{job.name:<16} {schedule:<14} next={job.next_run_at} "
                    f"last={job.last_status or '-'} task={job.last_task_id or '-'}"
                )
        return 0
    if args.schedule_command == "remove":
        scheduler.remove(args.name)
        print(f"Removed job '{args.name}'.")
        return 0
    if args.schedule_command == "run":
        print("Running due jobs while this window stays open. Press Ctrl+C to stop.")
        if args.once:
            outcomes = scheduler.run_due()
            _print_json(outcomes)
            return 0
        try:
            scheduler.run_forever(
                poll_seconds=args.poll,
                on_tick=lambda outcomes: [
                    print(f"{item['job']}: {item['status']} task={item['task_id']}")
                    for item in outcomes
                ],
            )
        except KeyboardInterrupt:
            print("\nScheduler stopped.")
        return 0
    raise UsageError("Choose a schedule command: add, list, remove, run.")


def _show_factory_plan(
    story: str, options: FactoryOptions, orchestrator: Orchestrator, *, file=None
) -> None:
    stream = file or sys.stdout
    print("Planned factory workflow", file=stream)
    print("=" * 60, file=stream)
    print(f"story    : {story}", file=stream)
    print(f"duration : {options.duration_s or orchestrator.settings.factory_duration_s:.0f}s", file=stream)
    print(f"platform : {options.platform}", file=stream)
    print(f"profile  : {options.profile}", file=stream)
    print(f"voice    : {'on' if options.voice else 'off'}", file=stream)
    print(f"assets   : {'local + remote' if options.remote_assets else 'local only'}", file=stream)
    print("steps    :", file=stream)
    for number, name, role in FACTORY_STEPS:
        print(f"  {number:>2}. {name:<16} {role or '-'}", file=stream)
    print(
        "Rendering happens locally with FFmpeg. The reel pauses for approval before export.",
        file=stream,
    )


def _handle_factory(args: argparse.Namespace, orchestrator: Orchestrator) -> int:
    story = " ".join(args.story).strip()
    if not story:
        raise UsageError("Factory needs a story, e.g. mahi factory \"30 second reel about AI jobs\"")
    options = FactoryOptions(
        story=story,
        duration_s=args.duration,
        tone=args.tone,
        platform=args.platform,
        profile=args.profile or orchestrator.settings.video_profile,
        voice=args.voice,
        remote_assets=args.remote,
        max_scenes=args.max_scenes,
        burn_captions=args.burn_captions,
    )
    if not args.yes:
        _show_factory_plan(story, options, orchestrator, file=sys.stderr if args.json else sys.stdout)
        _confirm("Run this factory workflow now?", args.yes)
    task = orchestrator.create_task(story, workflow="factory")
    outcome = orchestrator.run_task(task.id, options)
    if args.json:
        _print_json(outcome.as_dict())
    else:
        _print_task_outcome(outcome)
    return 0


def _handle_assets(args: argparse.Namespace, orchestrator: Orchestrator) -> int:
    service = AssetService(orchestrator.settings, orchestrator.guard)
    if args.assets_command == "status":
        payload = service.status()
        if args.json:
            _print_json(payload)
        else:
            print("MAHI assets")
            print("=" * 60)
            for row in payload["providers"]:
                marker = "[ok]  " if row["enabled"] else "[off] "
                print(f"{marker} {row['name']}: {row['reason']}")
            print(f"library : {payload['library_dir']} ({payload['library_files']} files)")
            print(f"cache   : {payload['cache_dir']} ({payload['cached_files']} files)")
            print("=" * 60)
            print("Remote providers are optional. MAHI works offline with local files and text cards.")
        return 0
    if args.assets_command == "search":
        query = " ".join(args.query)
        candidates = service.search(
            query, args.kind, remote=not args.local_only, per_page=max(1, args.limit)
        )
        if args.json:
            _print_json([candidate.as_dict() for candidate in candidates[: args.limit]])
        else:
            if not candidates:
                print("No matching assets. Add files to assets/library or configure a provider key.")
            for candidate in candidates[: args.limit]:
                location = candidate.local_path or candidate.download_url
                print(
                    f"{candidate.provider:<9} {candidate.kind:<5} "
                    f"{candidate.width}x{candidate.height}  {candidate.author or '-':<20} {location}"
                )
        return 0
    if args.assets_command == "list":
        library = orchestrator.settings.asset_library_dir
        files = sorted(path for path in library.rglob("*") if path.is_file()) if library else []
        if args.json:
            _print_json([str(path) for path in files])
        elif not files:
            print(f"No files in {library}. Copy images or clips there and rerun.")
        else:
            for path in files:
                print(path)
        return 0
    raise UsageError("Choose an assets command: status, search, list.")


def _factory_intent(text: str) -> bool:
    lowered = text.lower()
    if re.search(r"\.(mp4|mov|mkv|avi|webm|m4v|mpg|mpeg)\b", lowered):
        return False
    if not re.search(r"\b(reel|reels|short|shorts|video|factory)\b", lowered):
        return False
    if not re.search(r"\b(create|make|generate|banao|banana|story|about|par)\b", lowered):
        return False
    settings = Settings.load()
    if settings.input_dir.is_dir():
        clips = [
            path
            for path in settings.input_dir.iterdir()
            if path.suffix.lower() in MEDIA_EXTENSIONS
        ]
        if clips:
            return False
    return True


def _orchestrator(quiet_progress: bool = False) -> Orchestrator:
    settings = Settings.load()
    setup_logging(settings.logs_dir, quiet=False)
    progress = (
        (lambda _message: None)
        if quiet_progress
        else (lambda message: print(f"  {message}"))
    )
    return Orchestrator(settings, progress=progress)


# ----------------------------------------------------------------------- main
def main(argv: Sequence[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    natural = bool(raw) and raw[0] not in COMMANDS and not raw[0].startswith("-")

    if raw and raw[0] == "task" and len(raw) > 1 and raw[1] in TASK_SUBCOMMANDS:
        try:
            return _handle_task_sub(raw[1], raw[2:])
        except MahiError as exc:
            print(f"ERROR: {exc.render()}", file=sys.stderr)
            return exc.exit_code

    if natural:
        raw = ["factory", *raw] if _factory_intent(" ".join(raw)) else ["task", *raw]

    parser = build_parser()
    args = parser.parse_args(raw)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0

    try:
        if args.command == "help":
            parser.print_help()
            return 0
        if args.command == "version":
            print(f"MAHI {__version__}")
            return 0

        if args.command == "voice":
            settings = Settings.load()
            report = check_voice_stack(settings.root)
            if getattr(args, "json", False):
                _print_json(report)
            else:
                print("Voice readiness (optional phase 7)")
                print("=" * 60)
                for component in report["components"]:
                    marker = "[ok]  " if component["available"] else "[missing]"
                    print(f"{marker} {component['name']}: {component['detail']}")
                    if not component["available"]:
                        print(f"          hint: {component['install_hint']}")
                print("=" * 60)
                print(report["note"])
            return 0

        orchestrator = _orchestrator(quiet_progress=getattr(args, "json", False))

        if args.command == "doctor":
            report = orchestrator.doctor()
            if args.json:
                _print_json(report)
            else:
                _print_doctor(report)
            return 0 if report["ok"] else 1

        if args.command == "status":
            report = orchestrator.status()
            if args.json:
                _print_json(report)
            else:
                _print_status(report)
            return 0

        if args.command == "ask":
            print(orchestrator.ask(" ".join(args.question)))
            return 0

        if args.command == "agents":
            if args.agents_command == "show":
                agent = orchestrator.registry.get(args.agent_id)
                if args.json:
                    _print_json(agent.as_dict())
                else:
                    _print_agent(agent)
                return 0
            agents = orchestrator.registry.list(getattr(args, "group", None))
            if getattr(args, "json", False):
                _print_json([agent.as_dict() for agent in agents])
            else:
                _print_agents(agents)
            return 0

        if args.command == "task":
            return _handle_task(args, orchestrator, natural)

        if args.command == "factory":
            return _handle_factory(args, orchestrator)

        if args.command == "assets":
            return _handle_assets(args, orchestrator)

        if args.command == "dashboard":
            from app.ui.dashboard import run_dashboard

            run_dashboard(
                orchestrator, host=args.host, port=args.port, open_browser=args.open
            )
            return 0

        if args.command == "tasks":
            tasks = orchestrator.list_tasks(limit=args.limit, status=args.status)
            if args.json:
                _print_json([task.as_dict() for task in tasks])
            else:
                _print_tasks(tasks)
            return 0

        if args.command == "video":
            return _handle_video(args, orchestrator)

        if args.command == "memory":
            payload = {
                "notes": orchestrator.store.notes(task_id=args.task, limit=args.limit),
                "events": orchestrator.store.events(task_id=args.task, limit=args.limit),
            }
            if args.json:
                _print_json(payload)
            else:
                print("Notes:")
                for note in payload["notes"]:
                    print(f"  [{note['kind']}] {note['content'][:160]}")
                print("Events:")
                for event in payload["events"]:
                    print(f"  {event['created_at']} {event['event']}: {event['detail'] or ''}")
            return 0

        if args.command == "logs":
            path = orchestrator.settings.logs_dir / "mahi.log"
            if not path.is_file():
                print(f"No log file yet at {path}")
                return 0
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            for line in lines[-max(1, args.lines) :]:
                print(line)
            return 0

        if args.command == "schedule":
            return _handle_schedule(args, orchestrator)

        if args.command == "analytics":
            metrics_path = orchestrator.guard.resolve_input(args.metrics)
            metrics_text = metrics_path.read_text(encoding="utf-8", errors="replace")
            analysis = orchestrator.analyze_metrics(
                metrics_text, history=args.history, task_id=args.task
            )
            if args.json:
                _print_json(analysis)
            else:
                print(f"Summary: {analysis.get('summary', '')}")
                print("Insights:")
                for item in analysis.get("insights", []):
                    print(f"  - {item}")
                print("Next experiments:")
                for item in analysis.get("next_experiments", []):
                    print(f"  - {item}")
                print("Data quality notes:")
                for item in analysis.get("data_quality_notes", []):
                    print(f"  - {item}")
            return 0

        if args.command == "export":
            result = orchestrator.export_package(
                args.task_id,
                video_path=args.video,
                caption=args.caption,
                hashtags=args.hashtag,
                title=args.title,
                description=args.description,
                platform=args.platform,
                srt_path=args.srt,
                thumbnail_path=args.thumbnail,
            )
            if args.json:
                _print_json(result)
            else:
                print(f"Package: {result['package_dir']}")
                for name in result["files"]:
                    print(f"  {name}")
                print("Manual upload only. MAHI did not publish anything.")
            return 0

        parser.print_help()
        return 0
    except MahiError as exc:
        print(f"ERROR: {exc.render()}", file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        print("\nStopped by user.", file=sys.stderr)
        return 130
    except Exception as exc:  # noqa: BLE001 - last-resort safety net
        if os.environ.get("MAHI_DEBUG") == "1":
            traceback.print_exc()
        print(f"ERROR: unexpected failure: {exc}", file=sys.stderr)
        print("Run 'mahi doctor' and check logs/mahi.log.", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
