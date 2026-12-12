"""Automated setup, dependency installation, model download, and readiness checks."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.core.errors import ApprovalRequired, SetupError
from app.images.service import build_image_generator
from app.llm.ollama import OllamaClient
from app.security.paths import PathGuard
from app.setup.catalog import (
    PIP_PACKAGES,
    SYSTEM_PACKAGES,
    DownloadItem,
    download_plan,
    items_for,
)
from app.setup.config_update import update_voice_config
from app.setup.downloader import Downloader, DownloadResult, Progress
from app.voice.listener import SoundDeviceSource
from app.voice.stt import FasterWhisperSTT, VoskSTT, WhisperCppSTT, discover_vosk_model
from app.voice.tts import MultiVoiceTTS, discover_piper_voices

Runner = Callable[[Sequence[str], int], subprocess.CompletedProcess[str]]


@dataclass(frozen=True)
class SetupCheck:
    id: str
    label: str
    status: str
    detail: str
    hint: str = ""

    def as_dict(self) -> dict[str, str]:
        return {"id": self.id, "label": self.label, "status": self.status, "detail": self.detail, "hint": self.hint}


@dataclass(frozen=True)
class SetupStep:
    action: str
    status: str
    detail: str

    def as_dict(self) -> dict[str, str]:
        return {"action": self.action, "status": self.status, "detail": self.detail}


def _run_subprocess(argv: Sequence[str], timeout_s: int) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            shell=False,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SetupError(f"Could not run {argv[0]}: {exc}") from exc


class SetupService:
    def __init__(
        self,
        settings: Settings,
        *,
        dry_run: bool = False,
        progress: Progress | None = None,
        runner: Runner | None = None,
        downloader: Downloader | None = None,
        items: tuple[DownloadItem, ...] | None = None,
    ) -> None:
        self.settings = settings
        self.root = settings.root
        self.dry_run = dry_run
        self.progress = progress or (lambda _message, _fraction: None)
        self.runner = runner or _run_subprocess
        self.downloader = downloader or Downloader(self.root, progress=self.progress)
        self.items = items if items is not None else items_for()

    def _emit(self, message: str, fraction: float | None = None) -> None:
        self.progress(message, fraction)

    @staticmethod
    def _check(id: str, label: str, status: str, detail: str, hint: str = "") -> SetupCheck:
        return SetupCheck(id, label, status, detail, hint)

    def status(self) -> dict[str, Any]:
        checks: list[SetupCheck] = []
        checks.append(
            self._check(
                "platform",
                "Operating system",
                "ok" if os.name == "nt" else "warn",
                "Windows" if os.name == "nt" else os.name,
                "" if os.name == "nt" else "Voice hardware tests require the target Windows PC.",
            )
        )
        py_ok = sys.version_info >= (3, 12)
        checks.append(
            self._check(
                "python",
                "Python",
                "ok" if py_ok else "fail",
                sys.version.split()[0],
                "" if py_ok else "Install Python 3.12 and recreate .venv.",
            )
        )
        try:
            self.settings.ensure_dirs()
            checks.append(self._check("folders", "Folders", "ok", str(self.root)))
        except OSError as exc:
            checks.append(self._check("folders", "Folders", "fail", str(exc), "Fix folder permissions."))

        microphone = SoundDeviceSource().status()
        mic_ok = bool(microphone.get("available"))
        checks.append(
            self._check(
                "microphone",
                "Microphone",
                "ok" if mic_ok else "warn",
                str(microphone.get("detail") or microphone.get("backend") or "not available"),
                "" if mic_ok else "pip install sounddevice, connect a microphone, and allow Windows microphone access.",
            )
        )

        vosk = VoskSTT(
            {"en": self.settings.vosk_model_en, "hi": self.settings.vosk_model_hi},
            root=self.root,
        )
        checks.append(
            self._check(
                "vosk",
                "Vosk STT",
                "ok" if vosk.available else "warn",
                "models ready" if vosk.available else "Vosk module or model folder is missing",
                "" if vosk.available else "Run: mahi voice setup --yes",
            )
        )
        whisper = WhisperCppSTT(
            self.settings.whisper_bin, self.settings.whisper_model, root=self.root
        )
        checks.append(
            self._check(
                "whisper",
                "Whisper.cpp fallback",
                "ok" if whisper.available else "warn",
                "binary and model ready" if whisper.available else "whisper.cpp binary or model is missing",
                "" if whisper.available else "Run: mahi voice setup --yes",
            )
        )
        faster = FasterWhisperSTT()
        checks.append(
            self._check(
                "faster-whisper",
                "faster-whisper fallback",
                "ok" if faster.available else "warn",
                "installed" if faster.available else "optional package not installed",
                "" if faster.available else "Optional: pip install faster-whisper.",
            )
        )
        tts = MultiVoiceTTS.from_settings(self.settings)
        checks.append(
            self._check(
                "piper",
                "Piper TTS",
                "ok" if tts.available else "warn",
                f"backend: {tts.backend}; voices: {', '.join(tts.languages())}"
                if tts.available
                else "Piper Python module/executable or voice model is missing",
                "" if tts.available else "Run: mahi voice setup --yes",
            )
        )
        browser = self._browser_status()
        checks.append(
            self._check(
                "browser",
                "Browser automation",
                "ok" if browser.get("available") else "warn",
                "Playwright ready" if browser.get("available") else "Playwright is optional",
                "" if browser.get("available") else "Run: mahi setup --browser --yes",
            )
        )
        image = build_image_generator(self.settings)
        image_status = image.status() if image else {"available": False, "hint": "Set images.enabled=true."}
        checks.append(
            self._check(
                "images",
                "Local image generation",
                "ok" if image_status.get("available") else "warn",
                str(image_status.get("backend") or "disabled"),
                "" if image_status.get("available") else str(image_status.get("hint") or "Optional FLUX/SDXL setup."),
            )
        )
        keys = self._api_key_status()
        checks.append(
            self._check(
                "api_keys",
                "Stock asset API keys",
                "ok" if keys["configured"] else "warn",
                f"{keys['configured']} of {keys['total']} configured",
                "" if keys["configured"] else "Optional: add free Pexels/Pixabay/Unsplash keys in the setup page.",
            )
        )
        try:
            client = OllamaClient(
                self.settings.ollama_base_url,
                self.settings.ollama_model,
                timeout_s=2,
                retries=0,
            )
            models = client.list_models()
            ollama_ok = client.model_present(models)
            ollama_detail = (
                f"{self.settings.ollama_model} ready"
                if ollama_ok
                else f"Ollama reachable; model {self.settings.ollama_model} is missing"
            )
            ollama_hint = "" if ollama_ok else f"Run: ollama pull {self.settings.ollama_model}"
        except Exception as exc:  # noqa: BLE001 - optional local service check
            ollama_ok = False
            ollama_detail = f"Ollama is not reachable: {exc}"
            ollama_hint = "Start Ollama, then run: ollama pull " + self.settings.ollama_model
        checks.append(
            self._check(
                "ollama",
                "Ollama text model",
                "ok" if ollama_ok else "warn",
                ollama_detail,
                ollama_hint,
            )
        )
        ffmpeg_path = shutil.which(self.settings.ffmpeg_path or "ffmpeg")
        checks.append(
            self._check(
                "ffmpeg",
                "FFmpeg",
                "ok" if ffmpeg_path else "fail",
                ffmpeg_path or "not installed",
                "" if ffmpeg_path else "Run: winget install --id Gyan.FFmpeg -e",
            )
        )
        model_count = sum(1 for item in self.items if self.downloader.is_installed(item))
        checks.append(
            self._check(
                "models",
                "Voice model files",
                "ok" if model_count == len(self.items) else "warn",
                f"{model_count} of {len(self.items)} model files present",
                "" if model_count == len(self.items) else "Run: mahi model setup --yes",
            )
        )
        voice_ready = mic_ok and bool(vosk.available or whisper.available) and bool(tts.available)
        core_ready = ollama_ok and all(
            check.status != "fail" for check in checks if check.id in {"python", "folders", "ffmpeg"}
        )
        return {
            "platform": "windows" if os.name == "nt" else os.name,
            "python": sys.executable,
            "root": str(self.root),
            "config": str(self.settings.config_file),
            "voice_ready": voice_ready,
            "core_ready": core_ready,
            "ready": voice_ready and core_ready,
            "checks": [check.as_dict() for check in checks],
            "api_keys": keys,
            "model_plan": download_plan(self.items),
        }

    def _browser_status(self) -> dict[str, Any]:
        try:
            from app.automation.browser import BrowserSession

            return BrowserSession(PathGuard(self.settings.allowed_roots)).status()
        except Exception as exc:  # noqa: BLE001
            return {"available": False, "hint": str(exc)}

    def _api_key_status(self) -> dict[str, Any]:
        names = {"pexels": "PEXELS_API_KEY", "pixabay": "PIXABAY_API_KEY", "unsplash": "UNSPLASH_API_KEY"}
        configured = [
            name
            for name, env in names.items()
            if os.environ.get(env) or getattr(self.settings, f"{name}_api_key", "")
        ]
        return {
            "configured": len(configured),
            "total": len(names),
            "names": names,
            "configured_names": configured,
        }

    def plan(
        self,
        *,
        languages: tuple[str, ...] = ("en", "hi"),
        groups: tuple[str, ...] = ("vosk", "whisper", "piper"),
    ) -> dict[str, Any]:
        return download_plan(items_for(languages=languages, groups=groups))

    def missing_hint(self) -> str:
        status = self.status()
        missing = [check["label"] for check in status["checks"] if check["status"] == "warn"]
        return (
            "Missing or optional pieces: " + ", ".join(missing)
            if missing
            else "All setup checks are ready."
        )

    def install_dependencies(
        self,
        *,
        groups: Sequence[str] = ("voice",),
        yes: bool = False,
        browser: bool = False,
        images: bool = False,
    ) -> list[SetupStep]:
        selected = list(groups)
        if browser and "browser" not in selected:
            selected.append("browser")
        if images and "images" not in selected:
            selected.append("images")
        if not selected:
            return []
        if not yes:
            raise ApprovalRequired(
                "Dependency installation needs confirmation.",
                hint="Re-run with --yes after reviewing the packages: " + ", ".join(selected),
            )
        steps: list[SetupStep] = []
        for group in selected:
            packages = PIP_PACKAGES.get(group, ())
            if not packages:
                steps.append(SetupStep(group, "skipped", "unknown dependency group"))
                continue
            argv = [sys.executable, "-m", "pip", "install", "--upgrade", *packages]
            if self.dry_run:
                steps.append(SetupStep(group, "planned", " ".join(argv)))
                continue
            self._emit(f"Installing {group} dependencies...", None)
            completed = self.runner(argv, 900)
            if completed.returncode != 0:
                detail = (completed.stderr or completed.stdout).strip().splitlines()
                raise SetupError(
                    f"Could not install {group} dependencies: {detail[-1][:300] if detail else 'pip failed'}",
                    hint="Check the internet connection and run the same command in a terminal.",
                )
            steps.append(SetupStep(group, "installed", " ".join(packages)))
            if group == "voice":
                probe = self.runner(
                    [
                        sys.executable,
                        "-c",
                        "import vosk, sounddevice, piper; print('voice imports ok')",
                    ],
                    120,
                )
                if probe.returncode == 0:
                    steps.append(
                        SetupStep("voice-imports", "ok", "vosk, sounddevice, and piper import")
                    )
                else:
                    detail = (probe.stderr or probe.stdout).strip().splitlines()
                    steps.append(
                        SetupStep(
                            "voice-imports",
                            "warn",
                            "pip finished but imports failed: "
                            + (detail[-1][:300] if detail else "unknown error"),
                        )
                    )
            if group == "browser":
                browser_argv = [sys.executable, "-m", "playwright", "install", "chromium"]
                self._emit("Installing Playwright Chromium...", None)
                completed = self.runner(browser_argv, 900)
                if completed.returncode != 0:
                    detail = (completed.stderr or completed.stdout).strip().splitlines()
                    raise SetupError(
                        "Playwright package installed but Chromium download failed: "
                        + (detail[-1][:300] if detail else "unknown error"),
                        hint="Run: python -m playwright install chromium",
                    )
                steps.append(SetupStep("browser-browser", "installed", "chromium"))
        if not self.dry_run:
            try:
                self.configure()
            except OSError:
                pass
        return steps

    def install_system_dependencies(
        self, *, yes: bool = False, pull_ollama: bool = False
    ) -> list[SetupStep]:
        if not yes:
            raise ApprovalRequired(
                "System installation needs confirmation.",
                hint="Re-run with --yes; Windows winget will install FFmpeg/Ollama if missing.",
            )
        if os.name != "nt":
            return [SetupStep("system", "skipped", "winget installation is Windows-only")]
        winget = shutil.which("winget")
        if not winget:
            return [
                SetupStep(
                    "system",
                    "manual",
                    "winget is not available. Install FFmpeg, Ollama, and Git from "
                    + ", ".join(pkg["url"] for pkg in SYSTEM_PACKAGES.values()),
                )
            ]
        steps: list[SetupStep] = []
        for name, package in SYSTEM_PACKAGES.items():
            if name == "ffmpeg" and shutil.which(self.settings.ffmpeg_path or "ffmpeg"):
                steps.append(SetupStep(name, "skipped", "already installed"))
                continue
            if name == "ollama" and shutil.which("ollama"):
                steps.append(SetupStep(name, "skipped", "already installed"))
                continue
            if name == "git" and shutil.which("git"):
                steps.append(SetupStep(name, "skipped", "already installed"))
                continue
            argv = [
                winget,
                "install",
                "--id",
                package["winget_id"],
                "-e",
                "--accept-package-agreements",
                "--accept-source-agreements",
            ]
            if self.dry_run:
                steps.append(SetupStep(name, "planned", " ".join(argv)))
                continue
            self._emit(f"Installing {package['label']} with winget...", None)
            completed = self.runner(argv, 1200)
            if completed.returncode != 0:
                detail = (completed.stderr or completed.stdout).strip().splitlines()
                raise SetupError(
                    f"winget could not install {package['label']}: "
                    + (detail[-1][:300] if detail else "unknown error"),
                    hint=f"Install manually from {package['url']} and rerun setup.",
                )
            steps.append(SetupStep(name, "installed", package["winget_id"]))
        if pull_ollama:
            ollama = shutil.which("ollama")
            if not ollama:
                steps.append(SetupStep("ollama-model", "manual", "Install Ollama, then rerun setup."))
            else:
                argv = [ollama, "pull", self.settings.ollama_model]
                if self.dry_run:
                    steps.append(SetupStep("ollama-model", "planned", " ".join(argv)))
                else:
                    self._emit(f"Pulling Ollama model {self.settings.ollama_model}...", None)
                    completed = self.runner(argv, 3600)
                    if completed.returncode != 0:
                        detail = (completed.stderr or completed.stdout).strip().splitlines()
                        raise SetupError(
                            f"Ollama model pull failed: {detail[-1][:300] if detail else 'unknown error'}",
                            hint=f"Run: ollama pull {self.settings.ollama_model}",
                        )
                    steps.append(SetupStep("ollama-model", "installed", self.settings.ollama_model))
        return steps

    def _selected_items(
        self, *, languages: tuple[str, ...], groups: tuple[str, ...]
    ) -> tuple[DownloadItem, ...]:
        catalog = items_for(languages=languages, groups=groups)
        if self.items == items_for():
            return catalog
        wanted_languages = {"all", *[language.lower() for language in languages]}
        wanted_groups = {group.lower() for group in groups}
        return tuple(
            item
            for item in self.items
            if item.group in wanted_groups
            and (item.language == "all" or item.language in wanted_languages)
        )

    def download_models(
        self,
        *,
        languages: tuple[str, ...] = ("en", "hi"),
        groups: tuple[str, ...] = ("vosk", "whisper", "piper"),
        yes: bool = False,
    ) -> list[DownloadResult]:
        selected = self._selected_items(languages=languages, groups=groups)
        if not yes:
            plan = download_plan(selected)
            raise ApprovalRequired(
                f"Downloading {plan['count']} model file(s), about {plan['approx_mb']} MB, needs confirmation.",
                hint="Re-run with --yes or use the setup page and confirm the download.",
            )
        if self.dry_run:
            return [
                DownloadResult(item.id, self.root / item.destination, "planned", f"~{item.approx_mb} MB")
                for item in selected
            ]
        results = self.downloader.ensure_many(selected)
        self.configure()
        return results

    def configure(self) -> dict[str, str]:
        root = self.root
        vosk_en = discover_vosk_model(root, "en")
        vosk_hi = discover_vosk_model(root, "hi")
        piper_voices = discover_piper_voices(root)
        piper_en = piper_voices.get("en") or (
            root / "models" / "piper" / "en_US-lessac-medium.onnx"
        )
        piper_hi = piper_voices.get("hi") or (
            root / "models" / "piper" / "hi_IN-pratham-medium.onnx"
        )
        whisper_bin = self.find_whisper_binary()
        whisper_model = self.find_whisper_model()
        piper_bin = self.find_piper_binary()
        fallback_piper = piper_en if piper_en.is_file() else piper_hi
        values = {
            "vosk_en": str(vosk_en) if vosk_en else "",
            "vosk_hi": str(vosk_hi) if vosk_hi else "",
            "whisper_bin": str(whisper_bin) if whisper_bin else "",
            "whisper_model": str(whisper_model) if whisper_model else "",
            "piper_bin": str(piper_bin) if piper_bin else "",
            "piper_model": str(fallback_piper) if fallback_piper.is_file() else "",
            "piper_en": str(piper_en) if piper_en.is_file() else "",
            "piper_hi": str(piper_hi) if piper_hi.is_file() else "",
        }
        if not any(values.values()):
            return values
        if self.dry_run:
            return values
        update_voice_config(self.settings.config_file, **values)
        self._emit("Voice configuration updated.", 1.0)
        return values

    def find_whisper_model(self) -> Path | None:
        models = self.root / "models"
        if not models.is_dir():
            return None
        for name in ("ggml-base.bin", "ggml-base.en.bin", "ggml-small.bin"):
            candidate = models / name
            if candidate.is_file():
                return candidate
        return next(iter(sorted(models.glob("ggml-*.bin"))), None)

    def find_whisper_binary(self) -> Path | None:
        candidates = [self.root / "tools" / "whisper.cpp", Path(sys.executable).parent]
        for base in candidates:
            if not base.is_dir():
                continue
            for name in ("whisper-cli.exe", "whisper-cli", "main.exe"):
                found = next((path for path in sorted(base.rglob(name)) if path.is_file()), None)
                if found is not None:
                    return found
        for name in ("whisper-cli", "whisper", "main"):
            found = shutil.which(name)
            if found:
                return Path(found)
        return None

    @staticmethod
    def find_piper_binary() -> Path | None:
        found = shutil.which("piper") or shutil.which("piper.exe")
        if found:
            return Path(found)
        executable_dir = Path(sys.executable).parent
        candidates = (
            executable_dir / "piper.exe",
            executable_dir / "piper",
            executable_dir / "Scripts" / "piper.exe",
            executable_dir / "Scripts" / "piper",
        )
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        return None

    def _reload(self) -> None:
        try:
            self.settings = Settings.load(self.settings.root, self.settings.config_file)
            self.downloader = Downloader(self.settings.root, progress=self.progress)
        except Exception:  # noqa: BLE001 - keep the setup report usable
            return

    def run_full(
        self,
        *,
        yes: bool = False,
        dependencies: bool = True,
        system: bool = True,
        models: bool = True,
        browser: bool = False,
        images: bool = False,
        pull_ollama: bool = False,
        languages: tuple[str, ...] = ("en", "hi"),
    ) -> dict[str, Any]:
        if not yes:
            raise ApprovalRequired(
                "MAHI setup will install dependencies and download local models.",
                hint="Review the plan, then re-run with --yes or confirm in the setup dashboard.",
            )
        steps: list[SetupStep] = []
        errors: list[str] = []
        if dependencies:
            try:
                steps.extend(
                    self.install_dependencies(groups=("voice",), yes=True, browser=browser, images=images)
                )
            except SetupError as exc:
                errors.append(exc.render())
        if system:
            try:
                steps.extend(self.install_system_dependencies(yes=True, pull_ollama=pull_ollama))
            except SetupError as exc:
                errors.append(exc.render())
        if models:
            try:
                results = self.download_models(languages=languages, yes=True)
                steps.extend(
                    SetupStep(result.item_id, result.status, str(result.path)) for result in results
                )
            except SetupError as exc:
                errors.append(exc.render())
        else:
            try:
                self.configure()
            except OSError as exc:
                errors.append(f"Could not update voice configuration: {exc}")
        self._reload()
        return {
            "ok": not errors,
            "dry_run": self.dry_run,
            "steps": [step.as_dict() for step in steps],
            "errors": errors,
            "status": self.status(),
        }

    def run_voice_setup(
        self,
        *,
        yes: bool = False,
        dependencies: bool = True,
        models: bool = True,
        languages: tuple[str, ...] = ("en", "hi"),
        test: bool = False,
    ) -> dict[str, Any]:
        if not yes:
            raise ApprovalRequired(
                "Voice setup will install local packages and download voice models.",
                hint="Re-run with --yes or confirm in the setup dashboard.",
            )
        steps: list[SetupStep] = []
        errors: list[str] = []
        if dependencies:
            try:
                steps.extend(self.install_dependencies(groups=("voice",), yes=True))
            except SetupError as exc:
                errors.append(exc.render())
        if models:
            try:
                results = self.download_models(languages=languages, yes=True)
                steps.extend(
                    SetupStep(result.item_id, result.status, str(result.path)) for result in results
                )
            except SetupError as exc:
                errors.append(exc.render())
        try:
            self.configure()
        except OSError as exc:
            errors.append(f"Could not update voice configuration: {exc}")
        self._reload()
        result = {
            "ok": not errors,
            "steps": [step.as_dict() for step in steps],
            "errors": errors,
            "status": self.status(),
        }
        if test:
            result["test_hint"] = "Run: mahi voice test --seconds 5"
        return result


def setup_service(settings: Settings, **kwargs: Any) -> SetupService:
    return SetupService(settings, **kwargs)
