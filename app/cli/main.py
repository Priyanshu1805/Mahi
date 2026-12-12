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
from app.images.service import build_image_generator
from app.memory.tasks import TaskStatus
from app.reference import ReferenceAnalyzer
from app.scheduler.jobs import Scheduler
from app.security.shell import confirm
from app.setup.service import SetupService
from app.system.hardware import hardware_status
from app.update.service import UpdateInfo, UpdateResult, UpdateService
from app.video.profiles import profile_names
from app.voice.conversation import VoiceConversation
from app.voice.runtime import (
    VoiceCommandRouter,
    VoiceRuntime,
    ensure_windows_startup,
    install_windows_startup,
    remove_windows_startup,
    windows_startup_installed,
)
from app.voice.stt import build_stt
from app.voice.tts import MultiVoiceTTS
from app.workflows.content_pipeline import STEPS, PipelineOptions, PipelineOutcome
from app.workflows.factory_pipeline import (
    FACTORY_STEPS,
    FactoryOptions,
    FactoryPipeline,
)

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
    "reference",
    "dashboard",
    "images",
    "system",
    "browser",
    "publish",
    "gpu",
    "setup",
    "model",
    "check-update",
    "update",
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
    print(f"video profile : {report['video_profile']} ({report['video_codec']})")
    print(f"gpu profile   : {report['gpu_profile']}")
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
            "  mahi setup --yes\n"
            "  mahi voice setup --yes\n"
            "  mahi voice test --seconds 5\n"
            "  mahi model setup --yes\n"
            "  mahi check-update\n"
            "  mahi update --yes\n"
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
    factory.add_argument(
        "--reference",
        default="",
        help="Reference MP4 path or reel URL used for pacing, captions, and transitions.",
    )
    factory.add_argument(
        "--generate-images",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Use the configured local FLUX/SDXL backend for missing scenes.",
    )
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

    reference = sub.add_parser("reference", help="Analyze a reference reel and write a style profile.")
    reference.set_defaults(reference_command=None, json=False)
    reference_sub = reference.add_subparsers(dest="reference_command")
    reference_analyze = reference_sub.add_parser(
        "analyze", help="Analyze an MP4 path or reel URL into reference_profile.json."
    )
    reference_analyze.add_argument("source", help="Local MP4 path or reel URL.")
    reference_analyze.add_argument("--out", default=None, help="Output JSON path.")
    reference_analyze.add_argument("--json", action="store_true")

    setup = sub.add_parser("setup", help="Install dependencies, download local models, and configure MAHI.")
    setup.add_argument("--yes", action="store_true", help="Confirm installs and downloads.")
    setup.add_argument("--dry-run", action="store_true", help="Show planned actions without changing anything.")
    setup.add_argument("--no-deps", action="store_true", help="Skip Python package installation.")
    setup.add_argument("--no-system", action="store_true", help="Skip winget/system installation.")
    setup.add_argument("--no-models", action="store_true", help="Skip voice model downloads.")
    setup.add_argument("--browser", action="store_true", help="Install Playwright and Chromium.")
    setup.add_argument("--images", action="store_true", help="Install optional torch/diffusers packages.")
    setup.add_argument("--pull-ollama", action="store_true", help="Pull the configured Ollama model.")
    setup.add_argument("--no-ollama-model", action="store_true", help="Do not pull the Ollama text model.")
    setup.add_argument("--language", choices=["all", "en", "hi"], default="all")
    setup.add_argument("--json", action="store_true")

    model = sub.add_parser("model", help="Inspect and download local voice models.")
    model.set_defaults(model_command=None, json=False, dry_run=False)
    model_sub = model.add_subparsers(dest="model_command")
    model_setup = model_sub.add_parser("setup", help="Download and configure local voice models.")
    model_setup.add_argument("--yes", action="store_true")
    model_setup.add_argument("--dry-run", action="store_true")
    model_setup.add_argument("--language", choices=["all", "en", "hi"], default="all")
    model_setup.add_argument("--stt", choices=["all", "vosk", "whisper", "piper"], default="all")
    model_setup.add_argument("--json", action="store_true")
    model_list = model_sub.add_parser("list", help="List pinned model downloads.")
    model_list.add_argument("--json", action="store_true")

    check_update = sub.add_parser(
        "check-update", help="Check the configured Git remote for a newer MAHI commit."
    )
    check_update.add_argument("--json", action="store_true")

    update = sub.add_parser(
        "update", help="Back up MAHI, fast-forward from Git, and upgrade dependencies."
    )
    update.add_argument("--yes", action="store_true", help="Confirm the update.")
    update.add_argument("--force", action="store_true", help="Allow updating over local changes.")
    update.add_argument("--no-deps", action="store_true", help="Skip pip dependency upgrades.")
    update.add_argument("--json", action="store_true")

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

    memory = sub.add_parser("memory", help="Show notes, events, and long-term memory.")
    memory.set_defaults(memory_command=None, task=None, limit=20, json=False)
    memory_sub = memory.add_subparsers(dest="memory_command")
    memory_show = memory_sub.add_parser("show", help="Show notes and events.")
    memory_show.add_argument("--task")
    memory_show.add_argument("--limit", type=int, default=20)
    memory_show.add_argument("--json", action="store_true")
    memory_remember = memory_sub.add_parser("remember", help="Save a durable fact or preference.")
    memory_remember.add_argument("text", nargs="+")
    memory_remember.add_argument("--kind", default="fact")
    memory_remember.add_argument("--tag", action="append", default=[])
    memory_remember.add_argument("--json", action="store_true")
    memory_recall = memory_sub.add_parser("recall", help="Search long-term memory.")
    memory_recall.add_argument("query", nargs="+")
    memory_recall.add_argument("--limit", type=int, default=5)
    memory_recall.add_argument("--json", action="store_true")
    memory_list = memory_sub.add_parser("list", help="List long-term memory.")
    memory_list.add_argument("--limit", type=int, default=50)
    memory_list.add_argument("--json", action="store_true")
    memory_forget = memory_sub.add_parser("forget", help="Delete one memory by id.")
    memory_forget.add_argument("memory_id", type=int)

    logs = sub.add_parser("logs", help="Show the tail of the MAHI log.")
    logs.add_argument("--lines", type=int, default=50)

    schedule = sub.add_parser("schedule", help="Manage local scheduled tasks.")
    schedule.set_defaults(schedule_command=None)
    schedule_sub = schedule.add_subparsers(dest="schedule_command")
    schedule_add = schedule_sub.add_parser("add", help="Add a job.")
    schedule_add.add_argument("name")
    schedule_add.add_argument("--command", dest="job_command", help="Task request to run.")
    schedule_add.add_argument(
        "--publish", metavar="TASK_ID", help="Publish an approved completed task instead."
    )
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

    voice = sub.add_parser("voice", help="Wake words, listening, STT, and TTS.")
    voice.set_defaults(voice_command=None, json=False)
    voice_sub = voice.add_subparsers(dest="voice_command")
    voice_status = voice_sub.add_parser("status", help="Report voice readiness honestly.")
    voice_status.add_argument("--json", action="store_true")
    voice_say = voice_sub.add_parser("say", help="Speak text with a local Piper voice.")
    voice_say.add_argument("text", nargs="+")
    voice_say.add_argument("--out")
    voice_say.add_argument("--language", default="auto", choices=["auto", "en", "hi"])
    voice_say.add_argument("--json", action="store_true")
    voice_transcribe = voice_sub.add_parser("transcribe", help="Transcribe a local audio file.")
    voice_transcribe.add_argument("audio")
    voice_transcribe.add_argument("--language", default="auto", choices=["auto", "en", "hi"])
    voice_transcribe.add_argument("--json", action="store_true")
    voice_listen = voice_sub.add_parser("listen", help="Record and listen for a wake word.")
    voice_listen.add_argument("--seconds", type=float, default=None)
    voice_listen.add_argument("--turns", type=int, default=1)
    voice_listen.add_argument(
        "--continuous",
        action="store_true",
        help="Keep listening until Ctrl+C instead of stopping after --turns.",
    )
    voice_listen.add_argument(
        "--require-wake", action=argparse.BooleanOptionalAction, default=True
    )
    voice_listen.add_argument(
        "--keep-audio",
        action="store_true",
        help="Keep recorded WAV files in data/voice after transcription.",
    )
    voice_listen.add_argument("--json", action="store_true")
    voice_setup = voice_sub.add_parser("setup", help="Install voice dependencies and download models.")
    voice_setup.add_argument("--yes", action="store_true")
    voice_setup.add_argument("--dry-run", action="store_true")
    voice_setup.add_argument("--no-deps", action="store_true")
    voice_setup.add_argument("--no-models", action="store_true")
    voice_setup.add_argument("--language", choices=["all", "en", "hi"], default="all")
    voice_setup.add_argument("--test", action="store_true", help="Run a real microphone test after setup.")
    voice_setup.add_argument("--json", action="store_true")
    voice_test = voice_sub.add_parser("test", help="Run a full local voice turn and report every stage.")
    voice_test.add_argument("--seconds", type=float, default=5.0)
    voice_test.add_argument("--language", default="auto", choices=["auto", "en", "hi"])
    voice_test.add_argument("--input", help="Use a WAV file instead of the microphone.")
    voice_test.add_argument("--allow-no-wake", action="store_true")
    voice_test.add_argument("--keep-audio", action="store_true")
    voice_test.add_argument("--json", action="store_true")
    voice_runtime = voice_sub.add_parser(
        "runtime", help="Always-on wake-word runtime; install or remove Windows startup."
    )
    voice_runtime.add_argument("--daemon", action="store_true", help="Run without the status banner.")
    voice_runtime.add_argument("--install-startup", action="store_true")
    voice_runtime.add_argument("--remove-startup", action="store_true")
    voice_runtime.add_argument("--status", action="store_true")
    voice_runtime.add_argument("--no-speak", action="store_true")
    voice_runtime.add_argument("--json", action="store_true")

    images = sub.add_parser("images", help="Local FLUX/SDXL image generation.")
    images.set_defaults(images_command=None, json=False)
    images_sub = images.add_subparsers(dest="images_command")
    images_status = images_sub.add_parser("status", help="Report the image backend.")
    images_status.add_argument("--json", action="store_true")
    images_generate = images_sub.add_parser("generate", help="Generate one image locally.")
    images_generate.add_argument("prompt", nargs="+")
    images_generate.add_argument("--out")
    images_generate.add_argument("--seed", type=int, default=None)
    images_generate.add_argument("--width", type=int, default=None)
    images_generate.add_argument("--height", type=int, default=None)
    images_generate.add_argument("--json", action="store_true")
    images_verify = images_sub.add_parser("verify", help="Generate a small image to verify the local backend.")
    images_verify.add_argument("--prompt", default="A simple test card for MAHI")
    images_verify.add_argument("--out")
    images_verify.add_argument("--json", action="store_true")

    system = sub.add_parser("system", help="Safe Windows app, command, and file automation.")
    system.set_defaults(system_command=None, json=False)
    system_sub = system.add_subparsers(dest="system_command")
    system_status = system_sub.add_parser("status", help="Show allow-lists.")
    system_status.add_argument("--json", action="store_true")
    system_open = system_sub.add_parser("open-app", help="Open an allow-listed app.")
    system_open.add_argument("name")
    system_open.add_argument("--arg", action="append", default=[])
    system_open.add_argument("--yes", action="store_true")
    system_run = system_sub.add_parser("run", help="Run an allow-listed command without a shell.")
    system_run.add_argument("argv", nargs=argparse.REMAINDER)
    system_run.add_argument("--yes", action="store_true")
    system_run.add_argument("--json", action="store_true")
    system_file = system_sub.add_parser("file", help="Copy, move, or delete a file.")
    system_file.add_argument("action", choices=["copy", "move", "delete", "list"])
    system_file.add_argument("source")
    system_file.add_argument("destination", nargs="?")
    system_file.add_argument("--yes", action="store_true")
    system_file.add_argument("--json", action="store_true")

    browser = sub.add_parser("browser", help="Optional Playwright browser automation.")
    browser.set_defaults(browser_command=None, json=False)
    browser_sub = browser.add_subparsers(dest="browser_command")
    browser_status = browser_sub.add_parser("status", help="Report Playwright readiness.")
    browser_status.add_argument("--json", action="store_true")
    browser_shot = browser_sub.add_parser("screenshot", help="Open a URL and save a screenshot.")
    browser_shot.add_argument("url")
    browser_shot.add_argument("--out", required=True)
    browser_shot.add_argument("--headed", action="store_true")
    browser_shot.add_argument("--json", action="store_true")

    publish = sub.add_parser(
        "publish", help="Publish an approved package through a webhook, YouTube, or Instagram."
    )
    publish.add_argument(
        "target",
        nargs="?",
        default="",
        help="Task id, or provider: youtube, instagram, status.",
    )
    publish.add_argument("task_id", nargs="?", default="", help="Task id after a provider.")
    publish.add_argument("--platform", default=None)
    publish.add_argument("--note", default=None)
    publish.add_argument("--public-url", default="", help="Public video URL for Instagram.")
    publish.add_argument("--privacy", choices=["private", "unlisted", "public"], default="")
    publish.add_argument("--authorize", action="store_true", help="Run local OAuth for a provider.")
    publish.add_argument("--status", action="store_true", help="Show provider configuration/status.")
    publish.add_argument("--no-browser", action="store_true")
    publish.add_argument("--yes", action="store_true")
    publish.add_argument("--json", action="store_true")

    gpu = sub.add_parser("gpu", help="Detect the GPU and show the RTX 3050 profile.")
    gpu.set_defaults(gpu_command=None, json=False)
    gpu_sub = gpu.add_subparsers(dest="gpu_command")
    gpu_status = gpu_sub.add_parser("status", help="Show GPU, NVENC, and profile.")
    gpu_status.add_argument("--json", action="store_true")
    gpu_profile = gpu_sub.add_parser("profile", help="Show conservative settings.")
    gpu_profile.add_argument("--json", action="store_true")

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
        if command.startswith("publish:"):
            task_id = command.split(":", 1)[1].strip()
            orchestrator.publish_task(task_id)
            return task_id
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
        if bool(args.job_command) == bool(args.publish):
            raise UsageError("Choose exactly one: --command TEXT or --publish TASK_ID.")
        command = args.job_command or f"publish:{args.publish}"
        job = scheduler.add(
            args.name, command, interval_minutes=args.every, daily_at=args.daily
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
    print(f"images   : {'local AI generation' if options.generate_images else 'off'}", file=stream)
    print(f"reference: {options.reference or 'none'}", file=stream)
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
        generate_images=args.generate_images,
        reference=args.reference,
    )
    FactoryPipeline.validate_options(options)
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


