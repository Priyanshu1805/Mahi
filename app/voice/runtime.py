"""Always-on voice assistant runtime and Windows startup registration."""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.errors import DependencyError, MahiError, UsageError
from app.voice.conversation import classify_command
from app.voice.listener import ListenResult
from app.voice.tts import MultiVoiceTTS
from app.workflows.factory_pipeline import FactoryOptions

_OPEN = re.compile(r"\b(open|launch|kholo|खोलो)\b", re.IGNORECASE)
_REMEMBER = re.compile(r"\b(remember|yaad|याद)\b", re.IGNORECASE)
_STOP = re.compile(r"\b(stop|band|बंद|shutdown|exit)\b", re.IGNORECASE)
_STATUS = re.compile(r"\b(status|health|halat|हालत)\b", re.IGNORECASE)
_HELP = re.compile(r"\b(help|madad|मदद|what can you do)\b", re.IGNORECASE)
_APP_NAMES = (
    "notepad",
    "calculator",
    "calc",
    "explorer",
    "cmd",
    "powershell",
    "code",
    "chrome",
    "msedge",
)


def _clean_reel_request(command: str) -> str:
    text = re.sub(
        r"\b(hey\s+mahi|mahi|friday|make|create|build|start|generate|a|an|the|reel|reels|video|short|factory)\b",
        " ",
        command,
        flags=re.IGNORECASE,
    )
    return " ".join(text.split()).strip(" .,!?:;")


@dataclass
class RuntimeResult:
    intent: str
    response: str
    task_id: str = ""
    audio_path: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "intent": self.intent,
            "response": self.response,
            "task_id": self.task_id,
            "audio_path": self.audio_path,
            "details": self.details,
        }


class VoiceCommandRouter:
    """Map a recognized command to a real MAHI action."""

    def __init__(self, orchestrator: Any, *, speak: bool = True) -> None:
        self.orchestrator = orchestrator
        self.speak = speak
        self._factory_threads: list[threading.Thread] = []

    def route(self, command: str, *, language: str = "auto") -> RuntimeResult:
        text = " ".join(command.split())
        if not text:
            return RuntimeResult("wake_only", "Yes, I'm listening.")
        if _STOP.search(text):
            return RuntimeResult("stop", "Stopping the voice runtime.")
        if _HELP.search(text):
            return RuntimeResult(
                "help",
                "I can create a reel, remember a fact, open an allowed app, or report status. "
                "Say 'Hey MAHI, make a reel about ...'.",
            )
        if _STATUS.search(text):
            status = self.orchestrator.status()
            return RuntimeResult(
                "status",
                f"Ollama is {'ready' if status.get('ollama', {}).get('available') else 'not ready'}; "
                f"FFmpeg is {'ready' if status.get('ffmpeg', {}).get('available') else 'missing'}; "
                f"voice is {'ready' if status.get('voice', {}).get('available') else 'not configured'}.",
                details=status,
            )
        if _OPEN.search(text):
            app = next((name for name in _APP_NAMES if name in text.lower()), "")
            if not app:
                return RuntimeResult("open_app", "Which allowed app should I open?")
            try:
                result = self.orchestrator.automation.open_app(app, confirm=True)
                return RuntimeResult(
                    "open_app",
                    f"Opened {app}.",
                    details=result,
                )
            except MahiError as exc:
                return RuntimeResult("open_app", f"I could not open {app}: {exc.message}")
        if _REMEMBER.search(text):
            fact = _REMEMBER.sub("", text, count=1).strip(" .,!?:;")
            if not fact:
                return RuntimeResult("remember", "What should I remember?")
            self.orchestrator.memory.remember(fact, kind="voice")
            return RuntimeResult("remember", "Remembered.")
        intent = classify_command(text)
        if intent == "create_reel":
            story = _clean_reel_request(text)
            if len(story) < 3:
                return RuntimeResult("create_reel", "What should the reel be about?")
            task = self.orchestrator.create_task(story, workflow="factory")
            options = FactoryOptions(
                story=story,
                voice=True,
                remote_assets=True,
                burn_captions=True,
            )
            thread = threading.Thread(
                target=self._run_factory,
                args=(task.id, options),
                name=f"mahi-reel-{task.id}",
                daemon=True,
            )
            self._factory_threads.append(thread)
            thread.start()
            return RuntimeResult(
                "create_reel",
                f"Started reel task {task.id}. It will pause for your approval before export.",
                task_id=task.id,
            )
        answer = self.orchestrator.voice_answer(text)
        return RuntimeResult("question", answer)

    def _run_factory(self, task_id: str, options: FactoryOptions) -> None:
        try:
            self.orchestrator.run_task(task_id, options)
        except Exception as exc:  # background task failures are recorded by the store
            self.orchestrator.store.add_event(
                task_id, "error", "voice_factory_failed", str(exc)
            )

    def speak_text(self, text: str, *, language: str = "auto") -> str:
        if not self.speak or not text.strip():
            return ""
        tts = MultiVoiceTTS.from_settings(self.orchestrator.settings)
        if not tts.available:
            return ""
        directory = self.orchestrator.settings.data_dir / "voice-runtime"
        directory.mkdir(parents=True, exist_ok=True)
        destination = self.orchestrator.guard.unique_path(
            directory / f"response-{uuid.uuid4().hex[:10]}.wav"
        )
        produced = tts.synthesize(text, destination, language=language)
        self._play(produced)
        return str(produced)

    @staticmethod
    def _play(path: Path) -> None:
        try:
            import sounddevice as sd  # optional dependency
            import wave

            with wave.open(str(path), "rb") as handle:
                frames = handle.readframes(handle.getnframes())
                rate = handle.getframerate()
                channels = handle.getnchannels()
            sd.play(
                __import__("numpy").frombuffer(frames, dtype="int16"),
                samplerate=rate,
                channels=channels,
            )
            sd.wait()
        except Exception:
            return


