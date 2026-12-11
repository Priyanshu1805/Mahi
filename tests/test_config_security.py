"""Configuration, path sandbox, redaction, and schema validator tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.agents.schemas import (
    validate,
    validate_agent_contract_definition,
    validate_or_raise,
)
from app.core.config import PROJECT_ROOT, Settings
from app.core.errors import PathViolation, SchemaValidationError, UsageError
from app.security.paths import PathGuard
from app.security.redaction import redact


def test_default_settings_load() -> None:
    settings = Settings.load()
    assert settings.root == PROJECT_ROOT
    assert settings.ollama_model
    assert settings.db_path.parent == settings.data_dir
    assert settings.input_dir.is_dir()


def test_toml_overrides_are_applied(tmp_path: Path) -> None:
    root = tmp_path / "home"
    (root / "config").mkdir(parents=True)
    (root / "config" / "config.toml").write_text(
        """
[llm]
model = "tiny-test:1b"
timeout_seconds = 7
retries = 0

[video]
profile = "square_1080"

[safety]
require_publish_approval = false
""",
        encoding="utf-8",
    )
    settings = Settings.load(root=root)
    assert settings.ollama_model == "tiny-test:1b"
    assert settings.ollama_timeout_s == 7
    assert settings.ollama_retries == 0
    assert settings.video_profile == "square_1080"
    assert settings.require_publish_approval is False


def test_environment_overrides_toml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "home"
    (root / "config").mkdir(parents=True)
    (root / "config" / "config.toml").write_text("[llm]\nmodel = \"from-file\"\n", encoding="utf-8")
    monkeypatch.setenv("MAHI_OLLAMA_MODEL", "from-env")
    monkeypatch.setenv("MAHI_OLLAMA_URL", "http://127.0.0.1:12345/")
    settings = Settings.load(root=root)
    assert settings.ollama_model == "from-env"
    assert settings.ollama_base_url == "http://127.0.0.1:12345"


def test_invalid_toml_is_actionable(tmp_path: Path) -> None:
    root = tmp_path / "home"
    (root / "config").mkdir(parents=True)
    (root / "config" / "config.toml").write_text("[llm\nmodel = 1", encoding="utf-8")
    with pytest.raises(UsageError) as excinfo:
        Settings.load(root=root)
    assert "Invalid TOML" in excinfo.value.message


def test_path_guard_allows_inside_and_rejects_outside(tmp_path: Path) -> None:
    root = tmp_path / "mahi"
    root.mkdir()
    guard = PathGuard([root])
    inside = root / "input" / "clip.mp4"
    inside.parent.mkdir()
    inside.write_bytes(b"x")

    assert guard.resolve("input/clip.mp4", must_exist=True) == inside.resolve()
    with pytest.raises(PathViolation):
        guard.resolve("../outside.txt")
    with pytest.raises(PathViolation):
        guard.resolve(tmp_path / "outside.txt")
    with pytest.raises(PathViolation):
        guard.resolve("input/missing.mp4", must_exist=True)


def test_path_guard_rejects_symlink_escape(tmp_path: Path) -> None:
    root = tmp_path / "mahi"
    root.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    link = root / "link.txt"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available on this platform")
    guard = PathGuard([root])
    with pytest.raises(PathViolation):
        guard.resolve("link.txt", must_exist=True)


def test_unique_path_never_overwrites(tmp_path: Path) -> None:
    guard = PathGuard([tmp_path])
    target = tmp_path / "out.mp4"
    target.write_bytes(b"a")
    assert guard.unique_path(target) == tmp_path / "out_1.mp4"
    (tmp_path / "out_1.mp4").write_bytes(b"b")
    assert guard.unique_path(target) == tmp_path / "out_2.mp4"


def test_redaction_removes_credentials() -> None:
    text = "key sk-abcdef1234567890 token=supersecret password: hunter2 bearer abcdefghijkl"
    cleaned = redact(text)
    assert "sk-abcdef" not in cleaned
    assert "supersecret" not in cleaned
    assert "hunter2" not in cleaned
    assert "[REDACTED" in cleaned


def test_schema_validator_accepts_and_rejects() -> None:
    schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "minLength": 2},
            "count": {"type": "integer", "minimum": 1},
            "tags": {"type": "array", "items": {"type": "string"}, "minItems": 1},
            "mode": {"enum": ["a", "b"]},
        },
        "required": ["name", "count"],
        "additionalProperties": False,
    }
    assert validate({"name": "ok", "count": 2, "tags": ["x"], "mode": "a"}, schema) == []
    assert validate({"name": "x", "count": 0}, schema)
    assert validate({"name": "ok", "count": 1, "extra": True}, schema)
    assert validate({"name": "ok", "count": 1.5}, schema)


def test_validate_or_raise() -> None:
    with pytest.raises(SchemaValidationError):
        validate_or_raise({"a": 1}, {"type": "object", "required": ["b"]}, context="demo")


def test_contract_validation_catches_missing_fields(registry) -> None:
    data = registry.get("A01").as_dict()
    assert validate_agent_contract_definition(data) == []
    broken = dict(data)
    broken["id"] = "X1"
    broken["allowed_tools"] = "ffmpeg"
    problems = validate_agent_contract_definition(broken)
    assert any("id must look like" in problem for problem in problems)
    assert any("allowed_tools" in problem for problem in problems)