def _handle_reference(args: argparse.Namespace, orchestrator: Orchestrator) -> int:
    if args.reference_command != "analyze":
        raise UsageError("Choose a reference command: analyze.")
    stem = (
        Path(args.source).stem if "://" not in args.source else "reference"
    ).replace(" ", "-")
    output = Path(args.out).expanduser() if args.out else (
        orchestrator.settings.reference_dir / f"{stem}-profile.json"
    )
    analyzer = ReferenceAnalyzer(
        guard=orchestrator.guard,
        download_dir=orchestrator.settings.reference_dir,
        timeout_s=orchestrator.settings.reference_timeout_s,
        scene_threshold=orchestrator.settings.reference_scene_threshold,
        caption_threshold=orchestrator.settings.reference_caption_threshold,
    )
    profile = analyzer.analyze(args.source, output)
    if args.json:
        _print_json(profile)
    else:
        pacing = profile["pacing"]
        hook = profile["hook"]
        transitions = profile["transitions"]
        print(f"Reference profile: {output}")
        print(f"Duration : {profile['source']['duration_s']}s")
        print(f"Shots    : {pacing['shot_count']} (median {pacing['median_shot_s']}s, {pacing['rhythm']})")
        print(f"Captions : {profile['caption_timing']['change_count']} changes")
        print(f"Hook     : {hook['style']} ({hook['confidence']:.2f})")
        print(f"Cuts     : {transitions['style']} ({transitions['hard_cut_count']} hard)")
        print(f"Motion   : {profile['camera_motion']['label']}")
        print(f"Next     : mahi factory \"...\" --reference {args.source}")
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



