"""Local browser dashboard for the MAHI factory. Binds to localhost by default."""

from __future__ import annotations

import json
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app.assets.service import AssetService
from app.core.errors import MahiError, UsageError
from app.core.orchestrator import Orchestrator
from app.workflows.factory_pipeline import FactoryOptions

MAX_BODY_BYTES = 64 * 1024
HTML_PATH = Path(__file__).with_name("dashboard.html")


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
        self._lock = threading.Lock()
        self._html = HTML_PATH.read_text(encoding="utf-8")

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
            server_version = "MAHI/0.2"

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

            def _body(self) -> dict[str, Any] | None:
                try:
                    length = int(self.headers.get("Content-Length", 0))
                except ValueError:
                    self._error(HTTPStatus.BAD_REQUEST, "Invalid Content-Length.")
                    return None
                if length <= 0 or length > MAX_BODY_BYTES:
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
                    if path == "/":
                        body = outer._html.encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "text/html; charset=utf-8")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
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
                        self._json(outer.assets.status())
                    else:
                        self._error(HTTPStatus.NOT_FOUND, "Not found.")
                except MahiError as exc:
                    self._error(HTTPStatus.BAD_REQUEST, exc.message, exc.hint or "")
                except Exception:  # noqa: BLE001 - keep the dashboard alive
                    self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "Dashboard request failed.")

            def do_POST(self) -> None:
                path = urlparse(self.path).path
                payload = self._body()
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
                        )
                        task = outer.orchestrator.create_task(story, workflow="factory")
                        with outer._lock:
                            outer._active_task = task.id
                        threading.Thread(
                            target=outer._run, args=(task.id, options), daemon=True
                        ).start()
                        self._json({"task_id": task.id, "status": "queued"}, HTTPStatus.ACCEPTED)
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

    def _run(self, task_id: str, options: FactoryOptions) -> None:
        try:
            self.orchestrator.run_task(task_id, options)
        except MahiError:
            pass
        finally:
            with self._lock:
                self._active_task = None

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
