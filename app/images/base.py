"""Image-generation value objects and the generator contract."""

from __future__ import annotations

from dataclasses import dataclass
from functools import wraps
from pathlib import Path
from typing import Any

from app.core.resources import exclusive_compute


@dataclass(frozen=True)
class GeneratedImage:
    path: Path
    provider: str
    model: str
    prompt: str
    seed: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "provider": self.provider,
            "model": self.model,
            "prompt": self.prompt,
            "seed": self.seed,
        }


def serialized_generate(method: Any) -> Any:
    @wraps(method)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        with exclusive_compute():
            return method(*args, **kwargs)

    return wrapper


class ImageGenerator:
    name = "none"

    @property
    def available(self) -> bool:
        return False

    def status(self) -> dict[str, Any]:
        return {"backend": self.name, "available": False, "hint": ""}

    def generate(
        self,
        prompt: str,
        output: Path,
        *,
        width: int = 1080,
        height: int = 1920,
        steps: int = 24,
        seed: int | None = None,
    ) -> GeneratedImage:
        from app.core.errors import ImageError

        raise ImageError(
            "No local image generator is configured.",
            hint="Use ComfyUI with FLUX/SDXL, or install diffusers with a local model.",
        )