def _languages(value: str) -> tuple[str, ...]:
    return ("en", "hi") if value == "all" else (value,)


def _setup_progress(enabled: bool):
    def report(message: str, fraction: float | None = None) -> None:
        if not enabled:
            return
        suffix = f" ({fraction * 100:.0f}%)" if fraction is not None else ""
        print(f"  {message}{suffix}")

    return report


def _print_setup_report(report: dict[str, Any]) -> None:
    print("MAHI setup")
    print("=" * 60)
    for step in report.get("steps", []):
        print(f"[{step['status']:<10}] {step['action']}: {step['detail']}")
    for error in report.get("errors", []):
        print(f"[error] {error}")
    status = report.get("status", {})
    print("=" * 60)
    for check in status.get("checks", []):
        print(f"[{check['status']:<4}] {check['label']}: {check['detail']}")
        if check.get("hint"):
            print(f"       hint: {check['hint']}")
    print("Result:", "ready" if report.get("ok") else "action required")


def _print_update_info(info: UpdateInfo) -> None:
    print("MAHI update check")
    print("=" * 60)
    print(f"repository : {info.repository}")
    print(f"remote     : {info.remote}/{info.branch}")
    if info.remote_url:
        print(f"url        : {info.remote_url}")
    if info.current_branch:
        print(f"branch     : {info.current_branch}")
    if info.local_commit:
        print(f"local      : {info.local_commit_short}  version {info.local_version or 'unknown'}")
    if info.remote_commit:
        print(f"remote     : {info.remote_commit_short}  version {info.remote_version or 'unknown'}")
    if info.error:
        print(f"status     : error - {info.error}")
        if info.hint:
            print(f"hint       : {info.hint}")
        return
    if info.update_available:
        print(f"status     : update available ({info.behind} commit(s) behind)")
    else:
        print("status     : up to date")
    print(f"dirty tree : {'yes' if info.dirty else 'no'}")
    print(f"backups    : {info.backup_dir}")
    if info.hint:
        print(f"hint       : {info.hint}")
    if info.update_available:
        print("run        : mahi update")


