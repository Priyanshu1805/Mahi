"""Factory workflow tests: scene normalisation, render, approval, export."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from app.core.errors import UsageError
from app.core.orchestrator import Orchestrator
from app.llm.ollama import OllamaClient
from app.workflows.factory_pipeline import (
    FactoryOptions,
    FactoryPipeline,
    normalise_scenes,
)
from tests.conftest import FakeOllama


def test_normalise_scenes_scales_to_target() -> None:
    scenes, note = normalise_scenes(
        [
            {
                "index": 1,
                "duration_seconds": 4,
                "visual": "one shot",
                "on_screen_text": "One",
                "narration_excerpt": "First sentence.",
            }
        ],
        10,
        8,
        "First sentence. Second sentence.",
    )
    assert note is not None
    assert len(scenes) == 2
    assert abs(sum(scene["duration_seconds"] for scene in scenes) - 10) < 0.05
    assert all(scene["index"] == position for position, scene in enumerate(scenes, start=1))


def _orchestrator(settings, fake_ollama: FakeOllama) -> Orchestrator:
    llm = OllamaClient(fake_ollama.url, "qwen2.5:3b", timeout_s=5, retries=0)
    return Orchestrator(settings, llm=llm)


def test_factory_renders_pauses_and_exports(
    settings, fake_ollama: FakeOllama, sample_image: Path
) -> None:
    target = settings.asset_library_dir / "espresso-pouring.jpg"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(sample_image, target)

    orchestrator = _orchestrator(settings, fake_ollama)
    task = orchestrator.create_task("30 second reel about espresso", workflow="factory")
    outcome = orchestrator.run_task(
        task.id,
        FactoryOptions(
            story="A 30 second reel about fixing sour espresso",
            duration_s=6,
            voice=False,
            remote_assets=False,
            max_scenes=3,
        ),
    )

    assert outcome.paused is True
    assert outcome.status == "waiting_for_approval"
    result = outcome.result
    assert result["scene_count"] == 2
    assert result["assets"]
    assert {asset["provider"] for asset in result["assets"]} == {"library"}
    assert result["voiceover"] is False

    draft = Path(result["artifacts"]["video"])
    assert draft.is_file()
    info = orchestrator.build_engine().probe(draft)
    assert (info.width, info.height) == (720, 1280)
    assert 5.5 <= info.duration_s <= 7.0
    attribution = Path(result["artifacts"]["attribution"])
    assert attribution.is_file()
    assert "user-provided" in attribution.read_text(encoding="utf-8")
    assert any("voiceover" in item.lower() for item in result["limitations"])

    approved = orchestrator.approve_task(task.id)
    assert approved.status == "completed"
    package = Path(approved.result["artifacts"]["package_dir"])
    assert (package / "final.mp4").is_file()
    assert (package / "attribution.txt").is_file()
    assert (package / "captions.srt").is_file()
    metadata = (package / "metadata.json").read_text(encoding="utf-8")
    assert '"factory"' in metadata
    assert approved.result["quality"]["passed"] is True


def test_factory_uses_cards_when_no_asset_exists(
    settings, fake_ollama: FakeOllama
) -> None:
    orchestrator = _orchestrator(settings, fake_ollama)
    task = orchestrator.create_task("short reel about espresso", workflow="factory")
    outcome = orchestrator.run_task(
        task.id,
        FactoryOptions(
            story="A short reel about espresso",
            duration_s=4,
            voice=False,
            remote_assets=False,
            max_scenes=2,
        ),
    )
    assert outcome.paused is True
    assert {asset["kind"] for asset in outcome.result["assets"]} == {"card"}
    assert any("text cards" in item.lower() for item in outcome.result["limitations"])
    assert Path(outcome.result["artifacts"]["video"]).is_file()


class FakeImageGenerator:
    name = "fake-flux"
    available = True

    def __init__(self, image: Path) -> None:
        self.image = image
        self.prompts: list[str] = []

    def status(self) -> dict:
        return {"backend": self.name, "available": True}

    def generate(self, prompt, output, **kwargs):
        import shutil

        from app.images.base import GeneratedImage

        self.prompts.append(prompt)
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(self.image, output)
        return GeneratedImage(
            path=output, provider=self.name, model="fake", prompt=prompt, seed=1
        )


def test_factory_uses_generated_images_for_cards(
    settings, fake_ollama: FakeOllama, sample_image: Path
) -> None:
    llm = OllamaClient(fake_ollama.url, "qwen2.5:3b", timeout_s=5, retries=0)
    generator = FakeImageGenerator(sample_image)
    orchestrator = Orchestrator(settings, llm=llm)
    orchestrator.factory.image_generator = generator
    task = orchestrator.create_task("short reel about espresso", workflow="factory")
    outcome = orchestrator.run_task(
        task.id,
        FactoryOptions(
            story="A short reel about espresso",
            duration_s=4,
            voice=False,
            remote_assets=False,
            max_scenes=2,
            generate_images=True,
        ),
    )
    assert outcome.paused is True
    assert generator.prompts
    assert {asset["kind"] for asset in outcome.result["assets"]} == {"image"}
    assert {asset["provider"] for asset in outcome.result["assets"]} == {"fake-flux"}
    assert Path(outcome.result["artifacts"]["video"]).is_file()


def test_factory_rejects_non_finite_duration() -> None:
    with pytest.raises(UsageError):
        FactoryPipeline.validate_options(FactoryOptions(story="x", duration_s=float("nan")))
