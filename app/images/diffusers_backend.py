"""Optional local diffusers backend for FLUX or SDXL checkpoints."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

from app.core.errors import ImageError
from app.images.base import GeneratedImage, ImageGenerator, serialized_generate


def _module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


class DiffusersImageGenerator(ImageGenerator):
    name = "diffusers"

    def __init__(
        self,
        model: str,
        *,
        device: str = "cuda",
        dtype: str = "float16",
        width: int = 1080,
        height: int = 1920,
        steps: int = 24,
    ) -> None:
        self.model = model
        self.device = device
        self.dtype = dtype
        self.width = width
        self.height = height
        self.steps = steps
        self._pipe: Any = None

    @property
    def available(self) -> bool:
        return bool(self.model and _module("torch") and _module("diffusers"))

    def status(self) -> dict[str, Any]:
        return {
            "backend": self.name,
            "available": self.available,
            "model": self.model,
            "device": self.device,
            "dtype": self.dtype,
            "hint": ""
            if self.available
            else "pip install torch diffusers transformers accelerate and set images.diffusers_model.",
        }

    def pipeline_class_name(self) -> str:
        return "FluxPipeline" if "flux" in self.model.lower() else "StableDiffusionXLPipeline"

    @serialized_generate
    def generate(
        self,
        prompt: str,
        output: Path,
        *,
        width: int | None = None,
        height: int | None = None,
        steps: int | None = None,
        seed: int | None = None,
    ) -> GeneratedImage:
        if not self.available:
            raise ImageError(
                "diffusers is not installed or no model is configured.",
                hint="pip install torch diffusers transformers accelerate.",
            )
        if output.exists():
            raise ImageError(f"Refusing to overwrite image: {output.name}")
        try:
            import torch

            if self.pipeline_class_name() == "FluxPipeline":
                from diffusers import FluxPipeline as pipeline_cls
            else:
                from diffusers import StableDiffusionXLPipeline as pipeline_cls

            dtype = getattr(torch, self.dtype, torch.float16)
            if self._pipe is None:
                model_path = Path(self.model).expanduser()
                if model_path.is_file() and hasattr(pipeline_cls, "from_single_file"):
                    self._pipe = pipeline_cls.from_single_file(
                        str(model_path), torch_dtype=dtype
                    )
                else:
                    self._pipe = pipeline_cls.from_pretrained(self.model, torch_dtype=dtype)
                if self.device != "cpu":
                    self._pipe = self._pipe.to(self.device)
            generator = None
            if seed is not None:
                generator = torch.Generator(device=self.device).manual_seed(int(seed))
            image = self._pipe(
                prompt=str(prompt),
                width=width or self.width,
                height=height or self.height,
                num_inference_steps=steps or self.steps,
                generator=generator,
            ).images[0]
            output.parent.mkdir(parents=True, exist_ok=True)
            partial = output.with_name(output.stem + ".part" + output.suffix)
            image.save(partial)
            partial.replace(output)
        except ImageError:
            raise
        except Exception as exc:  # CUDA OOM, missing model files, and pipeline errors
            raise ImageError(
                f"diffusers generation failed: {exc}",
                hint="Check the model path, CUDA memory, and the selected device.",
            ) from exc
        return GeneratedImage(
            path=output,
            provider=self.name,
            model=self.model,
            prompt=str(prompt),
            seed=int(seed or 0),
        )
