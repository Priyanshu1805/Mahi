"""Windows-first local automation with explicit allow-lists and confirmations.

No shell is used. Commands and apps must be allow-listed, file operations stay
inside PathGuard roots, and every mutating action needs confirmation.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.errors import ApprovalRequired, AutomationError, UsageError
from app.security.paths import PathGuard


@dataclass(frozen=True)
class CommandResult:
    argv: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "argv": list(self.argv),
            "returncode": self.returncode,
            "stdout": self.stdout,
            "stderr": self.stderr,
        }


class WindowsAutomation:
    def __init__(
        self,
        guard: PathGuard,
        *,
        allowed_apps: Sequence[str] = (),
        allowed_commands: Sequence[str] = (),
        timeout_s: int = 120,
    ) -> None:
        self.guard = guard
        self.allowed_apps = {str(item).strip().lower() for item in allowed_apps if str(item).strip()}
        self.allowed_commands = {
            str(item).strip().lower() for item in allowed_commands if str(item).strip()
        }
        self.timeout_s = timeout_s

    @property
    def is_windows(self) -> bool:
        return os.name == "nt"

    def status(self) -> dict[str, Any]:
        return {
            "platform": "windows" if self.is_windows else os.name,
            "allowed_apps": sorted(self.allowed_apps),
            "allowed_commands": sorted(self.allowed_commands),
            "timeout_seconds": self.timeout_s,
            "note": "Commands run without a shell; mutating actions require confirmation.",
        }

    # --------------------------------------------------------------- apps
    def open_app(
        self,
        name: str,
        *,
        arguments: Sequence[str] = (),
        confirm: bool = False,
    ) -> dict[str, Any]:
        app = Path(str(name)).name.lower()
        if app not in self.allowed_apps:
            raise AutomationError(
                f"App '{name}' is not in automation.allowed_apps.",
                hint="Add it to config/config.toml only if you trust it.",
            )
        if not confirm:
            raise ApprovalRequired(
                "Opening an app needs explicit confirmation.",
                hint="Re-run with --yes after reviewing the app and arguments.",
            )
        executable = shutil.which(app)
        if executable is None:
            raise AutomationError(f"App '{name}' was not found on PATH.")
        argv = [executable, *[str(item) for item in arguments]]
        try:
            process = subprocess.Popen(argv, shell=False)
        except OSError as exc:
            raise AutomationError(f"Could not open '{name}': {exc}") from exc
        return {"app": app, "pid": process.pid, "argv": argv}

    # ------------------------------------------------------------ commands
    def run_command(
        self,
        argv: Sequence[str],
        *,
        confirm: bool = False,
        cwd: str | Path | None = None,
    ) -> CommandResult:
        if not argv:
            raise UsageError("A command needs at least one argument.")
        if not confirm:
            raise ApprovalRequired(
                "Running a command needs explicit confirmation.",
                hint="Re-run with --yes after reviewing the command.",
            )
        program = Path(str(argv[0])).name.lower()
        if program not in self.allowed_commands:
            raise AutomationError(
                f"Command '{program}' is not in automation.allowed_commands.",
                hint="Add it to config/config.toml only if you trust it.",
            )
        executable = shutil.which(str(argv[0]))
        if executable is None:
            raise AutomationError(f"Command '{argv[0]}' was not found on PATH.")
        workdir = self.guard.resolve(cwd) if cwd else self.guard.roots[0]
        if not workdir.is_dir():
            raise AutomationError(f"Working directory does not exist: {workdir}")
        try:
            completed = subprocess.run(
                [executable, *[str(item) for item in argv[1:]]],
                capture_output=True,
                text=True,
                timeout=self.timeout_s,
                shell=False,
                cwd=str(workdir),
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise AutomationError(f"Command timed out after {self.timeout_s}s.") from exc
        return CommandResult(
            argv=tuple(str(item) for item in argv),
            returncode=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
        )

    # --------------------------------------------------------------- files
    def copy(self, source: str | Path, destination: str | Path, *, confirm: bool = False) -> Path:
        if not confirm:
            raise ApprovalRequired("Copying a file needs confirmation.")
        src = self.guard.resolve(source, must_exist=True)
        dst = self.guard.resolve(destination)
        if dst.is_dir():
            dst = dst / src.name
        if dst.exists():
            raise AutomationError(f"Refusing to overwrite: {dst.name}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        return dst

    def move(self, source: str | Path, destination: str | Path, *, confirm: bool = False) -> Path:
        if not confirm:
            raise ApprovalRequired("Moving a file needs confirmation.")
        src = self.guard.resolve(source, must_exist=True)
        dst = self.guard.resolve(destination)
        if dst.is_dir():
            dst = dst / src.name
        if dst.exists():
            raise AutomationError(f"Refusing to overwrite: {dst.name}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        return dst

    def delete(self, target: str | Path, *, confirm: bool = False) -> Path:
        if not confirm:
            raise ApprovalRequired("Deleting a file needs confirmation.")
        path = self.guard.resolve(target, must_exist=True)
        if path.is_dir():
            raise AutomationError("Directory deletion is not supported; remove files individually.")
        path.unlink()
        return path

    def list_dir(self, target: str | Path = ".") -> list[dict[str, Any]]:
        path = self.guard.resolve(target)
        if not path.is_dir():
            raise AutomationError(f"Not a directory: {path}")
        rows = []
        for item in sorted(path.iterdir()):
            rows.append(
                {
                    "name": item.name,
                    "path": str(item),
                    "is_dir": item.is_dir(),
                    "size": item.stat().st_size if item.is_file() else 0,
                }
            )
        return rows
