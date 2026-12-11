"""Shared compute gate: one model call, image generation, or heavy render at a time."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

_COMPUTE_LOCK = threading.Lock()


@contextmanager
def exclusive_compute(*, timeout_s: float | None = None) -> Iterator[None]:
    acquired = (
        _COMPUTE_LOCK.acquire(timeout=timeout_s)
        if timeout_s is not None
        else _COMPUTE_LOCK.acquire()
    )
    if not acquired:
        raise TimeoutError("Another model request or render is still using the machine.")
    try:
        yield
    finally:
        _COMPUTE_LOCK.release()
