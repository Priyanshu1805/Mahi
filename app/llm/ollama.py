"""Ollama adapter over the local HTTP API using only the standard library."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from app.core.errors import (
    LlmBadResponse,
    LlmModelMissing,
    LlmTimeout,
    LlmUnavailable,
)
from app.core.resources import exclusive_compute

# One model request at a time keeps the 8 GB target machine responsive.
_LLM_LOCK = threading.Lock()


@dataclass(frozen=True)
class ChatMessage:
    role: str
    content: str

    def as_dict(self) -> dict[str, str]:
        return {"role": self.role, "content": self.content}


@dataclass(frozen=True)
class LlmReply:
    content: str
    model: str
    raw: dict[str, Any]

    @property
    def total_duration_s(self) -> float | None:
        nanos = self.raw.get("total_duration")
        return round(nanos / 1e9, 2) if isinstance(nanos, (int, float)) else None


class OllamaClient:
    def __init__(
        self,
        base_url: str = "http://127.0.0.1:11434",
        model: str = "qwen2.5:3b",
        *,
        timeout_s: float = 120.0,
        retries: int = 1,
        context_length: int = 4096,
        keep_alive: str = "5m",
        num_predict: int = 512,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_s = timeout_s
        self.retries = max(0, retries)
        self.context_length = context_length
        self.keep_alive = keep_alive
        self.num_predict = num_predict
        self._sleeper = sleeper

    # ------------------------------------------------------------- helpers
    def _request(self, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST" if data else "GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                body = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            if exc.code == 404:
                raise LlmModelMissing(
                    f"Ollama reports model '{self.model}' is not installed.",
                    hint=f"Run: ollama pull {self.model}",
                ) from exc
            raise LlmUnavailable(
                f"Ollama returned HTTP {exc.code} for {path}: {detail}",
                hint="Check 'ollama list' and the MAHI llm.model setting.",
            ) from exc
        except TimeoutError as exc:
            raise LlmTimeout(
                f"Ollama did not answer within {self.timeout_s:.0f}s.",
                hint="Use a smaller model or raise llm.timeout_seconds in config/config.toml.",
            ) from exc
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            raise LlmUnavailable(
                f"Cannot reach Ollama at {self.base_url}: {reason}",
                hint="Start Ollama (ollama serve) and confirm llm.base_url in config/config.toml.",
            ) from exc
        try:
            return json.loads(body)
        except json.JSONDecodeError as exc:
            raise LlmBadResponse(
                "Ollama returned a response that is not valid JSON.",
                hint="Check the Ollama log; restart the service if it is unhealthy.",
            ) from exc

    def _with_retries(self, operation: Callable[[], Any]) -> Any:
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                return operation()
            except LlmTimeout:
                raise
            except (LlmUnavailable, LlmBadResponse) as exc:
                last = exc
                if attempt < self.retries:
                    self._sleeper(1.5 * (attempt + 1))
                    continue
                raise
        raise last  # pragma: no cover - defensive

    # -------------------------------------------------------------- public
    def list_models(self) -> list[str]:
        payload = self._with_retries(lambda: self._request("/api/tags"))
        models = payload.get("models")
        if not isinstance(models, list):
            raise LlmBadResponse(
                "Ollama /api/tags did not return a model list.",
                hint="Restart Ollama and try 'mahi doctor' again.",
            )
        names: list[str] = []
        for entry in models:
            if isinstance(entry, dict) and isinstance(entry.get("name"), str):
                names.append(entry["name"])
        return sorted(names)

    def is_available(self) -> tuple[bool, str]:
        try:
            models = self.list_models()
        except LlmUnavailable as exc:
            return False, exc.message
        if not models:
            return False, "Ollama is running but no models are installed."
        return True, f"Ollama reachable, {len(models)} model(s) installed."

    def model_present(self, models: Sequence[str] | None = None) -> bool:
        available = list(models) if models is not None else self.list_models()
        if self.model in available:
            return True
        base = self.model.split(":")[0]
        return any(name.split(":")[0] == base for name in available)

    def ensure_ready(self) -> None:
        models = self.list_models()
        if not models:
            raise LlmModelMissing(
                "Ollama is running but no models are installed.",
                hint=f"Run: ollama pull {self.model}",
            )
        if not self.model_present(models):
            raise LlmModelMissing(
                f"Model '{self.model}' is not installed in Ollama.",
                hint=f"Run: ollama pull {self.model}",
            )

    def chat(
        self,
        messages: Sequence[ChatMessage],
        *,
        json_mode: bool = True,
        temperature: float = 0.3,
        num_predict: int | None = None,
        model: str | None = None,
    ) -> LlmReply:
        if not messages:
            raise LlmBadResponse("Refusing to call the model with an empty prompt.")
        chosen = model or self.model
        payload: dict[str, Any] = {
            "model": chosen,
            "messages": [m.as_dict() for m in messages],
            "stream": False,
            "keep_alive": self.keep_alive,
            "options": {
                "temperature": temperature,
                "num_ctx": self.context_length,
                "num_predict": num_predict or self.num_predict,
            },
        }
        if json_mode:
            payload["format"] = "json"

        if not _LLM_LOCK.acquire(timeout=self.timeout_s):
            raise LlmTimeout(
                "Another model request is still running.",
                hint="MAHI runs one model call at a time by default on 8 GB machines.",
            )
        try:
            try:
                with exclusive_compute(timeout_s=self.timeout_s):
                    response = self._with_retries(lambda: self._request("/api/chat", payload))
            except TimeoutError as exc:
                raise LlmTimeout(
                    "A video render is still using the machine.",
                    hint="MAHI runs one heavy job at a time on 8 GB machines; retry when the render finishes.",
                ) from exc
        finally:
            _LLM_LOCK.release()

        message = response.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise LlmBadResponse(
                "Ollama returned an empty model response.",
                hint="Try a shorter prompt or a smaller model for this machine.",
            )
        return LlmReply(content=content.strip(), model=chosen, raw=response)
