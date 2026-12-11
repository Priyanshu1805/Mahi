"""End-to-end local voice turn: audio -> STT -> wake/command -> LLM -> Piper."""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.errors import DependencyError, LlmBadResponse, SttError, TtsError
from app.voice.stt import detect_language
from app.voice.tts import MultiVoiceTTS

Progress = Callable[[str], None]

_FACTORY = re.compile(r"\b(reel|reels|video|short|shorts|factory|बनाओ|वीडियो|रील)\b", re.IGNORECASE)
_REMEMBER = re.compile(r"\b(remember|yaad|याद)\b", re.IGNORECASE)


def classify_command(command: str) -> str:
    if _FACTORY.search(command):
        return "create_reel"
    if _REMEMBER.search(command):
        return "remember"
    if not command.strip():
        return "wake_only"
    return "question"


@dataclass(frozen=True)
class VoiceTurnResult:
    transcript: dict[str, Any]
    wake: dict[str, Any] | None
    command: str
    intent: str
    response: str
    language: str
    response_audio: str
    steps: tuple[dict[str, str], ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "transcript": self.transcript,
            "wake": self.wake,
            "command": self.command,
            "intent": self.intent,
            "response": self.response,
            "language": self.language,
            "response_audio": self.response_audio,
            "steps": list(self.steps),
            "success": True,
        }


class VoiceConversation:
    def __init__(self, orchestrator: Any, *, progress: Progress | None = None) -> None:
        self.orchestrator = orchestrator
        self.progress = progress or (lambda _message: None)

    def from_audio(
        self,
        audio: Path,
        *,
        language: str = "auto",
        require_wake: bool = True,
        speak: bool = True,
        output_dir: Path | None = None,
    ) -> VoiceTurnResult:
        if not audio.is_file():
            raise SttError(f"Audio file not found: {audio}")
        steps: list[dict[str, str]] = [
            {"step": "audio", "status": "ok", "detail": str(audio)},
        ]
        self.progress("Transcribing audio locally...")
        transcript = self.orchestrator.stt.transcribe(audio, language)
        steps.append(
            {"step": "speech_to_text", "status": "ok", "detail": f"{transcript.backend}: {transcript.text}"}
        )
        wake = self.orchestrator.listener.detector.detect(transcript.text)
        if require_wake and wake is None:
            raise SttError(
                "The recording did not contain a wake word.",
                hint="Say 'Hey MAHI' or 'MAHI' followed by the command, then try again.",
            )
        command = wake.command if wake else transcript.text.strip()
        steps.append(
            {
                "step": "wake_word",
                "status": "ok" if wake else "skipped",
                "detail": wake.word if wake else "wake requirement disabled",
            }
        )
        intent = classify_command(command)
        steps.append({"step": "command_understanding", "status": "ok", "detail": intent})
        self.progress("Generating a short spoken response...")
        response = self.orchestrator.voice_answer(command) if command else "Yes, I'm listening."
        if not response.strip():
            raise LlmBadResponse("The local model returned an empty voice response.")
        steps.append({"step": "response_text", "status": "ok", "detail": response})
        response_audio = ""
        if speak:
            tts = MultiVoiceTTS.from_settings(self.orchestrator.settings)
            if not tts.available:
                raise TtsError(
                    "Piper TTS is not configured, so MAHI cannot speak the response.",
                    hint="Run 'mahi voice setup --yes' or configure [voice.models] en/hi.",
                )
            directory = output_dir or (self.orchestrator.settings.data_dir / "voice-tests")
            directory.mkdir(parents=True, exist_ok=True)
            destination = self.orchestrator.guard.unique_path(
                directory / f"response-{uuid.uuid4().hex[:10]}.wav"
            )
            self.progress("Synthesizing the response with Piper...")
            produced = tts.synthesize(response, destination, language=language)
            response_audio = str(produced)
            steps.append({"step": "text_to_speech", "status": "ok", "detail": str(produced)})
        return VoiceTurnResult(
            transcript=transcript.as_dict(),
            wake=wake.as_dict() if wake else None,
            command=command,
            intent=intent,
            response=response,
            language=detect_language(transcript.text, transcript.language),
            response_audio=response_audio,
            steps=tuple(steps),
        )

    def from_microphone(
        self,
        *,
        seconds: float = 5.0,
        language: str = "auto",
        require_wake: bool = True,
        speak: bool = True,
        keep_audio: bool = False,
    ) -> VoiceTurnResult:
        source = self.orchestrator.listener.source
        if not source.available:
            raise DependencyError(
                "No microphone is ready.",
                hint="Install sounddevice, connect a microphone, and allow microphone access in Windows Settings.",
            )
        directory = self.orchestrator.settings.data_dir / "voice-tests"
        directory.mkdir(parents=True, exist_ok=True)
        recorded = directory / f"input-{uuid.uuid4().hex[:10]}.wav"
        self.progress(f"Recording {max(0.2, seconds):.1f}s from the microphone...")
        try:
            source.record(max(0.2, seconds), recorded)
            result = self.from_audio(
                recorded,
                language=language,
                require_wake=require_wake,
                speak=speak,
                output_dir=directory,
            )
            steps = ({"step": "microphone", "status": "ok", "detail": str(recorded)}, *result.steps)
            return VoiceTurnResult(
                transcript=result.transcript,
                wake=result.wake,
                command=result.command,
                intent=result.intent,
                response=result.response,
                language=result.language,
                response_audio=result.response_audio,
                steps=steps,
            )
        finally:
            if not keep_audio:
                recorded.unlink(missing_ok=True)