def _handle_check_update(args: argparse.Namespace, orchestrator: Orchestrator) -> int:
    info = UpdateService(orchestrator.settings).check()
    if args.json:
        _print_json(info.as_dict())
    else:
        _print_update_info(info)
    return 1 if info.error else 0


def _print_update_result(result: UpdateResult) -> None:
    print("MAHI update")
    print("=" * 60)
    print(f"status     : {result.status}")
    if result.old_commit:
        print(f"before     : {result.old_commit_short}  version {result.old_version or 'unknown'}")
    if result.new_commit:
        print(f"after      : {result.new_commit_short}  version {result.new_version or 'unknown'}")
    if result.backup:
        print(f"backup     : {result.backup}")
    for step in result.dependencies:
        print(f"deps       : [{step.status}] {' '.join(step.command)}")
        if step.detail:
            print(f"             {step.detail}")
    for error in result.errors:
        print(f"ERROR      : {error}")
    if result.status == "up_to_date":
        print("MAHI is already up to date.")
    elif result.restart_required:
        print("Restart MAHI (and reopen PowerShell) to use the updated code.")


def _handle_update(args: argparse.Namespace, orchestrator: Orchestrator) -> int:
    service = UpdateService(orchestrator.settings)
    if not args.yes:
        _confirm(
            "Back up MAHI, fast-forward from Git, and upgrade dependencies now?",
            False,
        )
    result = service.update(
        yes=True,
        force=args.force,
        upgrade_dependencies=not args.no_deps,
    )
    if args.json:
        _print_json(result.as_dict())
    else:
        _print_update_result(result)
    return 0 if result.ok else 1


