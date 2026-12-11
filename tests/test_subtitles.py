"""Subtitle generation tests (script-based, no fake transcription)."""

from __future__ import annotations

import itertools

import pytest

from app.core.errors import UsageError, VideoError
from app.video.subtitles import (
    Cue,
    build_cues,
    format_timestamp,
    parse_srt,
    render_srt,
    split_script,
    to_vtt,
    write_srt,
)


def test_timestamp_format() -> None:
    assert format_timestamp(0) == "00:00:00,000"
    assert format_timestamp(3723.5) == "01:02:03,500"
    with pytest.raises(UsageError):
        format_timestamp(-1)


def test_split_script_keeps_sentences() -> None:
    chunks = split_script("One short line. Another short line!")
    assert chunks == ["One short line.", "Another short line!"]


def test_split_script_wraps_long_sentences() -> None:
    long_sentence = "word " * 60
    chunks = split_script(long_sentence, max_chars=40)
    assert len(chunks) > 1
    assert all(len(chunk) <= 40 for chunk in chunks)


def test_empty_script_rejected() -> None:
    with pytest.raises(UsageError):
        build_cues("   ", 10)


def test_cues_cover_duration_without_overlap() -> None:
    cues = build_cues("First line here. Second line follows. Third closes it.", 9.0)
    assert cues[0].start_s == 0.0
    assert cues[-1].end_s == 9.0
    for previous, current in itertools.pairwise(cues):
        assert current.start_s >= previous.end_s


def test_srt_roundtrip(tmp_path) -> None:
    cues = build_cues("Sour espresso usually means your grind is off.", 4.0)
    path = write_srt(cues, tmp_path / "captions.srt")
    text = path.read_text(encoding="utf-8")
    assert text.startswith("1\n00:00:00,000 -->")
    parsed = parse_srt(text)
    assert len(parsed) == len(cues)
    assert parsed[0].text == cues[0].text


def test_overlapping_cues_rejected() -> None:
    cues = [Cue(1, 0, 5, "a"), Cue(2, 4, 6, "b")]
    with pytest.raises(VideoError):
        render_srt(cues)


def test_zero_length_cue_rejected() -> None:
    with pytest.raises(VideoError):
        render_srt([Cue(1, 2, 2, "a")])


def test_vtt_output() -> None:
    cues = build_cues("Short line.", 2.0)
    vtt = to_vtt(cues)
    assert vtt.startswith("WEBVTT")
    assert "-->" in vtt
    assert "," not in vtt.split("\n")[2]


def test_cues_fit_short_duration_with_long_script() -> None:
    script = " ".join(["This is a fairly long narration line."] * 12)
    cues = build_cues(script, 1.5)
    assert cues[0].start_s == 0.0
    assert cues[-1].end_s == 1.5
    for cue in cues:
        assert cue.end_s > cue.start_s
    for previous, current in itertools.pairwise(cues):
        assert current.start_s >= previous.end_s
