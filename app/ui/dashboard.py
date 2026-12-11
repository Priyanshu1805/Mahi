"""Local browser dashboard for the MAHI factory. Binds to localhost by default."""

from __future__ import annotations

import base64
import binascii
import json
import logging
import threading
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app.assets.service import AssetService
from app.core.errors import MahiError, SttError, UsageError
from app.core.orchestrator import Orchestrator
from app.setup.env_file import masked, read_env, write_env_values
from app.setup.service import SetupService
from app.voice.conversation import VoiceConversation
from app.voice.listener import convert_to_wav
from app.voice.tts import MultiVoiceTTS
from app.workflows.factory_pipeline import FactoryOptions, FactoryPipeline

MAX_BODY_BYTES = 8 * 1024 * 1024
HTML_PATH = Path(__file__).with_name("dashboard.html")
SETUP_HTML_PATH = Path(__file__).with_name("setup.html")


class DashboardServer:
    def __init__(
        self,
        orchestrator: Orchestrator,
        *,
        host: str = "127.0.0.1",
        port: int = 8765,
    ) -> None:
        self.orchestrator = orchestrator
        self.host = host
        self.port = port
        self.assets = AssetService(orchestrator.settings, orchestrator.guard)
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._active_task: str | None = None
        self._setup_job: dict[str, Any] | None = None
        self._setup_thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._html = HTML_PATH.read_text(encoding="utf-8")
        self._setup_html = SETUP_HTML_PATH.read_text(encoding="utf-8")

    @property
    def url(self) -> str:
        if self._server is None:
            return f"http://{self.host}:{self.port}"
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    @property
    def active_task(self) -> str | None:
        with self._lock:
            return self._active_task

    def start(self, *, background: bool = True) -> str:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "MAHI/3.0"

            def log_message(self, *_args: Any) -> None:
                return

            def _json(self, payload: Any, status: int = 200) -> None:
                body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _error(self, status: int, message: str, hint: str = "") -> None:
                self._json({"error": message, "hint": hint}, status)

            def _body(self, max_bytes: int = 64 * 1024) -> dict[str, Any] | None:
                try:
                    length = int(self.headers.get("Content-Length", 0))
                except ValueError:
                    self._error(HTTPStatus.BAD_REQUEST, "Invalid Content-Length.")
                    return None
                if length <= 0 or length > max_bytes:
                    self._error(HTTPStatus.BAD_REQUEST, "Request body is missing or too large.")
                    return None
                content_type = (self.headers.get("Content-Type") or "").split(";")[0].strip()
                if content_type != "application/json":
                    self._error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Use application/json.")
                    return None
                try:
                    payload = json.loads(self.rfile.read(length))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self._error(HTTPStatus.BAD_REQUEST, "Invalid JSON.")
                    return None
                if not isinstance(payload, dict):
                    self._error(HTTPStatus.BAD_REQUEST, "JSON object expected.")
                    return None
                return payload

            def do_GET(self) -> None:
                path = urlparse(self.path).path
                try:
                    if path in {"/", "/dashboard.html"}:
                        body = outer._html.encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "text/html; charset=utf-8")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                    elif path in {"/setup", "/setup/", "/setup.html"}:
                        body = outer._setup_html.encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "text/html; charset=utf-8")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                    elif path == "/api/setup/status":
                        self._json(outer.setup_status())
                    elif path == "/api/setup/job":
                        self._json(outer.setup_job())
                    elif path == "/api/status":
                        self._json(
                            {
                                "status": outer.orchestrator.status(),
                                "assets": outer.assets.status(),
                                "active_task": outer.active_task,
                            }
                        )
                    elif path == "/api/tasks":
                        tasks = outer.orchestrator.list_tasks(limit=25)
                        self._json([task.as_dict() for task in tasks])
                    elif path.startswith("/api/tasks/"):
                        task_id = path.split("/")[3]
                        self._json(outer.orchestrator.task_status(task_id))
                    elif path == "/api/assets":
                        payload = outer.assets.status()
                        library = outer.orchestrator.settings.asset_library_dir
                        payload["files"] = (
                            [str(item) for item in sorted(library.rglob("*")) if item.is_file()]
                            if library and library.is_dir()
                            else []
                        )
                        self._json(payload)
                    elif path == "/api/memory":
                        self._json([memory.as_dict() for memory in outer.orchestrator.memory.list(limit=100)])
                    elif path == "/api/queue":
                        tasks = outer.orchestrator.list_tasks(limit=100)
                        self._json(
                            [
                                task.as_dict()
                                for task in tasks
                                if task.status.value in {"queued", "running", "waiting_for_approval"}
                            ]
                        )
                    elif path == "/api/publish":
                        settings = outer.orchestrator.settings
                        self._json(
                            {
                                "enabled": settings.publish_enabled,
                                "url": settings.publish_webhook_url,
                                "ready": bool(settings.publish_enabled and settings.publish_webhook_url),
                            }
                        )
                    elif path == "/api/voice":
                        self._json(outer.voice_status())
                    else:
                        self._error(HTTPStatus.NOT_FOUND, "Not found.")
                except MahiError as exc:
                    self._error(HTTPStatus.BAD_REQUEST, exc.message, exc.hint or "")
                except Exception:  # noqa: BLE001 - keep the dashboard alive
                    self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "Dashboard request failed.")

            def do_DELETE(self) -> None:
                path = urlparse(self.path).path
                try:
                    if path.startswith("/api/memory/"):
                        memory_id = int(path.rsplit("/", 1)[1])
                        outer.orchestrator.memory.forget(memory_id)
                        self._json({"deleted": memory_id})
                        return
                    self._error(HTTPStatus.NOT_FOUND, "Not found.")
                except (ValueError, MahiError) as exc:
                    self._error(HTTPStatus.BAD_REQUEST, getattr(exc, "message", str(exc)))

            def do_POST(self) -> None:
                path = urlparse(self.path).path
                payload = self._body(MAX_BODY_BYTES if path in {"/api/voice", "/api/voice/test"} else 64 * 1024)
                if payload is None:
                    return
                try:
                    if path == "/api/factory":
                        story = str(payload.get("story") or "").strip()
                        if not story:
                            self._error(HTTPStatus.BAD_REQUEST, "Story is required.")
                            return
                        with outer._lock:
                            if outer._active_task:
                                self._error(
                                    HTTPStatus.CONFLICT,
                                    "A factory task is already running.",
                                    "Wait for it to finish or approve it.",
                                )
                                return
                            outer._active_task = "starting"
                        try:
                            options = FactoryOptions(
                                story=story,
                                duration_s=payload.get("duration") or None,
                                tone=str(payload.get("tone") or "energetic and clear"),
                                platform=str(payload.get("platform") or "instagram"),
                                profile=str(payload.get("profile") or outer.orchestrator.settings.video_profile),
                                voice=bool(payload.get("voice", True)),
                                remote_assets=bool(payload.get("remote", True)),
                                max_scenes=payload.get("max_scenes") or None,
                                burn_captions=bool(payload.get("burn_captions", True)),
                                generate_images=bool(payload.get("generate_images", False)),
                            )
                            FactoryPipeline.validate_options(options)
                            task = outer.orchestrator.create_task(story, workflow="factory")
                        except Exception:
                            with outer._lock:
                                outer._active_task = None
                            raise
                        with outer._lock:
                            outer._active_task = task.id
                        threading.Thread(
                            target=outer._run, args=(task.id, options), daemon=True
                        ).start()
                        self._json({"task_id": task.id, "status": "queued"}, HTTPStatus.ACCEPTED)
                        return
                    if path == "/api/setup/run":
                        action = str(payload.get("action") or "").strip().lower()
                        if action not in {"all", "voice", "dependencies", "browser", "images", "models-en", "models-hi", "models-all"}:
                            self._error(HTTPStatus.BAD_REQUEST, "Unknown setup action.")
                            return
                        if not bool(payload.get("yes")):
                            self._error(
                                HTTPStatus.BAD_REQUEST,
                                "Setup downloads and installs need explicit confirmation.",
                                "Confirm the action in the setup page.",
                            )
                            return
                        job = outer.start_setup_job(
                            action,
                            language=str(payload.get("language") or "all"),
                            browser=bool(payload.get("browser", False)),
                            images=bool(payload.get("images", False)),
                        )
                        self._json(job, HTTPStatus.ACCEPTED)
                        return
                    if path == "/api/setup/api-keys":
                        values = {
                            key: str(payload.get(key) or "").strip()
                            for key in ("PEXELS_API_KEY", "PIXABAY_API_KEY", "UNSPLASH_API_KEY")
                            if str(payload.get(key) or "").strip()
                        }
                        if not values:
                            self._error(HTTPStatus.BAD_REQUEST, "Provide at least one API key.")
                            return
                        path_env = write_env_values(outer.orchestrator.settings.root / ".env", values)
                        for key, value in values.items():
                            import os

                            os.environ[key] = value
                        outer.orchestrator.reload_settings()
                        outer.assets = AssetService(
                            outer.orchestrator.settings, outer.orchestrator.guard
                        )
                        self._json({"saved": sorted(values), "path": str(path_env)})
                        return
                    if path == "/api/voice/test":
                        audio_b64 = str(payload.get("audio") or "")
                        language = str(payload.get("language") or "auto").lower()
                        if language not in {"auto", "en", "hi"}:
                            self._error(HTTPStatus.BAD_REQUEST, "Language must be auto, en, or hi.")
                            return
                        self._json(outer.voice_test(audio_b64, language))
                        return
                    if path == "/api/memory":
                        text = str(payload.get("text") or "").strip()
                        if not text:
                            self._error(HTTPStatus.BAD_REQUEST, "Memory text is required.")
                            return
                        memory = outer.orchestrator.memory.remember(
                            text,
                            kind=str(payload.get("kind") or "fact"),
                            tags=payload.get("tags") or [],
                        )
                        self._json(memory.as_dict(), HTTPStatus.CREATED)
                        return
                    if path == "/api/assets/search":
                        query = str(payload.get("query") or "").strip()
                        if not query:
                            self._error(HTTPStatus.BAD_REQUEST, "Search query is required.")
                            return
                        candidates = outer.assets.search(
                            query,
                            str(payload.get("kind") or "image"),
                            remote=bool(payload.get("remote", True)),
                            per_page=8,
                        )
                        self._json([candidate.as_dict() for candidate in candidates[:12]])
                        return
                    if path == "/api/voice":
                        audio_b64 = str(payload.get("audio") or "")
                        language = str(payload.get("language") or "auto").lower()
                        if language not in {"auto", "en", "hi"}:
                            self._error(
                                HTTPStatus.BAD_REQUEST,
                                "Language must be auto, en, or hi.",
                            )
                            return
                        result = outer.transcribe_voice(audio_b64, language)
                        self._json(result)
                        return
                    if path.startswith("/api/publish/"):
                        task_id = path.split("/")[3]
                        result = outer.orchestrator.publish_task(task_id)
                        self._json(result)
                        return
                    if path.startswith("/api/tasks/"):
                        parts = path.strip("/").split("/")
                        if len(parts) != 4:
                            self._error(HTTPStatus.NOT_FOUND, "Not found.")
                            return
                        task_id, action = parts[2], parts[3]
                        if action == "approve":
                            outcome = outer.orchestrator.approve_task(task_id)
                            self._json(outcome.as_dict())
                            return
                        if action == "reject":
                            task = outer.orchestrator.reject_task(
                                task_id, note=str(payload.get("note") or "")
                            )
                            self._json(task.as_dict())
                            return
                        if action == "cancel":
                            task = outer.orchestrator.cancel_task(task_id)
                            self._json(task.as_dict())
                            return
                    self._error(HTTPStatus.NOT_FOUND, "Not found.")
                except MahiError as exc:
                    self._error(HTTPStatus.BAD_REQUEST, exc.message, exc.hint or "")
                except Exception:  # noqa: BLE001
                    self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "Dashboard action failed.")

        self._server = ThreadingHTTPServer((self.host, self.port), Handler)
        self._server.daemon_threads = True
        if background:
            self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
            self._thread.start()
        return self.url

    def setup_status(self) -> dict[str, Any]:
        service = SetupService(self.orchestrator.settings)
        payload = service.status()
        payload["api_keys"] = {
            **payload.get("api_keys", {}),
            "masked": masked(read_env(self.orchestrator.settings.root / ".env")),
        }
        payload["job"] = self.setup_job()
        return payload

    def setup_job(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._setup_job or {"status": "idle", "logs": [], "action": ""})

    def start_setup_job(
        self,
        action: str,
        *,
        language: str = "all",
        browser: bool = False,
        images: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            if self._setup_thread is not None and self._setup_thread.is_alive():
                raise UsageError("A setup job is already running.")
            job_id = uuid.uuid4().hex[:10]
            self._setup_job = {
                "id": job_id,
                "action": action,
                "status": "running",
                "logs": [],
                "result": None,
                "error": "",
            }
            self._setup_thread = threading.Thread(
                target=self._run_setup_job,
                args=(job_id, action, language, browser, images),
                daemon=True,
            )
            self._setup_thread.start()
            return dict(self._setup_job)

    def _setup_log(self, job_id: str, message: str) -> None:
        with self._lock:
            if self._setup_job and self._setup_job.get("id") == job_id:
                logs = self._setup_job.setdefault("logs", [])
                logs.append(message)
                self._setup_job["logs"] = logs[-200:]

    def _run_setup_job(
        self, job_id: str, action: str, language: str, browser: bool, images: bool
    ) -> None:
        try:
            service = SetupService(
                self.orchestrator.settings,
                progress=lambda message, fraction=None: self._setup_log(
                    job_id, f"{message}{f' ({fraction * 100:.0f}%)' if fraction is not None else ''}"
                ),
            )
            languages = ("en", "hi") if language == "all" else (language,)
            if action == "all":
                result = service.run_full(
                    yes=True,
                    browser=browser,
                    images=images,
                    languages=languages,
                )
            elif action == "voice":
                result = service.run_voice_setup(yes=True, languages=languages)
            elif action == "dependencies":
                steps = service.install_dependencies(
                    groups=("voice",), yes=True, browser=browser, images=images
                )
                result = {"ok": True, "steps": [step.as_dict() for step in steps], "errors": []}
            elif action == "browser":
                steps = service.install_dependencies(groups=(), yes=True, browser=True)
                result = {"ok": True, "steps": [step.as_dict() for step in steps], "errors": []}
            elif action == "images":
                steps = service.install_dependencies(groups=(), yes=True, images=True)
                result = {"ok": True, "steps": [step.as_dict() for step in steps], "errors": []}
            elif action.startswith("models-"):
                languages = ("en", "hi") if action == "models-all" else (action.split("-", 1)[1],)
                results = service.download_models(languages=languages, yes=True)
                result = {
                    "ok": True,
                    "steps": [
                        {"action": row.item_id, "status": row.status, "detail": str(row.path)}
                        for row in results
                    ],
                    "errors": [],
                }
            else:
                raise UsageError("Unknown setup action.")
            self.orchestrator.reload_settings()
            self.assets = AssetService(self.orchestrator.settings, self.orchestrator.guard)
            with self._lock:
                if self._setup_job and self._setup_job.get("id") == job_id:
                    self._setup_job.update(
                        status="completed" if result.get("ok", True) else "failed",
                        result=result,
                        error="; ".join(result.get("errors", [])),
                    )
        except Exception as exc:  # noqa: BLE001 - report setup failures to the page
            with self._lock:
                if self._setup_job and self._setup_job.get("id") == job_id:
                    self._setup_job.update(status="failed", error=str(exc))

    def voice_status(self) -> dict[str, Any]:
        return {
            "stt": self.orchestrator.stt.status(),
            "listener": self.orchestrator.listener.status(),
            "tts": MultiVoiceTTS.from_settings(self.orchestrator.settings).status(),
            "wake_words": list(self.orchestrator.settings.wake_words),
        }

    def voice_test(self, audio_b64: str, language: str = "auto") -> dict[str, Any]:
        if not audio_b64:
            raise SttError("No audio was uploaded.")
        try:
            raw = base64.b64decode(audio_b64.split(",", 1)[-1], validate=True)
        except (binascii.Error, ValueError) as exc:
            raise SttError("Voice upload is not valid base64.") from exc
        if len(raw) < 128:
            raise SttError("Voice upload is too small.")
        upload_dir = self.orchestrator.settings.data_dir / "voice-uploads"
        upload_dir.mkdir(parents=True, exist_ok=True)
        source = upload_dir / f"{uuid.uuid4().hex}.webm"
        source.write_bytes(raw)
        wav: Path | None = None
        try:
            engine = self.orchestrator.build_engine()
            wav = convert_to_wav(engine.tools.ffmpeg, source, source.with_suffix(".wav"))
            turn = VoiceConversation(self.orchestrator).from_audio(
                wav,
                language=language,
                require_wake=True,
                speak=True,
            )
            payload = turn.as_dict()
            audio_path = Path(payload.get("response_audio") or "")
            if audio_path.is_file() and audio_path.stat().st_size <= 4 * 1024 * 1024:
                payload["audio_b64"] = base64.b64encode(audio_path.read_bytes()).decode("ascii")
            return payload
        finally:
            if not self.orchestrator.listener.keep_audio:
                source.unlink(missing_ok=True)
                if wav is not None:
                    wav.unlink(missing_ok=True)

    def transcribe_voice(self, audio_b64: str, language: str = "auto") -> dict[str, Any]:
        if not audio_b64:
            raise SttError("No audio was uploaded.")
        try:
            raw = base64.b64decode(audio_b64.split(",", 1)[-1], validate=True)
        except (binascii.Error, ValueError) as exc:
            raise SttError("Voice upload is not valid base64.") from exc
        if len(raw) < 128:
            raise SttError("Voice upload is too small.")
        upload_dir = self.orchestrator.settings.data_dir / "voice-uploads"
        upload_dir.mkdir(parents=True, exist_ok=True)
        source = upload_dir / f"{uuid.uuid4().hex}.webm"
        source.write_bytes(raw)
        wav: Path | None = None
        try:
            if not self.orchestrator.stt.available:
                raise SttError(
                    "No local speech-to-text backend is ready.",
                    hint="Run 'mahi voice status' and install Vosk or whisper.cpp.",
                )
            engine = self.orchestrator.build_engine()
            wav = convert_to_wav(engine.tools.ffmpeg, source, source.with_suffix(".wav"))
            transcript = self.orchestrator.stt.transcribe(wav, language)
            wake = self.orchestrator.listener.detector.detect(transcript.text)
            return {
                "transcript": transcript.as_dict(),
                "wake": wake.as_dict() if wake else None,
                "command": wake.command if wake else "",
            }
        finally:
            if not self.orchestrator.listener.keep_audio:
                source.unlink(missing_ok=True)
                if wav is not None:
                    wav.unlink(missing_ok=True)

    def _run(self, task_id: str, options: FactoryOptions) -> None:
        try:
            self.orchestrator.run_task(task_id, options)
        except MahiError as exc:
            logging.getLogger("mahi.dashboard").error("factory task %s failed: %s", task_id, exc.message)
            self._mark_failed(task_id, exc.message)
        except Exception as exc:
            logging.getLogger("mahi.dashboard").exception("factory task %s crashed", task_id)
            self._mark_failed(task_id, f"Unexpected failure: {exc}")
        finally:
            with self._lock:
                self._active_task = None

    def _mark_failed(self, task_id: str, message: str) -> None:
        try:
            task = self.orchestrator.store.get_task(task_id)
            if task.status.value not in {"completed", "failed", "cancelled"}:
                self.orchestrator.store.set_status(task_id, "failed", error=message)
        except MahiError:
            pass

    def serve_forever(self) -> None:
        if self._server is None:
            self.start(background=False)
        assert self._server is not None
        self._server.serve_forever()

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None


def run_dashboard(
    orchestrator: Orchestrator,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = False,
) -> None:
    server = DashboardServer(orchestrator, host=host, port=port)
    try:
        url = server.start(background=False)
    except OSError as exc:
        raise UsageError(
            f"Cannot start the dashboard on {host}:{port}: {exc}",
            hint="Choose another port with --port, e.g. mahi dashboard --port 8766.",
        ) from exc
    print(f"MAHI dashboard: {url}")
    print("Local only. Press Ctrl+C to stop.")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nDashboard stopped.")
    finally:
        server.stop()