def _handle_setup(args: argparse.Namespace, orchestrator: Orchestrator) -> int:
    service = SetupService(
        orchestrator.settings,
        dry_run=args.dry_run,
        progress=_setup_progress(not args.json),
    )
    languages = _languages(args.language)
    plan = service.plan(languages=languages)
    if not args.json:
        print(
            f"Setup plan: {plan['count']} voice model file(s), about {plan['approx_mb']} MB, "
            "plus optional Python packages and Windows tools."
        )
    if not args.yes and not args.dry_run:
        _confirm("Install dependencies and download the local setup files now?", False)
    report = service.run_full(
        yes=True,
        dependencies=not args.no_deps,
        system=not args.no_system,
        models=not args.no_models,
        browser=args.browser,
        images=args.images,
        pull_ollama=not args.no_ollama_model,
        languages=languages,
    )
    orchestrator.reload_settings()
    if args.json:
        _print_json(report)
    else:
        _print_setup_report(report)
    return 0 if report["ok"] else 1


def _handle_model(args: argparse.Namespace, orchestrator: Orchestrator) -> int:
    service = SetupService(orchestrator.settings, dry_run=args.dry_run)
    if args.model_command == "list":
        plan = service.plan()
        if args.json:
            _print_json(plan)
        else:
            for item in plan["items"]:
                print(f"{item['id']:<20} {item['language']:<4} ~{item['approx_mb']:>4} MB  {item['label']}")
            print(f"Total: {plan['count']} file(s), about {plan['approx_mb']} MB")
        return 0
    if args.model_command == "setup":
        languages = _languages(args.language)
        groups = (
            ("vosk", "whisper", "piper")
            if args.stt == "all"
            else (args.stt,)
        )
        plan = service.plan(languages=languages, groups=groups)
        if not args.json:
            print(
                f"Model plan: {plan['count']} file(s), about {plan['approx_mb']} MB. "
                "All downloads are local, free, and checksum/size checked."
            )
        if not args.yes and not args.dry_run:
            _confirm(f"Download {plan['count']} model file(s), about {plan['approx_mb']} MB?", False)
        results = service.download_models(
            languages=languages,
            groups=groups,
            yes=True,
        )
        orchestrator.reload_settings()
        if args.json:
            _print_json([result.as_dict() for result in results])
        else:
            for result in results:
                print(f"[{result.status}] {result.item_id}: {result.path}")
            print("Voice configuration updated automatically.")
        return 0
    raise UsageError("Choose a model command: setup, list.")


