#!/usr/bin/env python3
"""Build the MAHI release ZIP and checksum without relying on a manual process."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
INCLUDE_ROOTS = (
    ".github",
    "app",
    "config",
    "docs",
    "tests",
    "scripts",
    "assets/library",
    "data",
    "input",
    "logs",
    "output",
)
INCLUDE_FILES = (
    ".env.example",
    ".gitattributes",
    ".gitignore",
    "AGENTS.md",
    "INSTALL-WINDOWS.txt",
    "INSTALL-GITHUB.md",
    "INSTALL-UPDATES.md",
    "MAHI_AI_Zero_Budget_Local_First_Build_Specification.pdf",
    "PROJECT_AUDIT.md",
    "README.md",
    "pyproject.toml",
    "requirements-dev.txt",
    "requirements.txt",
    "run_mahi.bat",
)
SKIP_PARTS = {"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"}
SKIP_SUFFIXES = {".pyc", ".pyo"}


def _version(root: Path) -> str:
    import tomllib

    try:
        data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
        return str((data.get("project") or {}).get("version") or "unknown")
    except (OSError, tomllib.TOMLDecodeError):
        return "unknown"


def _git_commit(root: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def collect_files(root: Path) -> list[Path]:
    root = root.resolve()
    files = [root / name for name in INCLUDE_FILES if (root / name).is_file()]
    for directory in INCLUDE_ROOTS:
        base = root / directory
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            if set(path.parts) & SKIP_PARTS or path.suffix in SKIP_SUFFIXES:
                continue
            if directory == "assets/library" and path.name != ".gitkeep":
                continue
            if directory in {"data", "input", "logs", "output"} and path.name != ".gitkeep":
                continue
            files.append(path)
    return sorted(set(files), key=lambda path: path.relative_to(root).as_posix())


def build_release(root: Path, out_dir: Path | None = None) -> dict[str, Any]:
    root = root.resolve()
    out_dir = (out_dir or root / "dist").resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    files = collect_files(root)
    archive_path = out_dir / "Mahi.zip"
    with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            archive.write(path, path.relative_to(root).as_posix())
    digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    checksum_path = out_dir / "Mahi.zip.sha256"
    checksum_path.write_text(f"{digest}  Mahi.zip\n", encoding="utf-8")
    manifest = {
        "name": "MAHI",
        "version": _version(root),
        "commit": _git_commit(root),
        "built_at": datetime.now(UTC).isoformat(),
        "file_count": len(files),
        "bytes": archive_path.stat().st_size,
        "sha256": digest,
        "files": [path.relative_to(root).as_posix() for path in files],
    }
    manifest_path = out_dir / "MANIFEST.json"
    manifest_path.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return {
        "archive": str(archive_path),
        "checksum": str(checksum_path),
        "manifest": str(manifest_path),
        **manifest,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build dist/Mahi.zip, checksum, and manifest.")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)
    result = build_release(args.root, args.out)
    print(f"Release: {result['archive']}")
    print(f"Files  : {result['file_count']}")
    print(f"Bytes  : {result['bytes']}")
    print(f"SHA-256: {result['sha256']}")
    print(f"Manifest: {result['manifest']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
