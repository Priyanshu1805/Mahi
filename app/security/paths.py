"""Path sandbox: all file access must stay inside configured MAHI folders."""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

from app.core.errors import PathViolation


class PathGuard:
    """Resolve and validate paths against an allow-list of roots.

    Traversal (`..`), symlinks escaping the roots, and absolute paths outside
    the roots are rejected before any file operation happens.
    """

    def __init__(self, roots: Iterable[Path]) -> None:
        self.roots = tuple(Path(r).expanduser().resolve() for r in roots)

    def is_within(self, path: Path) -> bool:
        resolved = os.path.normcase(str(Path(path).expanduser().resolve()))
        for root in self.roots:
            root_text = os.path.normcase(str(root))
            prefix = root_text if root_text.endswith(os.sep) else root_text + os.sep
            if resolved == root_text or resolved.startswith(prefix):
                return True
        return False

    def resolve(self, candidate: str | Path, *, must_exist: bool = False) -> Path:
        raw = str(candidate).strip()
        if not raw:
            raise PathViolation("Empty path is not allowed.")
        if "\x00" in raw:
            raise PathViolation("Path contains a null byte.")

        if not self.roots:
            raise PathViolation("No allowed MAHI folders are configured.")
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = self.roots[0] / path
        resolved = path.resolve()

        if not self.is_within(resolved):
            roots = ", ".join(str(r) for r in self.roots)
            raise PathViolation(
                f"Path '{candidate}' is outside the allowed MAHI folders.",
                hint=f"Allowed roots: {roots}. Put the file in input/ or set "
                "safety.extra_allowed_paths in config/config.toml.",
            )
        if must_exist and not resolved.exists():
            raise PathViolation(
                f"Path '{candidate}' does not exist.",
                hint="Check the spelling or copy the file into input/.",
            )
        return resolved

    def resolve_input(self, candidate: str | Path) -> Path:
        resolved = self.resolve(candidate, must_exist=True)
        if not resolved.is_file():
            raise PathViolation(f"'{candidate}' is not a file.")
        return resolved

    def resolve_output_dir(self, task_dir: str | Path) -> Path:
        resolved = self.resolve(task_dir)
        resolved.mkdir(parents=True, exist_ok=True)
        return resolved

    def unique_path(self, target: Path, *, suffix: str = "") -> Path:
        """Return a non-existing sibling path; never overwrites an existing file."""
        target = Path(target)
        if suffix and target.suffix != suffix:
            target = target.with_suffix(suffix)
        if not target.exists():
            return target
        stem, ext = target.stem, target.suffix
        for index in range(1, 10_000):
            candidate = target.with_name(f"{stem}_{index}{ext}")
            if not candidate.exists():
                return candidate
        raise PathViolation(f"Could not find a free output name for {target.name}.")
