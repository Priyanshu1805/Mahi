"""End-to-end voice turn tests with fake mic, STT, LLM, and Piper."""

from __future__ import annotations

import wave
from pathlib import Path

import pytest

from app.core.errors import SttError
from app.llm.ollama import LlmReply
from app.security.paths import PathGuard
from app.voice.conversation import VoiceConversation, classify_command
from app.voice.listener import WakeWordDetector
from app.voice.stt import Transcript


def write_wav(path: Path, frames: int = 1600) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(b"\x00\x00" * frames)
    return path


class FakeTTS:
    available = True

    @classmethod
    def from_settings(cls, _settings):
        return cls()

    def status(self):
        return {"backend": "fake", "available": True, "languages": ["en", "hi"]}

    def languages(self):
        return ["en", "hi"]

    def synthesize(self, text, output, language="auto"):
        assert text.strip()
        return write_wav(Path(output), frames=len(text))


class FakeSTT:
    name = "fake"
    available = True

    def __init__(self, text: str) -> None:
        self.text = text
        self.calls = 0

    def status(self):
        return {"backend": self.name, "available": True}

    def transcribe(self, _audio, _language="auto"):
        self.calls += 1
        return Transcript(self.text, "en", self.name)


class FakeSource:
    available = True

    def __init__(self) -> None:
        self.records = 0

    def record(self, _seconds, output):
        self.records += 1
        return write_wav(Path(output))


class FakeListener:
    def __init__(self, text: str) -> None:
        self.source = FakeSource()
        self.detector = WakeWordDetector(("hey mahi", "mahi", "friday"))
        self.keep_audio = False
        self.stt = FakeSTT(text)

    @property
    def available(self):
        return True

    def status(self):
        return {"available": True, "audio": {"available": True}, "stt": self.stt.status()}


class FakeOrchestrator:
    def __init__(self, settings, text: str, answer: str = "I can help with that.") -> None:
        self.settings = settings
        self.stt = FakeSTT(text)
        self.listener = FakeListener(text)
        self.listener.stt = self.stt
        self.guard = PathGuard(settings.allowed_roots)
        self.answer = answer
        self.commands: list[str] = []

    def voice_answer(self, command: str) -> str:
        self.commands.append(command)
        return self.answer


@pytest.fixture()
def fake_tts(monkeypatch):
    monkeypatch.setattr("app.voice.conversation.MultiVoiceTTS", FakeTTS)


def test_full_turn_from_audio(settings, tmp_path, fake_tts) -> None:
    orchestrator = FakeOrchestrator(settings, "Hey MAHI what can you do")
    audio = write_wav(tmp_path / "input.wav")
    result = VoiceConversation(orchestrator).from_audio(audio)
    assert result.wake is not None
    assert result.wake["word"] == "hey mahi"
    assert result.command == "what can you do"
    assert result.intent == "question"
    assert result.response == "I can help with that."
    assert Path(result.response_audio).is_file()
    assert orchestrator.commands == ["what can you do"]
    assert any(step["step"] == "text_to_speech" for step in result.steps)


def test_turn_requires_wake_word(settings, tmp_path, fake_tts) -> None:
    orchestrator = FakeOrchestrator(settings, "just talking")
    with pytest.raises(SttError, match="wake word"):
        VoiceConversation(orchestrator).from_audio(write_wav(tmp_path / "input.wav"))


def test_turn_can_allow_missing_wake(settings, tmp_path, fake_tts) -> None:
    orchestrator = FakeOrchestrator(settings, "make a reel about coffee")
    result = VoiceConversation(orchestrator).from_audio(
        write_wav(tmp_path / "input.wav"), require_wake=False
    )
    assert result.wake is None
    assert result.command == "make a reel about coffee"
    assert result.intent == "create_reel"


def test_wake_only_does_not_call_llm(settings, tmp_path, fake_tts) -> None:
    orchestrator = FakeOrchestrator(settings, "Hey MAHI")
    result = VoiceConversation(orchestrator).from_audio(write_wav(tmp_path / "input.wav"))
    assert result.command == ""
    assert result.response == "Yes, I'm listening."
    assert orchestrator.commands == []


def test_microphone_turn_records_and_cleans_up(settings, fake_tts) -> None:
    orchestrator = FakeOrchestrator(settings, "MAHI tell me a joke")
    result = VoiceConversation(orchestrator).from_microphone(seconds=0.2)
    assert orchestrator.listener.source.records == 1
    assert result.steps[0]["step"] == "microphone"
    assert result.response == "I can help with that."
    assert not list((settings.data_dir / "voice-tests").glob("input-*.wav"))


def test_command_classifier() -> None:
    assert classify_command("Hey MAHI make a reel") == "create_reel"
    assert classify_command("remember my font") == "remember"
    assert classify_command("") == "wake_only"
    assert classify_command("what is the weather") == "question"


class FakeLLM:
    def __init__(self, answer: str) -> None:
        self.answer = answer
        self.messages = None
        self.kwargs = None
        self.num_predict = 512
        self.context_length = 4096

    def chat(self, messages, **kwargs):
        self.messages = messages
        self.kwargs = kwargs
        return LlmReply(self.answer, "fake", {})


def test_orchestrator_voice_answer_uses_non_json_short_reply(settings) -> None:
    from app.core.orchestrator import Orchestrator

    llm = FakeLLM("I can make a local reel.")
    orchestrator = Orchestrator(settings, llm=llm)
    answer = orchestrator.voice_answer("Hey MAHI make a reel")
    assert answer == "I can make a local reel."
    assert llm.kwargs["json_mode"] is False
    assert "Hindi" in llm.messages[1].content or "English" in llm.messages[1].content


def test_orchestrator_voice_answer_empty_command(settings) -> None:
    from app.core.orchestrator import Orchestrator

    llm = FakeLLM("unused")
    orchestrator = Orchestrator(settings, llm=llm)
    assert orchestrator.voice_answer("") == "Yes, I'm listening."
    assert llm.messages is None
