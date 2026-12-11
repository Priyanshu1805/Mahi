"""Safe Windows-style automation tests (run on POSIX where possible)."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.automation.browser import BrowserSession
from app.automation.windows import WindowsAutomation
from app.core.errors import ApprovalRequired, AutomationError, BrowserError
from app.security.paths import PathGuard


@pytest.fixture()
def automation(tmp_path: Path) -> WindowsAutomation:
    root = tmp_path / "root"
    root.mkdir()
    return WindowsAutomation(
        PathGuard([root]),
        allowed_apps=("true",),
        allowed_commands=("python",),
        timeout_s=10,
    )


def test_run_command_requires_confirmation(automation: WindowsAutomation) -> None:
    with pytest.raises(ApprovalRequired):
        automation.run_command(["python", "-c", "print('no')"])


def test_run_command_runs_without_shell(automation: WindowsAutomation) -> None:
    result = automation.run_command(["python", "-c", "print('ok')"], confirm=True)
    assert result.returncode == 0
    assert result.stdout.strip() == "ok"


def test_disallowed_command_is_rejected(automation: WindowsAutomation) -> None:
    with pytest.raises(AutomationError):
        automation.run_command(["rm", "-rf", "/"], confirm=True)


def test_unknown_app_is_rejected(automation: WindowsAutomation) -> None:
    with pytest.raises(AutomationError):
        automation.open_app("definitely-not-installed")


def test_open_app_requires_confirmation(automation: WindowsAutomation) -> None:
    with pytest.raises(ApprovalRequired):
        automation.open_app("true")


def test_copy_move_delete_and_list(automation: WindowsAutomation, tmp_path: Path) -> None:
    source = automation.guard.roots[0] / "a.txt"
    source.write_text("hello", encoding="utf-8")
    copied = automation.copy(source, "b.txt", confirm=True)
    assert copied.read_text(encoding="utf-8") == "hello"
    moved = automation.move(copied, "c.txt", confirm=True)
    assert moved.is_file() and not copied.exists()
    rows = automation.list_dir(".")
    assert any(row["name"] == "c.txt" for row in rows)
    automation.delete(moved, confirm=True)
    assert not moved.exists()


def test_mutations_need_confirmation(automation: WindowsAutomation) -> None:
    source = automation.guard.roots[0] / "a.txt"
    source.write_text("hello", encoding="utf-8")
    with pytest.raises(ApprovalRequired):
        automation.copy(source, "b.txt")


def test_browser_url_validation_and_status(tmp_path: Path) -> None:
    session = BrowserSession(PathGuard([tmp_path]))
    assert session.status()["backend"] == "playwright"
    assert session._validate_url("https://example.com") == "https://example.com"
    with pytest.raises(BrowserError):
        session._validate_url("file:///etc/passwd")
    if not session.available:
        with pytest.raises(BrowserError):
            session.start()