def _handle_voice(args: argparse.Namespace, orchestrator: Orchestrator) -> int:
    command = args.voice_command or "status"
    if command == "status":
        payload = {
            "environment": {
                "python": sys.executable,
                "root": str(orchestrator.settings.root),
                "config": str(orchestrator.settings.config_file),
            },
            "stt": orchestrator.stt.status(),
            "listener": orchestrator.listener.status(),
            "tts": MultiVoiceTTS.from_settings(orchestrator.settings).status(),
            "wake_words": list(orchestrator.settings.wake_words),
        }
        if args.json:
            _print_json(payload)
        else:
            print("MAHI voice")
            print("=" * 60)
            print(f"python     : {payload['environment']['python']}")
            print(f"root       : {payload['environment']['root']}")
            print(f"config     : {payload['environment']['config']}")
            print(f"wake words : {', '.join(payload['wake_words'])}")
            print(f"stt        : {payload['stt'].get('backend')} (available={payload['stt'].get('available')})")
            print(f"listener   : available={payload['listener'].get('available')}")
            audio = payload["listener"].get("audio", {})
            print(f"microphone : {audio.get('detail') or audio.get('backend') or 'not available'}")
            tts = payload["tts"]
            print(
                f"tts        : {tts.get('backend') or tts.get('mode') or 'not configured'}"
                f" ({', '.join(tts.get('languages') or []) or 'no voices'})"
            )
            print("=" * 60)
            print("Voice is optional. Text commands work without a microphone.")
            if audio.get("hint"):
                print(f"Microphone hint: {audio['hint']}")
            if payload["tts"].get("hint"):
                print(f"TTS hint: {payload['tts']['hint']}")
        return 0
    if command == "say":
        text = " ".join(args.text).strip()
        out = orchestrator.guard.resolve(
            args.out or orchestrator.settings.output_dir / "voiceover.wav"
        )
        tts = MultiVoiceTTS.from_settings(orchestrator.settings)
        path = tts.synthesize(text, out, language=args.language)
        if args.json:
            _print_json(
                {
                    "path": str(path),
                    "language": args.language,
                    "tts_backend": tts.backend,
                }
            )
        else:
            print(f"Voiceover: {path}")
            print(f"TTS backend: {tts.backend}")
        return 0
    if command == "transcribe":
        audio = orchestrator.guard.resolve_input(args.audio)
        stt = build_stt(orchestrator.settings)
        if audio.suffix.lower() != ".wav" or stt.name == "vosk":
            engine = orchestrator.build_engine()
            converted = orchestrator.settings.data_dir / "stt-input.wav"
            from app.voice.listener import convert_to_wav

            audio = convert_to_wav(engine.tools.ffmpeg, audio, converted)
        result = stt.transcribe(audio, args.language)
        if args.json:
            _print_json(result.as_dict())
        else:
            print(f"[{result.language}/{result.backend}] {result.text}")
        return 0
    if command == "setup":
        service = SetupService(
            orchestrator.settings,
            dry_run=args.dry_run,
            progress=_setup_progress(not args.json),
        )
        languages = _languages(args.language)
        plan = service.plan(languages=languages)
        if not args.json:
            print(
                f"Voice setup plan: {plan['count']} model file(s), about {plan['approx_mb']} MB, "
                "plus vosk, sounddevice, and piper-tts packages."
            )
        if not args.yes and not args.dry_run:
            _confirm("Install voice dependencies and download the local voice models now?", False)
        report = service.run_voice_setup(
            yes=True,
            dependencies=not args.no_deps,
            models=not args.no_models,
            languages=languages,
            test=args.test,
        )
        orchestrator.reload_settings()
        if args.json:
            _print_json(report)
        else:
            _print_setup_report(report)
            if args.test and not args.dry_run:
                print("Running the real microphone test...")
                conversation = VoiceConversation(
                    orchestrator, progress=lambda message: print(f"  {message}")
                )
                turn = conversation.from_microphone(seconds=5.0)
                print(f"Transcript: {turn.transcript.get('text')}")
                print(f"Response : {turn.response}")
                print(f"Audio    : {turn.response_audio}")
        return 0 if report["ok"] else 1
    if command == "test":
        conversation = VoiceConversation(
            orchestrator,
            progress=_setup_progress(not args.json),
        )
        if args.input:
            audio = orchestrator.guard.resolve_input(args.input)
            turn = conversation.from_audio(
                audio,
                language=args.language,
                require_wake=not args.allow_no_wake,
                speak=True,
            )
        else:
            turn = conversation.from_microphone(
                seconds=args.seconds,
                language=args.language,
                require_wake=not args.allow_no_wake,
                speak=True,
                keep_audio=args.keep_audio,
            )
        payload = turn.as_dict()
        if args.json:
            _print_json(payload)
        else:
            print("MAHI voice test")
            print("=" * 60)
            for step in payload["steps"]:
                print(f"[{step['status']:<7}] {step['step']}: {step['detail']}")
            print("=" * 60)
            print(f"Transcript: {payload['transcript']['text']}")
            print(f"Wake word : {payload['wake']['word'] if payload['wake'] else '-'}")
            print(f"Command   : {payload['command']}")
            print(f"Intent    : {payload['intent']}")
            print(f"Response  : {payload['response']}")
            print(f"Audio     : {payload['response_audio']}")
            print("Result    : passed")
        return 0
    if command == "listen":
        if args.seconds is not None:
            orchestrator.listener.seconds = max(0.2, float(args.seconds))
        if args.keep_audio:
            orchestrator.listener.keep_audio = True
        results = orchestrator.listener.run(
            output_dir=orchestrator.settings.data_dir / "voice",
            max_turns=None if args.continuous else max(1, args.turns),
            require_wake=args.require_wake,
        )
        payload = [result.as_dict() for result in results]
        if args.json:
            _print_json(payload)
        elif not payload:
            print("No wake word detected.")
        else:
            for row in payload:
                print(f"wake={row['wake']['word'] if row['wake'] else '-'} command={row['command']!r}")
        return 0
    if command == "runtime":
        if args.install_startup:
            command_text = install_windows_startup()
            payload = {"installed": True, "command": command_text}
            if args.json:
                _print_json(payload)
            else:
                print(f"Installed Windows startup: {command_text}")
            return 0
        if args.remove_startup:
            remove_windows_startup()
            payload = {"installed": windows_startup_installed()}
            if args.json:
                _print_json(payload)
            else:
                print("Removed Windows startup entry.")
            return 0
        router = VoiceCommandRouter(orchestrator, speak=not args.no_speak)
        runtime = VoiceRuntime(orchestrator, router=router)
        if args.status:
            payload = runtime.status()
            if args.json:
                _print_json(payload)
            else:
                print("MAHI voice runtime")
                print("=" * 60)
                print(f"running          : {payload['running']}")
                print(f"state            : {payload.get('state', 'stopped')}")
                print(f"pid              : {payload.get('pid') or '-'}")
                print(f"wake words       : {', '.join(payload['wake_words'])}")
                print(f"listener ready   : {payload['listener'].get('available')}")
                print(f"startup installed: {payload['startup_installed']}")
            return 0 if payload["listener"].get("available") else 1
        if not args.daemon:
            print("MAHI always-on voice runtime. Say 'Hey MAHI', 'MAHI', or 'FRIDAY'.")
            print("Press Ctrl+C to stop.")
        try:
            runtime.run_forever()
        except KeyboardInterrupt:
            runtime.stop()
            print("\nVoice runtime stopped.")
        return 0
    raise UsageError("Choose a voice command: status, setup, test, say, transcribe, listen, runtime.")


