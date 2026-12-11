"""Git-based MAHI updates with a mandatory local backup before changing files."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tomllib
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

from app.core.config import Settings
from app.core.errors import ApprovalRequired, UpdateError

GitRunner = Callable[[Sequence[str], Path, int], subprocess.CompletedProcess[str]]
DependencyRunner = Callable[[Sequence[str], Path, int], subprocess.CompletedProcess[str]]

EXCLUDED_PARTS = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "node_modules",
    "models",
    "tools",
    "dist",
    "build",
    "cache",
    "data",
    "input",
    "logs",
    "output",
}
EXCLUDED_PATHS = {Path("assets/library")}
MAX_BACKUP_FILE_BYTES = 25 * 1024 * 1024


def _default_runner(argv: Sequence[str], cwd: Path, timeout: int) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        return subprocess.run(
            list(argv),
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            shell=False,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UpdateError(f"Could not run {argv[0]}: {exc}") from exc


def _short(commit: str) -> str:
    return commit[:12] if commit else ""


def _safe_remote_url(url: str) -> str:
    try:
        parsed = urlparse(url)
    except ValueError:
        return url
    if parsed.username or parsed.password:
        host = parsed.hostname or ""
        if parsed.port:
            host += f":{parsed.port}"
        parsed = parsed._replace(netloc=host)
    return urlunparse(parsed)


def _version_from_text(text: str) -> str:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return ""
    return str((data.get("project") or {}).get("version") or "")


def _version_from_file(path: Path) -> str:
    try:
        return _version_from_text(path.read_text(encoding="utf-8"))
    except OSError:
        return ""


@dataclass(frozen=True)
class UpdateInfo:
    repository: str
    remote: str
    branch: str
    current_branch: str = ""
    remote_url: str = ""
    local_commit: str = ""
    remote_commit: str = ""
    local_version: str = ""
    remote_version: str = ""
    behind: int = 0
    ahead: int = 0
    dirty: bool = False
    update_available: bool = False
    can_update: bool = False
    backup_dir: str = ""
    error: str = ""
    hint: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "repository": self.repository,
            "remote": self.remote,
            "branch": self.branch,
            "current_branch": self.current_branch,
            "remote_url": self.remote_url,
            "local_commit": self.local_commit,
            "remote_commit": self.remote_commit,
            "local_commit_short": _short(self.local_commit),
            "remote_commit_short": _short(self.remote_commit),
            "local_version": self.local_version,
            "remote_version": self.remote_version,
            "behind": self.behind,
            "ahead": self.ahead,
            "dirty": self.dirty,
            "update_available": self.update_available,
            "can_update": self.can_update,
            "backup_dir": self.backup_dir,
            "error": self.error,
            "hint": self.hint,
        }


@dataclass(frozen=True)
class DependencyStep:
    command: tuple[str, ...]
    status: str
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"command": list(self.command), "status": self.status, "detail": self.detail}


@dataclass(frozen=True)
class UpdateResult:
    status: str
    info: UpdateInfo
    backup: str = ""
    old_commit: str = ""
    new_commit: str = ""
    old_version: str = ""
    new_version: str = ""
    dependencies: tuple[DependencyStep, ...] = ()
    errors: tuple[str, ...] = ()
    restart_required: bool = False

    @property
    def ok(self) -> bool:
        return self.status in {"up_to_date", "updated"} and not self.errors

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "ok": self.ok,
            "backup": self.backup,
            "old_commit": self.old_commit,
            "new_commit": self.new_commit,
            "old_commit_short": _short(self.old_commit),
            "new_commit_short": _short(self.new_commit),
            "old_version": self.old_version,
            "new_version": self.new_version,
            "dependencies": [step.as_dict() for step in self.dependencies],
            "errors": list(self.errors),
            "restart_required": self.restart_required,
            "info": self.info.as_dict(),
        }


class BackupManager:
    """Create a small source/config ZIP before an update."""

    def __init__(self, root: Path, backup_dir: Path, *, keep: int = 5) -> None:
        self.root = Path(root).resolve()
        self.backup_dir = Path(backup_dir).resolve()
        self.keep = max(1, int(keep))

    def create(self, label: str = "before-update") -> Path:
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%SZ")
        target = self.backup_dir / f"mahi-{label}-{stamp}.zip"
        counter = 1
        while target.exists():
            target = self.backup_dir / f"mahi-{label}-{stamp}-{counter}.zip"
            counter += 1
        try:
            with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
                for path in self._files():
                    archive.write(path, path.relative_to(self.root).as_posix())
        except Exception as exc:
            target.unlink(missing_ok=True)
            raise UpdateError(
                f"Could not create the pre-update backup: {exc}",
                hint=f"Check write access to {self.backup_dir}.",
            ) from exc
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
        self.prune()
        return target

    def _files(self) -> list[Path]:
        files: list[Path] = []
        for path in sorted(self.root.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(self.root)
            if set(relative.parts) & EXCLUDED_PARTS:
                continue
            if any(relative.is_relative_to(excluded) for excluded in EXCLUDED_PATHS):
                continue
            if path.stat().st_size > MAX_BACKUP_FILE_BYTES:
                continue
            files.append(path)
        return files

    def prune(self) -> None:
        backups = sorted(
            self.backup_dir.glob("mahi-*.zip"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        for old in backups[self.keep :]:
            old.unlink(missing_ok=True)


class UpdateService:
    def __init__(
        self,
        settings: Settings,
        *,
        git_runner: GitRunner | None = None,
        dependency_runner: DependencyRunner | None = None,
        backup_manager: BackupManager | None = None,
    ) -> None:
        self.settings = settings
        self.root = settings.root.resolve()
        self.git_runner = git_runner or _default_runner
        self.dependency_runner = dependency_runner or _default_runner
        self.backup_manager = backup_manager or BackupManager(
            self.root,
            settings.update_backup_dir or self.root / "data" / "backups",
            keep=settings.update_backup_keep,
        )

    # ------------------------------------------------------------------ git
    def _git(self, *args: str, timeout: int = 120) -> subprocess.CompletedProcess[str]:
        if shutil.which("git") is None and self.git_runner is _default_runner:
            raise UpdateError(
                "Git is not installed or not on PATH.",
                hint="Install Git for Windows from https://git-scm.com/download/win and reopen PowerShell.",
            )
        completed = self.git_runner(["git", *args], self.root, timeout)
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout).strip().splitlines()
            raise UpdateError(
                f"git {' '.join(args)} failed: {detail[-1] if detail else 'unknown error'}",
                hint="Check the remote URL, internet connection, and git status.",
            )
        return completed

    def _try_git(self, *args: str, timeout: int = 120) -> tuple[subprocess.CompletedProcess[str] | None, str]:
        try:
            return self._git(*args, timeout=timeout), ""
        except UpdateError as exc:
            return None, exc.render()

    def _repo_root(self) -> Path:
        completed = self._git("rev-parse", "--show-toplevel")
        return Path(completed.stdout.strip()).resolve()

    def _local_version(self) -> str:
        return _version_from_file(self.root / "pyproject.toml")

    def _remote_version(self, ref: str) -> str:
        completed, _error = self._try_git("show", f"{ref}:pyproject.toml")
        if completed is None:
            return ""
        return _version_from_text(completed.stdout)

    def _remote_url(self, remote: str) -> str:
        completed = self._git("remote", "get-url", remote)
        return _safe_remote_url(completed.stdout.strip())

    def _current_branch(self) -> str:
        completed = self._git("rev-parse", "--abbrev-ref", "HEAD")
        return completed.stdout.strip()

    def _is_dirty(self) -> bool:
        completed = self._git("status", "--porcelain")
        return bool(completed.stdout.strip())

    def _count(self, left: str, right: str) -> int:
        completed = self._git("rev-list", "--count", f"{left}..{right}")
        try:
            return int(completed.stdout.strip() or 0)
        except ValueError:
            return 0

    # --------------------------------------------------------------- check
    def check(self) -> UpdateInfo:
        base = UpdateInfo(
            repository=str(self.root),
            remote=self.settings.update_remote,
            branch=self.settings.update_branch,
            backup_dir=str(self.backup_manager.backup_dir),
        )
        if not self.settings.update_enabled:
            return replace(
                base,
                error="Automatic updates are disabled in config.",
                hint="Set [update] enabled = true in config/config.toml.",
            )
        try:
            repo_root = self._repo_root()
        except UpdateError as exc:
            hint = exc.hint or ""
            if "not a git repository" in exc.message.lower():
                hint = (
                    "This folder is not a Git checkout. Clone the GitHub repository once, "
                    "then run mahi update. See INSTALL-GITHUB.md."
                )
            return replace(base, error=exc.message, hint=hint)
        if repo_root != self.root:
            return replace(
                base,
                repository=str(repo_root),
                error="The configured MAHI folder is not the root of the Git repository.",
                hint=f"Run MAHI from {repo_root}, or update [update] settings.",
            )
        try:
            remote_url = self._remote_url(self.settings.update_remote)
        except UpdateError as exc:
            return replace(
                base,
                error=f"Git remote '{self.settings.update_remote}' is not configured.",
                hint=(
                    "Add it once with: git remote add origin https://github.com/<owner>/<repo>.git\n"
                    f"Details: {exc.message}"
                ),
            )
        current_branch = self._current_branch()
        base = replace(base, remote_url=remote_url, current_branch=current_branch)
        try:
            self._git(
                "fetch",
                "--prune",
                self.settings.update_remote,
                self.settings.update_branch,
                timeout=300,
            )
            local_commit = self._git("rev-parse", "HEAD").stdout.strip()
            remote_ref = f"{self.settings.update_remote}/{self.settings.update_branch}"
            remote_commit = self._git("rev-parse", remote_ref).stdout.strip()
            behind = self._count("HEAD", remote_ref)
            ahead = self._count(remote_ref, "HEAD")
            dirty = self._is_dirty()
        except UpdateError as exc:
            hint = exc.hint or ""
            if "couldn't find remote ref" in exc.message.lower():
                hint = (
                    f"The remote has no '{self.settings.update_branch}' branch yet. "
                    f"Push it once with: git push -u {self.settings.update_remote} {self.settings.update_branch}"
                )
            return replace(base, error=exc.message, hint=hint)
        update_available = behind > 0
        can_update = (
            update_available
            and ahead == 0
            and (not dirty or not self.settings.update_require_clean)
        )
        hint = ""
        if dirty and self.settings.update_require_clean:
            hint = "Commit or stash local changes before updating, or re-run with --force."
        elif ahead:
            hint = "Local commits are ahead of the remote. Rebase or merge them manually first."
        return UpdateInfo(
            repository=str(self.root),
            remote=self.settings.update_remote,
            branch=self.settings.update_branch,
            current_branch=current_branch,
            remote_url=remote_url,
            local_commit=local_commit,
            remote_commit=remote_commit,
            local_version=self._local_version(),
            remote_version=self._remote_version(remote_ref),
            behind=behind,
            ahead=ahead,
            dirty=dirty,
            update_available=update_available,
            can_update=can_update,
            backup_dir=str(self.backup_manager.backup_dir),
            hint=hint,
        )

    # -------------------------------------------------------------- update
    def update(
        self,
        *,
        yes: bool = False,
        force: bool = False,
        upgrade_dependencies: bool = True,
    ) -> UpdateResult:
        info = self.check()
        if info.error:
            raise UpdateError(info.error, hint=info.hint or None)
        if not info.update_available:
            return UpdateResult(
                status="up_to_date",
                info=info,
                old_commit=info.local_commit,
                new_commit=info.local_commit,
                old_version=info.local_version,
                new_version=info.local_version,
            )
        if info.dirty and self.settings.update_require_clean and not force:
            raise UpdateError(
                "Local changes would be overwritten by the update.",
                hint="Commit or stash your changes, then run 'mahi update' again. Use --force only after making a manual backup.",
            )
        if info.ahead:
            raise UpdateError(
                "The local branch has commits that are not on the remote.",
                hint="Rebase or merge your local commits first; MAHI only performs fast-forward updates.",
            )
        if not yes:
            raise ApprovalRequired(
                "MAHI update will back up the current folder, pull the remote branch, and upgrade dependencies.",
                hint="Re-run with --yes or confirm in the terminal.",
            )
        backup = self.backup_manager.create("before-update")
        old_commit = info.local_commit
        old_version = info.local_version
        remote_ref = f"{self.settings.update_remote}/{self.settings.update_branch}"
        try:
            self._git("merge", "--ff-only", remote_ref, timeout=300)
        except UpdateError as exc:
            raise UpdateError(
                f"Update could not fast-forward. Your backup is at {backup}.",
                hint=f"{exc.render()}\nResolve the Git state, then retry.",
            ) from exc
        new_commit = self._git("rev-parse", "HEAD").stdout.strip()
        new_version = self._local_version()
        dependency_steps: list[DependencyStep] = []
        errors: list[str] = []
        if upgrade_dependencies and self.settings.update_upgrade_dependencies:
            dependency_steps, errors = self.upgrade_dependencies()
        status = "updated" if not errors else "updated_with_dependency_errors"
        return UpdateResult(
            status=status,
            info=info,
            backup=str(backup),
            old_commit=old_commit,
            new_commit=new_commit,
            old_version=old_version,
            new_version=new_version,
            dependencies=tuple(dependency_steps),
            errors=tuple(errors),
            restart_required=True,
        )

    def upgrade_dependencies(self) -> tuple[list[DependencyStep], list[str]]:
        commands: list[list[str]] = []
        if (self.root / "pyproject.toml").is_file():
            commands.append([sys.executable, "-m", "pip", "install", "--upgrade", "-e", str(self.root)])
        if (self.root / "requirements.txt").is_file():
            commands.append(
                [
                    sys.executable,
                    "-m",
                    "pip",
                    "install",
                    "--upgrade",
                    "-r",
                    str(self.root / "requirements.txt"),
                ]
            )
        steps: list[DependencyStep] = []
        errors: list[str] = []
        for argv in commands:
            try:
                completed = self.dependency_runner(argv, self.root, 600)
            except UpdateError as exc:
                steps.append(DependencyStep(tuple(argv), "failed", exc.render()))
                errors.append(exc.render())
                continue
            if completed.returncode != 0:
                detail = (completed.stderr or completed.stdout).strip().splitlines()
                message = detail[-1][:500] if detail else "unknown error"
                steps.append(DependencyStep(tuple(argv), "failed", message))
                errors.append(f"Dependency upgrade failed: {message}")
            else:
                steps.append(DependencyStep(tuple(argv), "upgraded", "pip completed"))
        return steps, errors