class VoiceRuntime:
    """Background loop: microphone -> wake word -> routed action -> spoken reply."""

    def __init__(
        self,
        orchestrator: Any,
        *,
        router: VoiceCommandRouter | None = None,
        on_result: Callable[[RuntimeResult], None] | None = None,
    ) -> None:
        self.orchestrator = orchestrator
        self.router = router or VoiceCommandRouter(orchestrator)
        self.on_result = on_result or (lambda _result: None)
        self.stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._started_at: float | None = None
        self._last_result: RuntimeResult | None = None
        self._state_path = orchestrator.settings.data_dir / "voice-runtime.json"

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def status(self) -> dict[str, Any]:
        state = self._read_state()
        process_running = self.running
        state_pid = state.get("pid")
        persisted_running = bool(
            not process_running
            and state.get("state") == "running"
            and isinstance(state_pid, int)
            and _pid_running(state_pid)
        )
        running = process_running or persisted_running
        pid = os.getpid() if process_running else (state_pid if persisted_running else None)
        started_at = self._started_at if process_running else state.get("started_at")
        last_result = (
            self._last_result.as_dict()
            if self._last_result
            else state.get("last_result")
        )
        return {
            "running": running,
            "state": "running" if running else "stopped",
            "pid": pid,
            "started_at": started_at,
            "wake_words": list(self.orchestrator.settings.wake_words),
            "listener": self.orchestrator.listener.status(),
            "startup_installed": windows_startup_installed(),
            "runtime_enabled": self.orchestrator.settings.voice_runtime_enabled,
            "last_result": last_result,
        }

    def _read_state(self) -> dict[str, Any]:
        try:
            payload = json.loads(self._state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def start_background(self) -> dict[str, Any]:
        if self.running:
            return self.status()
        self.stop_event.clear()
        self._thread = threading.Thread(target=self.run_forever, name="mahi-voice-runtime", daemon=True)
        self._thread.start()
        time.sleep(0.1)
        return self.status()

    def stop(self) -> None:
        self.stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3)

    def run_forever(self) -> None:
        if not self.orchestrator.settings.voice_runtime_enabled:
            raise UsageError(
                "Voice runtime is disabled.",
                hint="Set voice.runtime_enabled=true in config/config.toml.",
            )
        if not self.orchestrator.listener.available:
            raise DependencyError(
                "Always-on voice needs a microphone and a local STT backend.",
                hint="Run 'mahi voice status' and complete 'mahi voice setup --yes'.",
            )
        self._started_at = time.time()
        self._write_state("running")
        try:
            self.orchestrator.listener.run(
                output_dir=self.orchestrator.settings.data_dir / "voice-runtime" / "listen",
                max_turns=None,
                require_wake=True,
                stop_event=self.stop_event,
                on_result=self.handle_listen_result,
            )
        finally:
            self._write_state("stopped")
            self._started_at = None

    def handle_listen_result(self, result: ListenResult) -> RuntimeResult:
        routed = self.router.route(result.command, language=result.transcript.language)
        routed.audio_path = self.router.speak_text(routed.response, language=result.transcript.language)
        self._last_result = routed
        self._write_state("running")
        self.on_result(routed)
        if routed.intent == "stop":
            self.stop_event.set()
        return routed

    def _write_state(self, state: str) -> None:
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "state": state,
            "pid": os.getpid(),
            "updated_at": time.time(),
            "started_at": self._started_at,
            "last_result": self._last_result.as_dict() if self._last_result else None,
        }
        self._state_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _pid_running(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            kernel32.OpenProcess.restype = ctypes.c_void_p
            kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
            kernel32.GetExitCodeProcess.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_ulong),
            ]
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            handle = kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return False
            try:
                exit_code = ctypes.c_ulong()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return False
                return exit_code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _startup_command() -> str:
    executable = Path(sys.executable)
    if os.name == "nt":
        pythonw = executable.with_name("pythonw.exe")
        if pythonw.is_file():
            executable = pythonw
    return f'"{executable}" -m app voice runtime --daemon'


def windows_startup_command() -> str | None:
    if os.name != "nt":
        return None
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
        ) as key:
            value, _kind = winreg.QueryValueEx(key, "MAHI Voice Runtime")
            return str(value) if value else None
    except OSError:
        return None


def windows_startup_installed() -> bool:
    return bool(windows_startup_command())


def ensure_windows_startup() -> str | None:
    """Install or refresh the login entry when automatic startup is enabled."""
    if os.name != "nt":
        return None
    if windows_startup_command() == _startup_command():
        return None
    try:
        return install_windows_startup()
    except OSError:
        return None


def install_windows_startup() -> str:
    if os.name != "nt":
        raise UsageError(
            "Windows startup registration is only available on Windows.",
            hint="On Windows, run 'mahi voice runtime --install-startup' once.",
        )
    import winreg

    command = _startup_command()
    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        r"Software\Microsoft\Windows\CurrentVersion\Run",
        0,
        winreg.KEY_SET_VALUE,
    ) as key:
        winreg.SetValueEx(key, "MAHI Voice Runtime", 0, winreg.REG_SZ, command)
    return command


def remove_windows_startup() -> None:
    if os.name != "nt":
        raise UsageError("Windows startup registration is only available on Windows.")
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            winreg.DeleteValue(key, "MAHI Voice Runtime")
    except FileNotFoundError:
        return
