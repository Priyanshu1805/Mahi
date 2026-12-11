"""Logging with rotation, task IDs, and secret redaction."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from app.security.redaction import redact

_FORMAT = "%(asctime)s %(levelname)-7s [%(task_id)s] %(name)s: %(message)s"
_CONFIGURED = False


class _TaskFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "task_id"):
            record.task_id = "-"
        return True


class _RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def setup_logging(logs_dir: Path, *, level: int = logging.INFO, quiet: bool = False) -> None:
    global _CONFIGURED
    if _CONFIGURED:
        return
    logs_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger("mahi")
    root.setLevel(level)
    root.propagate = False

    formatter = _RedactingFormatter(_FORMAT)
    task_filter = _TaskFilter()

    file_handler = RotatingFileHandler(
        logs_dir / "mahi.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    file_handler.addFilter(task_filter)
    root.addHandler(file_handler)

    if not quiet:
        console = logging.StreamHandler()
        console.setLevel(logging.WARNING)
        console.setFormatter(_RedactingFormatter("%(message)s"))
        console.addFilter(task_filter)
        root.addHandler(console)

    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"mahi.{name}")


def task_logger(name: str, task_id: str) -> logging.LoggerAdapter:
    return logging.LoggerAdapter(get_logger(name), {"task_id": task_id})