def _handle_images(args: argparse.Namespace, orchestrator: Orchestrator) -> int:
    generator = build_image_generator(orchestrator.settings)
    if args.images_command == "status":
        payload = generator.status() if generator else {
            "backend": "disabled",
            "available": False,
            "hint": "Set images.enabled=true in config/config.toml.",
        }
        if args.json:
            _print_json(payload)
        else:
            print(f"Image backend: {payload.get('backend')} (available={payload.get('available')})")
            if payload.get("hint"):
                print(f"Hint: {payload['hint']}")
        return 0
    if args.images_command == "verify":
        if generator is None:
            raise UsageError(
                "Image generation is disabled.",
                hint="Set images.enabled=true and configure ComfyUI or diffusers.",
            )
        out = orchestrator.guard.unique_path(
            orchestrator.guard.resolve(
                args.out or orchestrator.settings.output_dir / "image-verify.png"
            )
        )
        image = generator.generate(args.prompt, out, width=512, height=512, seed=1234)
        payload = image.as_dict()
        if args.json:
            _print_json(payload)
        else:
            print(f"Image verification passed: {image.path} ({image.provider}/{image.model})")
        return 0
    if args.images_command == "generate":
        if generator is None:
            raise UsageError("Image generation is disabled.", hint="Set images.enabled=true.")
        prompt = " ".join(args.prompt).strip()
        out = orchestrator.guard.resolve(
            args.out or orchestrator.settings.output_dir / "generated.png"
        )
        image = generator.generate(
            prompt,
            out,
            width=args.width,
            height=args.height,
            seed=args.seed,
        )
        if args.json:
            _print_json(image.as_dict())
        else:
            print(f"Image: {image.path} ({image.provider}/{image.model})")
        return 0
    raise UsageError("Choose an images command: status, verify, generate.")


def _handle_system(args: argparse.Namespace, orchestrator: Orchestrator) -> int:
    automation = orchestrator.automation
    command = args.system_command or "status"
    if command == "status":
        payload = automation.status()
        if args.json:
            _print_json(payload)
        else:
            print(f"Platform: {payload['platform']}")
            print(f"Apps    : {', '.join(payload['allowed_apps'])}")
            print(f"Commands: {', '.join(payload['allowed_commands'])}")
            print("Every command and file mutation needs --yes.")
        return 0
    if command == "open-app":
        _confirm(f"Open app: {args.name} {' '.join(args.arg)}", args.yes)
        result = automation.open_app(args.name, arguments=args.arg, confirm=True)
        _print_json(result) if args.json else print(f"Opened {result['app']} (pid {result['pid']}).")
        return 0
    if command == "run":
        argv = [part for part in args.argv if part != "--"]
        if "--yes" in argv:
            argv.remove("--yes")
            args.yes = True
        if "--json" in argv:
            argv.remove("--json")
            args.json = True
        if not argv:
            raise UsageError("Provide a command after 'system run'.")
        _confirm(f"Run: {' '.join(argv)}", args.yes)
        result = automation.run_command(argv, confirm=True)
        if args.json:
            _print_json(result.as_dict())
        else:
            print(result.stdout, end="")
            if result.stderr:
                print(result.stderr, end="", file=sys.stderr)
        return 0 if result.returncode == 0 else 1
    if command == "file":
        if args.action == "list":
            rows = automation.list_dir(args.source)
            _print_json(rows) if args.json else [print(row["path"]) for row in rows]
            return 0
        _confirm(f"{args.action}: {args.source} -> {args.destination or ''}", args.yes)
        if args.action == "copy":
            if not args.destination:
                raise UsageError("Copy needs a destination.")
            path = automation.copy(args.source, args.destination, confirm=True)
        elif args.action == "move":
            if not args.destination:
                raise UsageError("Move needs a destination.")
            path = automation.move(args.source, args.destination, confirm=True)
        else:
            path = automation.delete(args.source, confirm=True)
        _print_json({"path": str(path)}) if args.json else print(path)
        return 0
    raise UsageError("Choose a system command: status, open-app, run, file.")


def _handle_browser(args: argparse.Namespace, orchestrator: Orchestrator) -> int:
    session = orchestrator.browser
    if (args.browser_command or "status") == "status":
        payload = session.status()
        if args.json:
            _print_json(payload)
        else:
            print(f"Browser backend: {payload['backend']} (available={payload['available']})")
            if payload.get("hint"):
                print(f"Hint: {payload['hint']}")
        return 0
    if args.browser_command == "screenshot":
        session.headless = not args.headed
        with session:
            info = session.goto(args.url)
            path = session.screenshot(args.out)
        payload = {**info, "screenshot": str(path)}
        _print_json(payload) if args.json else print(f"Screenshot: {path}")
        return 0
    raise UsageError("Choose a browser command: status, screenshot.")


