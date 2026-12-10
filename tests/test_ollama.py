"""Ollama adapter tests against a real local HTTP server."""

from __future__ import annotations

import threading

import pytest

from app.core.errors import (
    LlmBadResponse,
    LlmModelMissing,
    LlmTimeout,
    LlmUnavailable,
)
from app.llm.ollama import ChatMessage, OllamaClient
from tests.conftest import FakeOllama


def client(url: str, *, timeout: float = 5, retries: int = 0) -> OllamaClient:
    return OllamaClient(url, "qwen2.5:3b", timeout_s=timeout, retries=retries, num_predict=128)


def test_list_models_and_ready(fake_ollama: FakeOllama) -> None:
    llm = client(fake_ollama.url)
    assert llm.list_models() == ["qwen2.5:3b"]
    assert llm.model_present() is True
    llm.ensure_ready()


def test_chat_returns_content_and_options(fake_ollama: FakeOllama) -> None:
    llm = client(fake_ollama.url)
    reply = llm.chat([ChatMessage("user", "hello")])
    assert "MAHI" in reply.content
    assert reply.total_duration_s == 1.0
    payload = fake_ollama.requests[-1]
    assert payload["stream"] is False
    assert payload["format"] == "json"
    assert payload["options"]["num_ctx"] == 4096
    assert payload["options"]["num_predict"] == 128
    assert payload["keep_alive"] == "5m"


def test_missing_model_is_actionable(fake_ollama: FakeOllama) -> None:
    llm = OllamaClient(fake_ollama.url, "missing:1b", timeout_s=5, retries=0)
    with pytest.raises(LlmModelMissing) as excinfo:
        llm.ensure_ready()
    assert "ollama pull missing:1b" in (excinfo.value.hint or "")


def test_http_404_maps_to_model_missing() -> None:
    server = FakeOllama(chat_404_times=1).start()
    try:
        llm = client(server.url)
        with pytest.raises(LlmModelMissing):
            llm.chat([ChatMessage("user", "hello")])
    finally:
        server.stop()


def test_connection_refused_is_graceful() -> None:
    llm = OllamaClient("http://127.0.0.1:1", "qwen2.5:3b", timeout_s=1, retries=0)
    with pytest.raises(LlmUnavailable) as excinfo:
        llm.chat([ChatMessage("user", "hello")])
    assert "Cannot reach Ollama" in excinfo.value.message


def test_timeout_is_graceful() -> None:
    server = FakeOllama(delay_s=1.5).start()
    try:
        llm = client(server.url, timeout=0.3)
        with pytest.raises(LlmTimeout):
            llm.chat([ChatMessage("user", "hello")])
    finally:
        server.stop()


def test_invalid_json_response_is_graceful() -> None:
    server = FakeOllama(raw_body_times=1).start()
    try:
        llm = client(server.url)
        with pytest.raises(LlmBadResponse) as excinfo:
            llm.chat([ChatMessage("user", "hello")])
        assert "not valid JSON" in excinfo.value.message
    finally:
        server.stop()


def test_retries_on_server_error() -> None:
    server = FakeOllama(http_500_times=1).start()
    try:
        llm = client(server.url, retries=1)
        reply = llm.chat([ChatMessage("user", "hello")])
        assert reply.content
        assert len(server.requests) == 2
    finally:
        server.stop()


def test_one_request_at_a_time() -> None:
    server = FakeOllama(delay_s=0.2).start()
    try:
        llm = client(server.url)
        threads = [
            threading.Thread(target=lambda: llm.chat([ChatMessage("user", "hi")]))
            for _ in range(3)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert server.max_active == 1
    finally:
        server.stop()


def test_empty_prompt_rejected(fake_ollama: FakeOllama) -> None:
    llm = client(fake_ollama.url)
    with pytest.raises(LlmBadResponse):
        llm.chat([])
