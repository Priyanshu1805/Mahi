"""Wake-word matching on a transcript.

Audio keyword spotting is provided by the STT backend; this module is the
deterministic gate that decides whether a transcript was addressed to MAHI.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

DEFAULT_WAKE_WORDS = ("hey mahi", "mahi", "friday")


def _normalise(text: str) -> str:
    cleaned = re.sub(r"[^\w\s]", " ", str(text).lower())
    return " ".join(cleaned.split())


@dataclass(frozen=True)
class WakeMatch:
    word: str
    command: str
    raw: str

    def as_dict(self) -> dict[str, str]:
        return {"word": self.word, "command": self.command, "raw": self.raw}


class WakeWordDetector:
    def __init__(self, words: tuple[str, ...] | list[str] = DEFAULT_WAKE_WORDS) -> None:
        cleaned = []
        for word in words:
            normalised = _normalise(word)
            if normalised and normalised not in cleaned:
                cleaned.append(normalised)
        if not cleaned:
            cleaned = list(DEFAULT_WAKE_WORDS)
        # Longest first so "hey mahi" wins over "mahi" at the same position.
        self.words = tuple(sorted(cleaned, key=len, reverse=True))

    def detect(self, transcript: str) -> WakeMatch | None:
        raw = str(transcript or "").strip()
        text = _normalise(raw)
        if not text:
            return None
        for word in self.words:
            if word == "friday":
                pattern = rf"^(?:hey\s+|ok\s+)?{re.escape(word)}(?:\s|$)"
            else:
                pattern = rf"(?:^|\s){re.escape(word)}(?:\s|$)"
            match = re.search(pattern, text)
            if match:
                command = text[match.end() :].strip()
                return WakeMatch(word=word, command=command, raw=raw)
        return None

    def has_wake_word(self, transcript: str) -> bool:
        return self.detect(transcript) is not None

    def status(self) -> dict[str, object]:
        return {
            "words": list(self.words),
            "mode": "transcript gate (STT must provide text)",
        }
