"""Release packaging tests exercise the same builder used by GitHub Actions."""

from __future__ import annotations

import importlib.util
import json
import zipfile
from pathlib import Path

from app.core.config import PROJECT_ROOT


def _builder():
    path = PROJECT_ROOT / "scripts" / "build_release.py"
    spec = importlib.util.spec_from_file_location("mahi_build_release", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_release_archive_has_checksum_manifest_and_excludes_local_state(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    (root / "app").mkdir(parents=True)
    (root / "app" / "main.py").write_text("print('ok')\n", encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs" / "guide.md").write_text("guide\n", encoding="utf-8")
    (root / "data").mkdir()
    (root / "data" / "mahi.db").write_text("secret local state\n", encoding="utf-8")
    (root / "pyproject.toml").write_text(
        '[project]\nname = "mahi-test"\nversion = "3.0.1"\n', encoding="utf-8"
    )
    (root / "README.md").write_text("readme\n", encoding="utf-8")
    (root / "INSTALL-UPDATES.md").write_text("updates\n", encoding="utf-8")

    module = _builder()
    result = module.build_release(root)

    archive = Path(result["archive"])
    assert archive.is_file()
    assert Path(result["checksum"]).read_text(encoding="utf-8").startswith(result["sha256"])
    manifest = json.loads(Path(result["manifest"]).read_text(encoding="utf-8"))
    assert manifest["version"] == "3.0.1"
    assert manifest["file_count"] == len(manifest["files"])
    names = zipfile.ZipFile(archive).namelist()
    assert "app/main.py" in names
    assert "INSTALL-UPDATES.md" in names
    assert not any(name.startswith("data/") for name in names)
