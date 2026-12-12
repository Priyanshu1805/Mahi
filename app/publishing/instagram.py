"""Instagram Graph API publishing for Reels."""

from __future__ import annotations

import time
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
    http_json,
    load_token,
    open_authorization,
    save_token,
)

AUTH_URL = "https://www.facebook.com/v20.0/dialog/oauth"
TOKEN_URL = "https://graph.facebook.com/v20.0/oauth/access_token"
GRAPH_URL = "https://graph.facebook.com/v20.0"
SCOPES = "instagram_basic,instagram_content_publish,pages_show_list,pages_read_engagement"


class InstagramPublisher:
    def __init__(
        self,
        app_id: str,
        app_secret: str,
        token_path: Path,
        *,
        redirect_uri: str = "http://127.0.0.1:8767/oauth2callback",
        auth_url: str = AUTH_URL,
        token_url: str = TOKEN_URL,
        graph_url: str = GRAPH_URL,
        timeout_s: int = 300,
    ) -> None:
        self.app_id = app_id
        self.app_secret = app_secret
        self.token_path = token_path
        self.redirect_uri = redirect_uri
        self.auth_url = auth_url
        self.token_url = token_url
        self.graph_url = graph_url.rstrip("/")
        self.timeout_s = timeout_s

    @property
    def configured(self) -> bool:
        return bool(self.app_id and self.app_secret)

    def status(self) -> dict[str, Any]:
        token = load_token(self.token_path)
        extra = token.extra or {} if token else {}
        return {
            "provider": "instagram",
            "configured": self.configured,
            "authorized": bool(token and token.access_token),
            "expired": bool(token and token.expired),
            "token_path": str(self.token_path),
            "ig_user_id": extra.get("ig_user_id", ""),
            "username": extra.get("username", ""),
            "redirect_uri": self.redirect_uri,
            "scopes": SCOPES.split(","),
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
                "Instagram OAuth is not configured.",
                hint="Set INSTAGRAM_APP_ID and INSTAGRAM_APP_SECRET or [publishing.instagram].",
            )
        state = uuid.uuid4().hex
        server = LocalOAuthServer(self.redirect_uri, state)
        server.start()
        url = authorization_url(
            self.auth_url,
            client_id=self.app_id,
            redirect_uri=self.redirect_uri,
            scope=SCOPES,
            state=state,
            extra={"auth_type": "rerequest"},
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
            client_id=self.app_id,
            client_secret=self.app_secret,
            code=code,
            redirect_uri=self.redirect_uri,
        )
        token = self._long_lived(token)
        save_token(self.token_path, token)
        self.discover_account()
        return self.status()

    def _long_lived(self, token: OAuthToken) -> OAuthToken:
        try:
            payload = http_json(
                self.token_url,
                data={
                    "grant_type": "fb_exchange_token",
                    "client_id": self.app_id,
                    "client_secret": self.app_secret,
                    "fb_exchange_token": token.access_token,
                },
            )
        except PublishError:
            return token
        if "access_token" not in payload:
            return token
        return OAuthToken(
            access_token=str(payload["access_token"]),
            refresh_token=str(payload.get("refresh_token") or ""),
            expires_at=time.time() + float(payload.get("expires_in") or 5_184_000),
            token_type="Bearer",
            scope=str(payload.get("scope") or token.scope),
            extra={**(token.extra or {}), **payload},
        )

    def _token(self) -> OAuthToken:
        token = load_token(self.token_path)
        if token is None or not token.access_token:
            raise PublishError(
                "Instagram is not authorized.",
                hint="Run 'mahi publish instagram --authorize' once.",
            )
        if token.expired:
            raise PublishError(
                "Instagram access token expired.",
                hint="Run 'mahi publish instagram --authorize' again.",
            )
        return token

    def discover_account(self) -> dict[str, Any]:
        token = self._token()
        payload = http_json(
            f"{self.graph_url}/me/accounts",
            data={
                "fields": "name,access_token,instagram_business_account{id,username}",
                "access_token": token.access_token,
            },
        )
        for page in payload.get("data") or []:
            ig = page.get("instagram_business_account") or {}
            if ig.get("id"):
                token.extra = {
                    **(token.extra or {}),
                    "ig_user_id": str(ig["id"]),
                    "username": str(ig.get("username") or ""),
                    "page_name": str(page.get("name") or ""),
                    "page_access_token": str(page.get("access_token") or token.access_token),
                }
                save_token(self.token_path, token)
                return {
                    "ig_user_id": token.extra["ig_user_id"],
                    "username": token.extra.get("username", ""),
                    "page_name": token.extra.get("page_name", ""),
                }
        raise PublishError(
            "No Instagram Business account was found for this Facebook user.",
            hint="Connect an Instagram Business/Creator account to a Facebook Page.",
        )

    def publish(
        self,
        *,
        video_url: str,
        caption: str,
        share_to_feed: bool = True,
        poll_timeout_s: float = 120,
    ) -> dict[str, Any]:
        if not video_url.lower().startswith(("http://", "https://")):
            raise PublishError(
                "Instagram requires a public HTTPS video URL.",
                hint="Host final.mp4 and pass --public-url, or set publishing.public_base_url.",
            )
        token = self._token()
        extra = token.extra or {}
        ig_user_id = str(extra.get("ig_user_id") or "")
        if not ig_user_id:
            account = self.discover_account()
            ig_user_id = account["ig_user_id"]
            token = self._token()
            extra = token.extra or {}
        access_token = str(extra.get("page_access_token") or token.access_token)
        container = http_json(
            f"{self.graph_url}/{ig_user_id}/media",
            method="POST",
            data={
                "media_type": "REELS",
                "video_url": video_url,
                "caption": caption[:2200],
                "share_to_feed": str(bool(share_to_feed)).lower(),
                "access_token": access_token,
            },
        )
        creation_id = str(container.get("id") or "")
        if not creation_id:
            raise PublishError(f"Instagram did not return a media container: {container}")
        deadline = time.time() + poll_timeout_s
        status = ""
        while time.time() < deadline:
            status_payload = http_json(
                f"{self.graph_url}/{creation_id}",
                data={"fields": "status_code,status", "access_token": access_token},
            )
            status = str(status_payload.get("status_code") or "")
            if status == "FINISHED":
                break
            if status in {"ERROR", "EXPIRED"}:
                raise PublishError(
                    f"Instagram media processing failed: {status_payload.get('status') or status}"
                )
            time.sleep(2)
        if status != "FINISHED":
            raise PublishError(
                f"Instagram media processing timed out (last status: {status or 'unknown'})."
            )
        published = http_json(
            f"{self.graph_url}/{ig_user_id}/media_publish",
            method="POST",
            data={"creation_id": creation_id, "access_token": access_token},
        )
        media_id = str(published.get("id") or "")
        if not media_id:
            raise PublishError(f"Instagram did not return a media id: {published}")
        return {
            "provider": "instagram",
            "media_id": media_id,
            "creation_id": creation_id,
            "ig_user_id": ig_user_id,
            "video_url": video_url,
            "published_at": time.time(),
        }