def _handle_memory(args: argparse.Namespace, orchestrator: Orchestrator) -> int:
    command = args.memory_command
    if command in {None, "show"}:
        payload = {
            "notes": orchestrator.store.notes(task_id=args.task, limit=args.limit),
            "events": orchestrator.store.events(task_id=args.task, limit=args.limit),
            "long_term": [memory.as_dict() for memory in orchestrator.memory.list(limit=args.limit)],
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
            print("Long-term memory:")
            for memory in payload["long_term"]:
                print(f"  #{memory['id']} [{memory['kind']}] {memory['text']}")
        return 0
    if command == "remember":
        memory = orchestrator.memory.remember(
            " ".join(args.text), kind=args.kind, tags=args.tag
        )
        _print_json(memory.as_dict()) if args.json else print(f"Remembered #{memory.id}: {memory.text}")
        return 0
    if command == "recall":
        rows = orchestrator.memory.recall(" ".join(args.query), limit=args.limit)
        if args.json:
            _print_json([memory.as_dict() for memory in rows])
        elif not rows:
            print("No matching long-term memory.")
        else:
            for memory in rows:
                print(f"#{memory.id} [{memory.kind}] {memory.text}")
        return 0
    if command == "list":
        rows = orchestrator.memory.list(limit=args.limit)
        if args.json:
            _print_json([memory.as_dict() for memory in rows])
        else:
            for memory in rows:
                print(f"#{memory.id} [{memory.kind}] {memory.text}")
        return 0
    if command == "forget":
        orchestrator.memory.forget(args.memory_id)
        print(f"Forgot memory #{args.memory_id}.")
        return 0
    raise UsageError("Choose a memory command: show, remember, recall, list, forget.")


def _handle_publish(args: argparse.Namespace, orchestrator: Orchestrator) -> int:
    target = str(args.target or "")
    provider = target if target in {"youtube", "instagram"} else ""
    task_id = str(args.task_id or "") if provider else target
    if target == "status" or args.status and not provider:
        payload = orchestrator.publishing_status()
        if args.json:
            _print_json(payload)
        else:
            for name in ("youtube", "instagram"):
                row = payload[name]
                print(
                    f"{name:10}: configured={row['configured']} authorized={row['authorized']} "
                    f"expired={row['expired']}"
                )
            print(f"public url: {payload['public_base_url'] or 'not set'}")
        return 0
    if provider and args.authorize:
        def show_url(url: str) -> None:
            stream = sys.stderr if args.json else sys.stdout
            print(f"Open this URL to authorize {provider}: {url}", file=stream)

        payload = orchestrator.authorize_publishing(
            provider, open_browser=not args.no_browser, on_url=show_url
        )
        if args.json:
            _print_json(payload)
        else:
            print(f"{provider} authorized.")
        return 0
    if provider:
        if not task_id:
            raise UsageError(f"Publish needs a task id: mahi publish {provider} TASK_ID")
        _confirm(f"Publish task {task_id} to {provider}?", args.yes)
        result = orchestrator.publish_platform(
            task_id,
            provider,
            public_url=args.public_url,
            privacy=args.privacy,
            note=args.note or "",
        )
        if args.json:
            _print_json(result)
        else:
            print(f"Published {task_id} to {provider}: {result.get('url') or result.get('media_id')}")
        return 0
    if not task_id:
        raise UsageError("Choose what to publish: a task id, youtube, instagram, or status.")
    _confirm(f"Publish task {task_id} through the configured webhook?", args.yes)
    result = orchestrator.publish_task(task_id, platform=args.platform, note=args.note)
    if args.json:
        _print_json(result)
    else:
        print(f"Published {result['task_id']} to {result['platform']} via {result['endpoint']}")
    return 0


def _handle_gpu(args: argparse.Namespace, orchestrator: Orchestrator) -> int:
    status = hardware_status()
    payload = status if (args.gpu_command or "status") == "status" else status["profile"]
    if args.json:
        _print_json(payload)
    else:
        gpu = status.get("gpu")
        print(f"GPU  : {gpu['name'] if gpu else 'not detected'}")
        if gpu:
            print(f"VRAM : {gpu['memory_gb']} GB")
        print(f"NVENC: {status['nvenc']}")
        print(f"Video: {status['profile']['video_profile']} / {status['profile']['video_codec']}")
        print(f"Image: {status['profile']['image']}")
    return 0


def _factory_intent(text: str) -> bool:
    lowered = text.lower()
    if re.search(r"\.(mp4|mov|mkv|avi|webm|m4v|mpg|mpeg)\b", lowered):
        return False
    if not re.search(
        r"\b(reel|reels|short|shorts|video|factory)\b|रील|वीडियो|शॉर्ट", lowered
    ):
        return False
    if not re.search(
        r"\b(create|make|generate|banao|banana|story|about|par)\b|बनाओ|बनाना|के बारे में",
        lowered,
    ):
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


def _ensure_voice_startup(orchestrator: Orchestrator, args: argparse.Namespace) -> None:
    if not (
        orchestrator.settings.voice_runtime_enabled
        and orchestrator.settings.voice_runtime_startup
    ):
        return
    if (
        getattr(args, "command", None) == "voice"
        and getattr(args, "voice_command", None) == "runtime"
        and getattr(args, "remove_startup", False)
    ):
        return
    ensure_windows_startup()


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

        orchestrator = _orchestrator(quiet_progress=getattr(args, "json", False))
        _ensure_voice_startup(orchestrator, args)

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

        if args.command == "reference":
            return _handle_reference(args, orchestrator)

        if args.command == "check-update":
            return _handle_check_update(args, orchestrator)

        if args.command == "update":
            return _handle_update(args, orchestrator)

        if args.command == "setup":
            return _handle_setup(args, orchestrator)

        if args.command == "model":
            return _handle_model(args, orchestrator)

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
            return _handle_memory(args, orchestrator)

        if args.command == "voice":
            return _handle_voice(args, orchestrator)

        if args.command == "images":
            return _handle_images(args, orchestrator)

        if args.command == "system":
            return _handle_system(args, orchestrator)

        if args.command == "browser":
            return _handle_browser(args, orchestrator)

        if args.command == "publish":
            return _handle_publish(args, orchestrator)

        if args.command == "gpu":
            return _handle_gpu(args, orchestrator)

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
