"""Setup, download, config, and dependency installer tests."""

from __future__ import annotations

import contextlib
import functools
import hashlib
import http.server
import threading
import tomllib
import zipfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.config import Settings
from app.core.errors import ApprovalRequired, SetupError
from app.setup.catalog import DownloadItem
from app.setup.config_update import update_toml, update_voice_config
from app.setup.downloader import Downloader
from app.setup.service import SetupService


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_args: object) -> None:
        return


@contextlib.contextmanager
def serve(directory: Path):
    handler = functools.partial(QuietHandler, directory=str(directory))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def make_zip(path: Path, files: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return path


def test_downloader_extracts_vosk_style_model(tmp_path: Path) -> None:
    with serve(tmp_path) as base:
        archive = make_zip(
            tmp_path / "model.zip",
            {"vosk-model-small/conf/model.conf": b"x", "vosk-model-small/am/final.mdl": b"y"},
        )
        item = DownloadItem(
            "test-vosk",
            "Test Vosk model",
            base + "/" + archive.name,
            "models/vosk-en",
            group="vosk",
            language="en",
            min_bytes=1,
            archive="zip-model",
            archive_find="conf",
        )
        downloader = Downloader(tmp_path / "root")
        result = downloader.ensure(item)
        assert result.status == "downloaded"
        assert (tmp_path / "root" / "models" / "vosk-en" / "conf" / "model.conf").is_file()
        assert (tmp_path / "root" / "models" / "vosk-en" / "am" / "final.mdl").is_file()
        assert downloader.ensure(item).status == "skipped"


def test_downloader_extracts_tool_and_checksum(tmp_path: Path) -> None:
    with serve(tmp_path) as base:
        archive = make_zip(
            tmp_path / "whisper.zip",
            {"Release/whisper-cli.exe": b"binary", "Release/ggml.dll": b"dll"},
        )
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        item = DownloadItem(
            "test-whisper",
            "Test whisper tool",
            base + "/" + archive.name,
            "tools/whisper.cpp",
            group="whisper",
            min_bytes=1,
            sha256=digest,
            archive="zip-tool",
            archive_find="whisper-cli.exe",
        )
        result = Downloader(tmp_path / "root").ensure(item)
        assert result.path.name == "whisper-cli.exe"
        assert result.path.is_file()
        assert (tmp_path / "root" / "tools" / "whisper.cpp" / "ggml.dll").is_file()


def test_downloader_rejects_zip_path_traversal(tmp_path: Path) -> None:
    with serve(tmp_path) as base:
        archive = make_zip(tmp_path / "evil.zip", {"../escape.txt": b"bad", "conf/x": b"ok"})
        item = DownloadItem(
            "evil",
            "Evil archive",
            base + "/" + archive.name,
            "models/evil",
            min_bytes=1,
            archive="zip-model",
            archive_find="conf",
        )
        with pytest.raises(SetupError, match="Unsafe path"):
            Downloader(tmp_path / "root").ensure(item)
        assert not (tmp_path / "escape.txt").exists()


def test_downloader_rejects_checksum_mismatch(tmp_path: Path) -> None:
    payload = tmp_path / "model.bin"
    payload.write_bytes(b"payload")
    with serve(tmp_path) as base:
        item = DownloadItem(
            "bad-hash",
            "Bad hash",
            base + "/" + payload.name,
            "models/model.bin",
            min_bytes=1,
            sha256="0" * 64,
        )
        with pytest.raises(SetupError, match="Checksum mismatch"):
            Downloader(tmp_path / "root").ensure(item)
        assert not (tmp_path / "root" / "models" / "model.bin").exists()


def test_config_update_preserves_comments_and_other_keys(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text(
        "# keep me\n[llm]\nmodel = \"qwen2.5:3b\"\n\n[voice]\nstt_language = \"auto\"\n",
        encoding="utf-8",
    )
    update_voice_config(
        config,
        vosk_en=str(tmp_path / "models" / "vosk-en"),
        piper_en=str(tmp_path / "models" / "piper" / "en.onnx"),
        piper_hi=str(tmp_path / "models" / "piper" / "hi.onnx"),
    )
    text = config.read_text(encoding="utf-8")
    assert "# keep me" in text
    parsed = tomllib.loads(text)
    assert parsed["llm"]["model"] == "qwen2.5:3b"
    assert parsed["voice"]["stt_language"] == "auto"
    assert parsed["voice"]["vosk_model_en"].endswith("vosk-en")
    assert parsed["voice"]["models"]["en"].endswith("en.onnx")
    assert parsed["voice"]["models"]["hi"].endswith("hi.onnx")


def test_config_update_does_not_clear_existing_paths_on_partial_setup(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    update_toml(config, {"voice": {"vosk_model_en": "existing", "whisper_bin": "keep"}})
    update_voice_config(config, vosk_hi="new-hi")
    parsed = tomllib.loads(config.read_text(encoding="utf-8"))
    assert parsed["voice"]["vosk_model_en"] == "existing"
    assert parsed["voice"]["whisper_bin"] == "keep"
    assert parsed["voice"]["vosk_model_hi"] == "new-hi"


def test_dependency_installer_uses_pip_without_shell(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def runner(argv, _timeout):
        calls.append(list(argv))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    settings = replace(
        Settings.load(),
        root=tmp_path,
        config_file=tmp_path / "config.toml",
        input_dir=tmp_path / "input",
        output_dir=tmp_path / "output",
        data_dir=tmp_path / "data",
        logs_dir=tmp_path / "logs",
        allowed_roots=(tmp_path,),
    )
    settings.ensure_dirs()
    service = SetupService(settings, runner=runner)
    steps = service.install_dependencies(yes=True)
    assert steps[0].status == "installed"
    assert calls and calls[0][1:4] == ["-m", "pip", "install"]
    assert "vosk>=0.3.45" in calls[0]


def test_dependency_installer_requires_confirmation(tmp_path: Path) -> None:
    settings = replace(Settings.load(), root=tmp_path, config_file=tmp_path / "config.toml")
    with pytest.raises(ApprovalRequired):
        SetupService(settings).install_dependencies(yes=False)


def test_download_models_updates_config_from_downloaded_item(tmp_path: Path) -> None:
    with serve(tmp_path) as base:
        archive = make_zip(tmp_path / "vosk.zip", {"nested/conf/model.conf": b"x"})
        item = DownloadItem(
            "vosk-en",
            "Vosk test",
            base + "/" + archive.name,
            "models/vosk-en",
            group="vosk",
            language="en",
            min_bytes=1,
            archive="zip-model",
            archive_find="conf",
        )
        settings = replace(
            Settings.load(),
            root=tmp_path,
            config_file=tmp_path / "config.toml",
            input_dir=tmp_path / "input",
            output_dir=tmp_path / "output",
            data_dir=tmp_path / "data",
            logs_dir=tmp_path / "logs",
            allowed_roots=(tmp_path,),
        )
        settings.ensure_dirs()
        service = SetupService(
            settings,
            items=(item,),
            downloader=Downloader(tmp_path, progress=lambda *_args: None),
        )
        results = service.download_models(languages=("en",), groups=("vosk",), yes=True)
        assert results[0].status == "downloaded"
        parsed = tomllib.loads((tmp_path / "config.toml").read_text(encoding="utf-8"))
        assert parsed["voice"]["vosk_model_en"].endswith("models/vosk-en")


def test_setup_status_is_honest_about_missing_components(tmp_path: Path) -> None:
    settings = replace(
        Settings.load(),
        root=tmp_path,
        config_file=tmp_path / "config.toml",
        input_dir=tmp_path / "input",
        output_dir=tmp_path / "output",
        data_dir=tmp_path / "data",
        logs_dir=tmp_path / "logs",
        allowed_roots=(tmp_path,),
        vosk_model_en="",
        vosk_model_hi="",
        whisper_bin="",
        whisper_model="",
        piper_bin="",
        piper_model="",
        piper_voices=(),
    )
    settings.ensure_dirs()
    report = SetupService(settings).status()
    checks = {row["id"]: row for row in report["checks"]}
    assert checks["microphone"]["status"] == "warn"
    assert checks["vosk"]["status"] == "warn"
    assert checks["whisper"]["status"] == "warn"
    assert checks["piper"]["status"] == "warn"
    assert report["voice_ready"] is False


def test_setup_plan_lists_pinned_free_models() -> None:
    plan = SetupService(Settings.load()).plan()
    assert plan["count"] >= 8
    assert plan["approx_mb"] > 300
    assert all(str(item["url"]).startswith("https://") for item in plan["items"])


def test_full_setup_dry_run_does_not_write_models(tmp_path: Path) -> None:
    settings = replace(
        Settings.load(),
        root=tmp_path,
        config_file=tmp_path / "config.toml",
        input_dir=tmp_path / "input",
        output_dir=tmp_path / "output",
        data_dir=tmp_path / "data",
        logs_dir=tmp_path / "logs",
        allowed_roots=(tmp_path,),
    )
    settings.ensure_dirs()
    report = SetupService(settings, dry_run=True).run_full(
        yes=True, dependencies=False, system=False, models=True, languages=("en",)
    )
    assert report["ok"] is True
    assert report["dry_run"] is True
    assert any(step["status"] == "planned" for step in report["steps"])
    assert not (tmp_path / "models").exists()


def test_configure_discovers_custom_vosk_whisper_and_piper_names(tmp_path: Path) -> None:
    from app.setup.service import SetupService

    (tmp_path / "models" / "vosk-model-small-en-us-0.15" / "conf").mkdir(parents=True)
    (tmp_path / "models" / "ggml-small.bin").write_bytes(b"model")
    (tmp_path / "models" / "piper").mkdir(parents=True)
    (tmp_path / "models" / "piper" / "en_US-amy-medium.onnx").write_bytes(b"voice")
    (tmp_path / "models" / "piper" / "hi_IN-pratham-medium.onnx").write_bytes(b"voice")
    settings = replace(
        Settings.load(),
        root=tmp_path,
        config_file=tmp_path / "config.toml",
        input_dir=tmp_path / "input",
        output_dir=tmp_path / "output",
        data_dir=tmp_path / "data",
        logs_dir=tmp_path / "logs",
        allowed_roots=(tmp_path,),
    )
    settings.ensure_dirs()
    values = SetupService(settings).configure()
    assert values["vosk_en"].endswith("vosk-model-small-en-us-0.15")
    assert values["whisper_model"].endswith("ggml-small.bin")
    assert values["piper_en"].endswith("en_US-amy-medium.onnx")
    assert values["piper_hi"].endswith("hi_IN-pratham-medium.onnx")
    assert values["piper_model"].endswith("en_US-amy-medium.onnx")
