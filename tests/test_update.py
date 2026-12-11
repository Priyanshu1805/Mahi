"""Git update tests use real local repositories, never a mocked Git command."""

from __future__ import annotations

import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from app.core.config import Settings
from app.core.errors import UpdateError
from app.update.service import BackupManager, UpdateService

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def _run(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, check=False)
    assert result.returncode == 0, f"{' '.join(argv)}\n{result.stdout}\n{result.stderr}"
    return result


def _configure(repo: Path) -> None:
    _run(["git", "config", "user.email", "test@example.com"], repo)
    _run(["git", "config", "user.name", "MAHI Test"], repo)


def _initial_repo(tmp_path: Path) -> tuple[Path, Path, Path]:
    remote = tmp_path / "origin.git"
    work = tmp_path / "work"
    upstream = tmp_path / "upstream"
    _run(["git", "init", "--bare", str(remote)], tmp_path)
    _run(["git", "init", "-b", "main", str(work)], tmp_path)
    _configure(work)
    (work / "pyproject.toml").write_text(
        '[project]\nname = "mahi-test"\nversion = "1.0.0"\n', encoding="utf-8"
    )
    (work / "README.md").write_text("version one\n", encoding="utf-8")
    (work / "requirements.txt").write_text("# no runtime dependencies\n", encoding="utf-8")
    (work / ".gitignore").write_text("data/\nlogs/\ninput/\noutput/\n", encoding="utf-8")
    _run(["git", "add", "."], work)
    _run(["git", "commit", "-m", "initial"], work)
    _run(["git", "remote", "add", "origin", str(remote)], work)
    _run(["git", "push", "-u", "origin", "main"], work)
    _run(["git", "clone", "-b", "main", str(remote), str(upstream)], tmp_path)
    _configure(upstream)
    return remote, work, upstream


def _publish_update(upstream: Path, version: str = "1.1.0") -> None:
    (upstream / "pyproject.toml").write_text(
        f'[project]\nname = "mahi-test"\nversion = "{version}"\n', encoding="utf-8"
    )
    (upstream / "README.md").write_text(f"version {version}\n", encoding="utf-8")
    (upstream / "NEWS.md").write_text("new release notes\n", encoding="utf-8")
    _run(["git", "add", "."], upstream)
    _run(["git", "commit", "-m", f"release {version}"], upstream)
    _run(["git", "push", "origin", "main"], upstream)


def test_check_reports_update_and_update_fast_forwards(tmp_path: Path) -> None:
    _remote, work, upstream = _initial_repo(tmp_path)
    settings = Settings.load(work)
    service = UpdateService(settings)

    initial = service.check()
    assert initial.error == ""
    assert initial.update_available is False
    assert initial.local_version == "1.0.0"

    _publish_update(upstream)
    available = service.check()
    assert available.error == ""
    assert available.update_available is True
    assert available.behind == 1
    assert available.remote_version == "1.1.0"
    assert available.can_update is True

    result = service.update(yes=True, upgrade_dependencies=False)
    assert result.status == "updated"
    assert result.ok is True
    assert result.old_version == "1.0.0"
    assert result.new_version == "1.1.0"
    assert Path(result.backup).is_file()
    assert (work / "README.md").read_text(encoding="utf-8") == "version 1.1.0\n"
    assert (work / "NEWS.md").is_file()
    names = zipfile.ZipFile(result.backup).namelist()
    assert "pyproject.toml" in names
    assert "README.md" in names
    assert not any(name.startswith("data/") for name in names)


def test_dirty_tree_blocks_update_before_backup(tmp_path: Path) -> None:
    _remote, work, upstream = _initial_repo(tmp_path)
    settings = Settings.load(work)
    service = UpdateService(settings)
    (work / "README.md").write_text("local edit\n", encoding="utf-8")
    _publish_update(upstream)

    info = service.check()
    assert info.dirty is True
    assert info.can_update is False
    with pytest.raises(UpdateError, match="Local changes"):
        service.update(yes=True, upgrade_dependencies=False)
    assert not list(settings.update_backup_dir.glob("*.zip")) if settings.update_backup_dir else True


def test_dependency_upgrade_runs_pip_and_reports_failure(tmp_path: Path) -> None:
    _remote, work, upstream = _initial_repo(tmp_path)
    settings = Settings.load(work)
    calls: list[list[str]] = []

    def successful(argv, cwd, timeout):  # type: ignore[no-untyped-def]
        calls.append(list(argv))
        return subprocess.CompletedProcess(list(argv), 0, stdout="", stderr="")

    _publish_update(upstream)
    service = UpdateService(settings, dependency_runner=successful)
    result = service.update(yes=True, upgrade_dependencies=True)
    assert result.status == "updated"
    assert len(calls) == 2
    assert any("-e" in call for call in calls)
    assert any("-r" in call for call in calls)

    # A later update with a failing pip must still leave a usable checkout and backup.
    _publish_update(upstream, "1.2.0")
    def failing(argv, cwd, timeout):  # type: ignore[no-untyped-def]
        return subprocess.CompletedProcess(list(argv), 1, stdout="", stderr="pip failed")
    service = UpdateService(settings, dependency_runner=failing)
    failed = service.update(yes=True, upgrade_dependencies=True)
    assert failed.status == "updated_with_dependency_errors"
    assert failed.ok is False
    assert failed.errors
    assert Path(failed.backup).is_file()
    assert (work / "README.md").read_text(encoding="utf-8") == "version 1.2.0\n"


def test_backup_excludes_models_data_and_large_local_state(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    (root / "app").mkdir(parents=True)
    (root / "app" / "main.py").write_text("print('ok')\n", encoding="utf-8")
    (root / "models").mkdir()
    (root / "models" / "voice.bin").write_bytes(b"x" * 10)
    (root / "data").mkdir()
    (root / "data" / "mahi.db").write_bytes(b"x")
    (root / ".env").write_text("PEXELS_API_KEY=secret\n", encoding="utf-8")
    manager = BackupManager(root, root / "data" / "backups", keep=2)
    backup = manager.create()
    names = zipfile.ZipFile(backup).namelist()
    assert "app/main.py" in names
    assert ".env" in names
    assert not any(name.startswith("models/") for name in names)
    assert not any(name.startswith("data/") for name in names)


def test_check_without_git_repository_is_honest(tmp_path: Path) -> None:
    settings = Settings.load(tmp_path)
    info = UpdateService(settings).check()
    assert info.update_available is False
    assert "not a git repository" in info.error.lower() or "git rev-parse" in info.error.lower()
    assert info.hint
