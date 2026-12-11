"""ComfyUI HTTP adapter. Works with any FLUX/SDXL workflow exported as API JSON."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from app.core.errors import ImageError
from app.images.base import GeneratedImage, ImageGenerator, serialized_generate


def _replace(value: Any, mapping: dict[str, Any]) -> Any:
    if isinstance(value, dict):
        return {key: _replace(item, mapping) for key, item in value.items()}
    if isinstance(value, list):
        return [_replace(item, mapping) for item in value]
    if isinstance(value, str):
        for key, replacement in mapping.items():
            token = "{{" + key + "}}"
            if value == token:
                return replacement
            value = value.replace(token, str(replacement))
    return value


class ComfyUIImageGenerator(ImageGenerator):
    name = "comfyui"

    def __init__(
        self,
        base_url: str,
        workflow: str | Path | dict[str, Any],
        *,
        model: str = "sdxl",
        width: int = 1080,
        height: int = 1920,
        steps: int = 24,
        timeout_s: int = 600,
        poll_s: float = 1.0,
    ) -> None:
        self.base_url = str(base_url).rstrip("/")
        self.workflow = workflow
        self.model = model
        self.width = width
        self.height = height
        self.steps = steps
        self.timeout_s = timeout_s
        self.poll_s = poll_s

    def _workflow(self) -> dict[str, Any]:
        if isinstance(self.workflow, dict):
            return self.workflow
        path = Path(self.workflow).expanduser()
        if not path.is_file():
            raise ImageError(f"ComfyUI workflow not found: {path}")
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ImageError(f"Invalid ComfyUI workflow JSON: {exc}") from exc
        if not isinstance(payload, dict):
            raise ImageError("ComfyUI workflow must be a JSON object.")
        return payload

    @property
    def available(self) -> bool:
        try:
            return bool(self._workflow())
        except ImageError:
            return False

    def status(self) -> dict[str, Any]:
        return {
            "backend": self.name,
            "available": self.available,
            "url": self.base_url,
            "model": self.model,
            "workflow": str(self.workflow) if not isinstance(self.workflow, dict) else "inline",
        }

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        data = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                payload = json.loads(response.read() or b"{}")
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise ImageError(f"ComfyUI request failed: {exc}") from exc
        if not isinstance(payload, dict):
            raise ImageError("ComfyUI returned an unexpected JSON shape.")
        return payload

    def _get_json(self, path: str) -> dict[str, Any]:
        try:
            with urllib.request.urlopen(self.base_url + path, timeout=30) as response:
                payload = json.loads(response.read() or b"{}")
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise ImageError(f"ComfyUI request failed: {exc}") from exc
        if not isinstance(payload, dict):
            raise ImageError("ComfyUI returned an unexpected JSON shape.")
        return payload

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
        if not str(prompt).strip():
            raise ImageError("Image prompt is empty.")
        if output.exists():
            raise ImageError(f"Refusing to overwrite image: {output.name}")
        chosen_seed = int(seed if seed is not None else time.time_ns() % 2_147_483_647)
        workflow = _replace(
            self._workflow(),
            {
                "prompt": str(prompt).replace('"', "'"),
                "model": self.model,
                "width": width or self.width,
                "height": height or self.height,
                "steps": steps or self.steps,
                "seed": chosen_seed,
            },
        )
        response = self._post("/prompt", {"prompt": workflow, "client_id": uuid.uuid4().hex})
        prompt_id = response.get("prompt_id")
        if not prompt_id:
            raise ImageError("ComfyUI did not return a prompt_id.", hint=str(response)[:300])
        deadline = time.monotonic() + self.timeout_s
        image_info: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            history = self._get_json(f"/history/{urllib.parse.quote(str(prompt_id))}")
            entry = history.get(str(prompt_id)) or history.get(prompt_id)
            if isinstance(entry, dict):
                outputs = entry.get("outputs") or {}
                for node in outputs.values():
                    images = node.get("images") if isinstance(node, dict) else None
                    if images:
                        image_info = images[0]
                        break
                if image_info:
                    break
                if entry.get("status", {}).get("status_str") == "error":
                    raise ImageError("ComfyUI reported an error while generating the image.")
            time.sleep(self.poll_s)
        if not image_info:
            raise ImageError(
                f"ComfyUI did not finish within {self.timeout_s}s.",
                hint="Check the ComfyUI queue and the selected model.",
            )
        query = urllib.parse.urlencode(
            {
                "filename": image_info.get("filename", ""),
                "subfolder": image_info.get("subfolder", ""),
                "type": image_info.get("type", "output"),
            }
        )
        try:
            with urllib.request.urlopen(self.base_url + "/view?" + query, timeout=60) as response:
                body = response.read()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ImageError(f"Could not download the generated image: {exc}") from exc
        if len(body) < 128 or not body[:16].startswith((b"\x89PNG", b"\xff\xd8")):
            raise ImageError("ComfyUI returned an invalid image.")
        output.parent.mkdir(parents=True, exist_ok=True)
        partial = output.with_suffix(output.suffix + ".part")
        partial.write_bytes(body)
        partial.replace(output)
        return GeneratedImage(
            path=output,
            provider=self.name,
            model=self.model,
            prompt=str(prompt),
            seed=chosen_seed,
        )
