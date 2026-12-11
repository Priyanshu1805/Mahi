"""Read/write the local .env file for API keys and optional overrides."""

from __future__ import annotations

import os
import re
from pathlib import Path

from app.core.errors import UsageError

# Only these keys may be written by setup. This prevents the dashboard or a
# setup request from injecting arbitrary environment variables.
WRITABLE_KEYS = {
    "PEXELS_API_KEY",
    "PIXABAY_API_KEY",
    "UNSPLASH_API_KEY",
    "MAHI_PUBLISH_WEBHOOK",
    "MAHI_PUBLISH_TOKEN",
}
_LINE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$")


def read_env(path: str | Path) -> dict[str, str]:
    target = Path(path)
    if not target.is_file():
        return {}
    values: dict[str, str] = {}
    for line in target.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _LINE.match(line)
        if not match:
            continue
        key = match.group(1)
        raw = match.group(2).strip()
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in {'"', "'"}:
            raw = raw[1:-1]
        values[key] = raw
    return values


def write_env_values(path: str | Path, values: dict[str, str]) -> Path:
    target = Path(path)
    unknown = sorted(set(values) - WRITABLE_KEYS)
    if unknown:
        raise UsageError(
            "Setup cannot write these environment keys: " + ", ".join(unknown)
        )
    for key, value in values.items():
        if "\n" in value or "\r" in value:
            raise UsageError(f"{key} contains a newline.")
    target.parent.mkdir(parents=True, exist_ok=True)
    lines = target.read_text(encoding="utf-8").splitlines() if target.is_file() else []
    pending = dict(values)
    output: list[str] = []
    for line in lines:
        match = _LINE.match(line)
        if match and match.group(1) in pending:
            key = match.group(1)
            output.append(f"{key}={pending.pop(key)}")
        else:
            output.append(line)
    if pending:
        if output and output[-1].strip():
            output.append("")
        output.append("# Written by MAHI setup. Do not commit this file.")
        for key in sorted(pending):
            output.append(f"{key}={pending[key]}")
    text = "\n".join(output).rstrip() + "\n"
    target.write_text(text, encoding="utf-8")
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return target


def apply_env_file(path: str | Path) -> dict[str, str]:
    values = read_env(path)
    for key, value in values.items():
        if key in WRITABLE_KEYS:
            os.environ.setdefault(key, value)
    return {key: "***" if value else "" for key, value in values.items()}


def masked(values: dict[str, str]) -> dict[str, str]:
    return {
        key: ("***" if value else "")
        for key, value in values.items()
        if key in WRITABLE_KEYS
    }
