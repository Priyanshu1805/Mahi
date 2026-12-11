"""Wake-word transcript gate tests."""

from __future__ import annotations

from app.voice.wake import WakeWordDetector


def test_detects_hey_mahi_and_command() -> None:
    match = WakeWordDetector().detect("Hey MAHI, make a reel about espresso")
    assert match is not None
    assert match.word == "hey mahi"
    assert match.command == "make a reel about espresso"


def test_detects_mahi_and_friday_aliases() -> None:
    detector = WakeWordDetector()
    assert detector.detect("MAHI open notepad").word == "mahi"
    assert detector.detect("Friday, start the factory").word == "friday"
    assert detector.detect("friday").command == ""


def test_does_not_match_inside_words() -> None:
    detector = WakeWordDetector()
    assert detector.detect("mahimahi is not a wake word") is None
    assert detector.detect("hello there") is None


def test_punctuation_and_case_are_normalised() -> None:
    match = WakeWordDetector().detect("...Hey, Mahi!  make a 30s reel...")
    assert match is not None
    assert match.command.startswith("make a 30s reel")


def test_custom_words_and_status() -> None:
    detector = WakeWordDetector(["computer"])
    assert detector.has_wake_word("Computer, status")
    assert detector.status()["words"] == ["computer"]
