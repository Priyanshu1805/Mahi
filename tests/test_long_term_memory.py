"""Long-term memory persistence and retrieval."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.core.errors import UsageError
from app.memory.db import Database
from app.memory.long_term import MemoryStore


@pytest.fixture()
def memory(tmp_path: Path) -> MemoryStore:
    return MemoryStore(Database(tmp_path / "mahi.db"))


def test_remember_list_and_forget(memory: MemoryStore) -> None:
    saved = memory.remember("Priyanshu prefers Hindi voiceovers.", tags=["voice", "language"])
    assert saved.id == 1
    assert memory.list()[0].text.startswith("Priyanshu")
    memory.forget(saved.id)
    assert memory.list() == []


def test_recall_ranks_overlap(memory: MemoryStore) -> None:
    memory.remember("The RTX 3050 has 6 GB VRAM.", tags=["gpu"])
    memory.remember("Use vertical 720p for Instagram reels.", tags=["video"])
    rows = memory.recall("gpu vram")
    assert rows
    assert "RTX" in rows[0].text
    assert rows[0].last_used_at is not None


def test_hindi_text_is_stored(memory: MemoryStore) -> None:
    saved = memory.remember("मुझे हिंदी वॉइसओवर पसंद है।", tags=["हिंदी"])
    assert "हिंदी" in memory.recall("वॉइसओवर")[0].text
    assert saved.kind == "fact"


def test_empty_and_unknown_ids_are_rejected(memory: MemoryStore) -> None:
    with pytest.raises(UsageError):
        memory.remember("   ")
    with pytest.raises(UsageError):
        memory.get(999)
    with pytest.raises(UsageError):
        memory.forget(999)
