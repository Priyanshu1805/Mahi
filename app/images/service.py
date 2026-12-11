"""Build the configured image generator and report readiness honestly."""

from __future__ import annotations

from app.core.config import Settings
from app.images.base import ImageGenerator
from app.images.comfyui import ComfyUIImageGenerator
from app.images.diffusers_backend import DiffusersImageGenerator


def build_image_generator(settings: Settings) -> ImageGenerator | None:
    if not settings.image_enabled:
        return None
    if settings.image_backend == "diffusers":
        return DiffusersImageGenerator(
            settings.diffusers_model,
            device=settings.image_device,
            dtype=settings.image_dtype,
            width=settings.image_width,
            height=settings.image_height,
            steps=settings.image_steps,
        )
    return ComfyUIImageGenerator(
        settings.comfyui_url,
        settings.comfyui_workflow,
        model=settings.image_model,
        width=settings.image_width,
        height=settings.image_height,
        steps=settings.image_steps,
        timeout_s=settings.image_timeout_s,
    )
