"""Small, dependency-free TOML writer for setup-managed settings.

Only the keys MAHI setup owns are changed. Comments and unrelated settings stay
intact, so an existing user configuration is not rewritten wholesale.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

_SECTION = re.compile(r"^\s*\[([^\]]+)\]\s*$")
_KEY = re.compile(r"^\s*([A-Za-z0-9_.-]+)\s*=")


def _find_section(lines: list[str], section: str) -> tuple[int, int] | None:
    start = None
    for index, line in enumerate(lines):
        match = _SECTION.match(line)
        if match:
            if start is not None:
                return start, index
            if match.group(1).strip() == section:
                start = index
    if start is not None:
        return start, len(lines)
    return None


def _set_key(lines: list[str], section: str, key: str, value: str) -> None:
    rendered = f"{key} = {json.dumps(str(value), ensure_ascii=False)}\n"
    bounds = _find_section(lines, section)
    if bounds is None:
        if lines and lines[-1].strip():
            lines.append("\n")
        lines.append(f"[{section}]\n")
        lines.append(rendered)
        return
    start, end = bounds
    for index in range(start + 1, end):
        match = _KEY.match(lines[index])
        if match and match.group(1) == key:
            lines[index] = rendered
            return
    insert_at = end
    while insert_at > start + 1 and not lines[insert_at - 1].strip():
        insert_at -= 1
    lines.insert(insert_at, rendered)


def update_toml(path: str | Path, sections: dict[str, dict[str, str]]) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    lines = target.read_text(encoding="utf-8").splitlines(keepends=True) if target.is_file() else []
    for section, values in sections.items():
        for key, value in values.items():
            _set_key(lines, section, key, value)
    text = "".join(lines)
    if not text.endswith("\n"):
        text += "\n"
    temp = target.with_suffix(target.suffix + ".tmp")
    temp.write_text(text, encoding="utf-8")
    os.replace(temp, target)
    return target


def update_voice_config(
    path: str | Path,
    *,
    vosk_en: str = "",
    vosk_hi: str = "",
    whisper_bin: str = "",
    whisper_model: str = "",
    piper_bin: str = "",
    piper_model: str = "",
    piper_en: str = "",
    piper_hi: str = "",
    stt_backend: str = "auto",
) -> Path:
    voice = {"stt_backend": stt_backend}
    for key, value in {
        "vosk_model_en": vosk_en,
        "vosk_model_hi": vosk_hi,
        "whisper_bin": whisper_bin,
        "whisper_model": whisper_model,
        "piper_bin": piper_bin,
        "piper_model": piper_model or piper_en,
    }.items():
        if value:
            voice[key] = value
    voices = {}
    if piper_en:
        voices["en"] = piper_en
    if piper_hi:
        voices["hi"] = piper_hi
    sections = {"voice": voice}
    if voices:
        sections["voice.models"] = voices
    return update_toml(path, sections)
