"""Command display and confirmation. Generated commands are never auto-run."""

from __future__ import annotations

import shlex
from collections.abc import Callable, Sequence

from app.core.errors import ApprovalRequired

_YES = {"y", "yes"}


def format_command(argv: Sequence[str]) -> str:
    """Render an argument list for display without invoking a shell."""
    return shlex.join([str(part) for part in argv])


def confirm(
    prompt: str,
    *,
    assume_yes: bool = False,
    input_fn: Callable[[str], str] = input,
) -> None:
    """Ask the user to confirm. Raises ApprovalRequired when declined."""
    if assume_yes:
        return
    answer = input_fn(f"{prompt} [y/N] ").strip().lower()
    if answer not in _YES:
        raise ApprovalRequired(
            "Action cancelled: explicit confirmation was not given.",
            hint="Re-run with --yes only if you are sure.",
        )


def confirm_command(
    argv: Sequence[str],
    *,
    assume_yes: bool = False,
    input_fn: Callable[[str], str] = input,
) -> None:
    """Show a generated command and require confirmation before execution."""
    rendered = format_command(argv)
    print(f"Command to run (not executed yet):\n  {rendered}")
    confirm("Execute this command?", assume_yes=assume_yes, input_fn=input_fn)
