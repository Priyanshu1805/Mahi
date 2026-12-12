"""YouTube OAuth and resumable upload using only the standard library."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.core.errors import PublishError
from app.publishing.oauth import (
    LocalOAuthServer,
    OAuthToken,
    authorization_url,
    exchange_code,
    load_token,
    open_authorization,
    refresh_access_token,
    save_token,
)

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"


class YouTubePublisher:
    def __init__(
        self,
        client_id: str,
        client_secret: str,
        token_path: Path,
        *,
        redirect_uri: str = "http://127.0.0.1:8766/oauth2callback",
        auth_url: str = AUTH_URL,
        token_url: str = TOKEN_URL,
        upload_url: str = UPLOAD_URL,
        timeout_s: int = 300,
    ) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self.token_path = token_path
        self.redirect_uri = redirect_uri
        self.auth_url = auth_url
        self.token_url = token_url
        self.upload_url = upload_url
        self.timeout_s = timeout_s

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    def status(self) -> dict[str, Any]:
        token = load_token(self.token_path)
        return {
            "provider": "youtube",
            "configured": self.configured,
            "authorized": bool(token and token.access_token),
            "expired": bool(token and token.expired),
            "token_path": str(self.token_path),
            "redirect_uri": self.redirect_uri,
            "scopes": SCOPES.split(),
        }

    def authorize(
        self,
        *,
        open_browser: bool = True,
        timeout_s: float = 180,
        on_url: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        if not self.configured:
            raise PublishError(
                "YouTube OAuth is not configured.",
                hint="Set YOUTUBE_CLIENT_ID and YOUTUBE_CLIENT_SECRET or [publishing.youtube] in config.toml.",
            )
        state = uuid.uuid4().hex
        server = LocalOAuthServer(self.redirect_uri, state)
        server.start()
        url = authorization_url(
            self.auth_url,
            client_id=self.client_id,
            redirect_uri=self.redirect_uri,
            scope=SCOPES,
            state=state,
        )
        if on_url:
            on_url(url)
        open_authorization(url, open_browser=open_browser)
        try:
            code = server.wait(timeout_s)
        finally:
            server.close()
        token = exchange_code(
            self.token_url,
            client_id=self.client_id,
            client_secret=self.client_secret,
            code=code,
            redirect_uri=self.redirect_uri,
        )
        save_token(self.token_path, token)
        return self.status()

    def _token(self) -> OAuthToken:
        token = load_token(self.token_path)
        if token is None or not token.access_token:
            raise PublishError(
                "YouTube is not authorized.",
                hint="Run 'mahi publish youtube --authorize' once.",
            )
        if token.expired:
            token = refresh_access_token(
                self.token_url,
                token,
                client_id=self.client_id,
                client_secret=self.client_secret,
            )
            save_token(self.token_path, token)
        return token

    def upload(
        self,
        video: Path,
        *,
        title: str,
        description: str = "",
        tags: list[str] | None = None,
        privacy: str = "private",
        publish_at: str = "",
    ) -> dict[str, Any]:
        if not video.is_file():
            raise PublishError(f"Video not found: {video}")
        token = self._token()
        clean_tags = [str(tag).strip().lstrip("#") for tag in (tags or []) if str(tag).strip()]
        snippet: dict[str, Any] = {
            "title": title[:100],
            "description": description[:5000],
            "tags": clean_tags[:30],
            "categoryId": "22",
        }
        status: dict[str, Any] = {"privacyStatus": privacy, "selfDeclaredMadeForKids": False}
        if publish_at and privacy == "private":
            status["publishAt"] = publish_at
        body = json.dumps({"snippet": snippet, "status": status}).encode("utf-8")
        separator = "&" if "?" in self.upload_url else "?"
        initiate = (
            f"{self.upload_url}{separator}uploadType=resumable&part=snippet,status"
        )
        request = urllib.request.Request(
            initiate,
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {token.access_token}",
                "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Type": "video/mp4",
                "X-Upload-Content-Length": str(video.stat().st_size),
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                location = response.headers.get("Location")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise PublishError(f"YouTube upload initiation failed ({exc.code}): {detail[:500]}") from exc
        if not location:
            raise PublishError("YouTube did not return a resumable upload URL.")
        data = video.read_bytes()
        upload_request = urllib.request.Request(
            location,
            data=data,
            method="PUT",
            headers={
                "Authorization": f"Bearer {token.access_token}",
                "Content-Type": "video/mp4",
                "Content-Length": str(len(data)),
            },
        )
        try:
            with urllib.request.urlopen(upload_request, timeout=self.timeout_s) as response:
                payload = json.loads(response.read().decode("utf-8", errors="replace") or "{}")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise PublishError(f"YouTube upload failed ({exc.code}): {detail[:500]}") from exc
        video_id = str(payload.get("id") or "")
        if not video_id:
            raise PublishError(f"YouTube upload returned no video id: {payload}")
        return {
            "provider": "youtube",
            "video_id": video_id,
            "url": f"https://www.youtube.com/watch?v={video_id}",
            "privacy": privacy,
            "title": snippet["title"],
            "uploaded_at": time.time(),
        }
