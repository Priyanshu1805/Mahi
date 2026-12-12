"""Small stdlib OAuth helpers for YouTube and Instagram publishing."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from app.core.errors import PublishError


@dataclass
class OAuthToken:
    access_token: str
    refresh_token: str = ""
    expires_at: float = 0.0
    token_type: str = "Bearer"
    scope: str = ""
    extra: dict[str, Any] | None = None

    @property
    def expired(self) -> bool:
        return bool(self.expires_at and time.time() >= self.expires_at - 60)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> OAuthToken:
        return cls(
            access_token=str(data.get("access_token") or ""),
            refresh_token=str(data.get("refresh_token") or ""),
            expires_at=float(data.get("expires_at") or 0),
            token_type=str(data.get("token_type") or "Bearer"),
            scope=str(data.get("scope") or ""),
            extra=dict(data.get("extra") or {}),
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "expires_at": self.expires_at,
            "token_type": self.token_type,
            "scope": self.scope,
            "extra": self.extra or {},
        }


def load_token(path: Path) -> OAuthToken | None:
    if not path.is_file():
        return None
    try:
        return OAuthToken.from_dict(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return None


def save_token(path: Path, token: OAuthToken) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(token.as_dict(), indent=2), encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return path


def http_json(
    url: str,
    *,
    method: str = "GET",
    data: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 60,
) -> dict[str, Any]:
    body = None
    request_headers = dict(headers or {})
    if data is not None:
        body = urllib.parse.urlencode(data).encode("utf-8")
        request_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
    request = urllib.request.Request(url, data=body, headers=request_headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise PublishError(f"OAuth/API request failed ({exc.code}): {detail[:500]}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise PublishError(f"OAuth/API request failed: {exc}") from exc
    try:
        parsed = json.loads(payload) if payload else {}
    except json.JSONDecodeError as exc:
        raise PublishError("OAuth/API returned non-JSON output.") from exc
    if not isinstance(parsed, dict):
        raise PublishError("OAuth/API returned an unexpected response.")
    return parsed


def exchange_code(
    token_url: str,
    *,
    client_id: str,
    client_secret: str,
    code: str,
    redirect_uri: str,
) -> OAuthToken:
    payload = http_json(
        token_url,
        method="POST",
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
        },
    )
    if "access_token" not in payload:
        raise PublishError(f"OAuth token exchange failed: {payload}")
    return OAuthToken(
        access_token=str(payload["access_token"]),
        refresh_token=str(payload.get("refresh_token") or ""),
        expires_at=time.time() + float(payload.get("expires_in") or 3600),
        token_type=str(payload.get("token_type") or "Bearer"),
        scope=str(payload.get("scope") or ""),
        extra=payload,
    )


def refresh_access_token(
    token_url: str,
    token: OAuthToken,
    *,
    client_id: str,
    client_secret: str,
) -> OAuthToken:
    if not token.refresh_token:
        raise PublishError("OAuth token expired and no refresh token is available.")
    payload = http_json(
        token_url,
        method="POST",
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_type": "refresh_token",
            "refresh_token": token.refresh_token,
        },
    )
    if "access_token" not in payload:
        raise PublishError(f"OAuth refresh failed: {payload}")
    refreshed = OAuthToken(
        access_token=str(payload["access_token"]),
        refresh_token=str(payload.get("refresh_token") or token.refresh_token),
        expires_at=time.time() + float(payload.get("expires_in") or 3600),
        token_type=str(payload.get("token_type") or token.token_type),
        scope=str(payload.get("scope") or token.scope),
        extra={**(token.extra or {}), **payload},
    )
    return refreshed


class LocalOAuthServer:
    """Receive one OAuth callback on the loopback interface."""

    def __init__(self, redirect_uri: str, expected_state: str) -> None:
        parsed = urllib.parse.urlparse(redirect_uri)
        if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost"}:
            raise PublishError(
                "OAuth redirect_uri must be a local http://127.0.0.1 URL.",
                hint="Register http://127.0.0.1:8766/oauth2callback in the provider console.",
            )
        self.redirect_uri = redirect_uri
        self.expected_state = expected_state
        self.code = ""
        self.error = ""
        self._event = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                if query.get("state", [""])[0] != outer.expected_state:
                    outer.error = "OAuth state did not match."
                elif "error" in query:
                    outer.error = query.get("error", ["OAuth denied"])[0]
                else:
                    outer.code = query.get("code", [""])[0]
                    if not outer.code:
                        outer.error = "OAuth callback did not contain a code."
                body = (
                    "<html><body><h2>MAHI authorization received.</h2>"
                    "<p>You can close this window and return to the terminal.</p></body></html>"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                outer._event.set()

            def log_message(self, _format: str, *args: Any) -> None:
                return

        self._server = ThreadingHTTPServer(
            (parsed.hostname or "127.0.0.1", parsed.port or 80), Handler
        )

    def start(self) -> None:
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def wait(self, timeout: float = 180) -> str:
        if not self._event.wait(timeout):
            raise PublishError("Timed out waiting for OAuth callback.")
        if self.error:
            raise PublishError(self.error)
        return self.code

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def authorization_url(
    auth_url: str,
    *,
    client_id: str,
    redirect_uri: str,
    scope: str,
    state: str,
    extra: dict[str, str] | None = None,
) -> str:
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": scope,
        "state": state,
        "access_type": "offline",
        "prompt": "consent",
    }
    if extra:
        params.update(extra)
    return f"{auth_url}?{urllib.parse.urlencode(params)}"


def open_authorization(url: str, *, open_browser: bool = True) -> None:
    if open_browser:
        try:
            webbrowser.open(url, new=2)
        except Exception:
            pass
