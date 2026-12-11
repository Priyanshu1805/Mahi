"""Safe streaming downloads and archive extraction for setup."""

from __future__ import annotations

import hashlib
import shutil
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from app.core.errors import SetupError
from app.setup.catalog import DownloadItem

Progress = Callable[[str, float | None], None]


@dataclass(frozen=True)
class DownloadResult:
    item_id: str
    path: Path
    status: str
    detail: str = ""

    def as_dict(self) -> dict[str, str]:
        return {
            "id": self.item_id,
            "path": str(self.path),
            "status": self.status,
            "detail": self.detail,
        }


class Downloader:
    def __init__(
        self,
        root: Path,
        *,
        progress: Progress | None = None,
        timeout_s: int = 60,
        chunk_bytes: int = 1024 * 1024,
    ) -> None:
        self.root = Path(root).resolve()
        self.progress = progress or (lambda _message, _fraction: None)
        self.timeout_s = timeout_s
        self.chunk_bytes = chunk_bytes
        self.work_dir = self.root / ".mahi-downloads"

    def _emit(self, message: str, fraction: float | None = None) -> None:
        self.progress(message, fraction)

    def _target(self, item: DownloadItem) -> Path:
        target = (self.root / item.destination).resolve()
        try:
            target.relative_to(self.root)
        except ValueError as exc:
            raise SetupError(f"Unsafe setup destination: {item.destination}") from exc
        return target

    def is_installed(self, item: DownloadItem) -> bool:
        target = self._target(item)
        if item.archive:
            if item.archive == "zip-model":
                return target.is_dir() and any(target.rglob(item.archive_find or "conf"))
            if item.archive == "zip-tool":
                return target.is_dir() and any(target.rglob(item.archive_find or "whisper-cli.exe"))
            return target.exists()
        return (
            target.is_file()
            and target.stat().st_size >= max(1, item.min_bytes)
        )

    def ensure_many(self, items: Iterable[DownloadItem]) -> list[DownloadResult]:
        return [self.ensure(item) for item in items]

    def ensure(self, item: DownloadItem) -> DownloadResult:
        target = self._target(item)
        if self.is_installed(item):
            self._emit(f"{item.label}: already installed", 1.0)
            return DownloadResult(item.id, target, "skipped", "already installed")
        if item.archive:
            return self._ensure_archive(item, target)
        return self._ensure_file(item, target)

    def _download_to(self, item: DownloadItem, destination: Path) -> Path:
        parsed = urllib.parse.urlparse(item.url)
        if parsed.scheme not in {"https", "http"} or not parsed.netloc:
            raise SetupError(f"Refusing a non-HTTP model URL for {item.id}.")
        destination.parent.mkdir(parents=True, exist_ok=True)
        part = destination.with_name(destination.name + ".part")
        part.unlink(missing_ok=True)
        request = urllib.request.Request(
            item.url,
            headers={"User-Agent": "MAHI-setup/3.0"},
        )
        digest = hashlib.sha256()
        received = 0
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                total = int(response.headers.get("Content-Length") or 0)
                with part.open("wb") as handle:
                    while True:
                        chunk = response.read(self.chunk_bytes)
                        if not chunk:
                            break
                        handle.write(chunk)
                        digest.update(chunk)
                        received += len(chunk)
                        fraction = (received / total) if total else None
                        self._emit(f"Downloading {item.label}: {received // (1024 * 1024)} MB", fraction)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            part.unlink(missing_ok=True)
            raise SetupError(
                f"Could not download {item.label}: {exc}",
                hint="Check the internet connection, proxy, and Windows Defender/firewall.",
            ) from exc
        if received < max(1, item.min_bytes):
            part.unlink(missing_ok=True)
            raise SetupError(
                f"Downloaded {item.label} is too small ({received} bytes).",
                hint="The server may have returned an error page; retry setup.",
            )
        actual = digest.hexdigest()
        if item.sha256 and actual.lower() != item.sha256.lower():
            part.unlink(missing_ok=True)
            raise SetupError(
                f"Checksum mismatch for {item.label}.",
                hint="Delete the partial download and retry; the file may be corrupted.",
            )
        part.replace(destination)
        self._emit(f"{item.label}: downloaded", 1.0)
        return destination

    def _ensure_file(self, item: DownloadItem, target: Path) -> DownloadResult:
        target.parent.mkdir(parents=True, exist_ok=True)
        downloaded = self._download_to(item, target)
        if not downloaded.is_file() or downloaded.stat().st_size < max(1, item.min_bytes):
            raise SetupError(f"{item.label} did not produce a usable file.")
        return DownloadResult(item.id, downloaded, "downloaded")

    def _ensure_archive(self, item: DownloadItem, target: Path) -> DownloadResult:
        self.work_dir.mkdir(parents=True, exist_ok=True)
        archive = self.work_dir / f"{item.id}.zip"
        self._download_to(item, archive)
        extract_dir = self.work_dir / f"{item.id}-extract"
        shutil.rmtree(extract_dir, ignore_errors=True)
        extract_dir.mkdir(parents=True, exist_ok=True)
        try:
            self._safe_extract(archive, extract_dir)
            if item.archive == "zip-model":
                source = self._find_dir_with(extract_dir, item.archive_find or "conf")
                if source is None:
                    raise SetupError(
                        f"{item.label} did not contain a model folder.",
                        hint="The archive layout changed; update MAHI setup or download manually.",
                    )
            elif item.archive == "zip-tool":
                binary = self._find_file(extract_dir, item.archive_find or "whisper-cli.exe")
                if binary is None:
                    binary = self._find_file(extract_dir, "main.exe")
                if binary is None:
                    raise SetupError(f"{item.label} did not contain a runnable binary.")
                source = binary.parent
            else:
                source = extract_dir
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                if target.is_dir():
                    shutil.rmtree(target)
                else:
                    target.unlink()
            shutil.move(str(source), str(target))
            result_path = target
            if item.archive == "zip-tool":
                found = self._find_file(target, item.archive_find or "whisper-cli.exe")
                if found is not None:
                    result_path = found
            return DownloadResult(item.id, result_path, "downloaded")
        finally:
            shutil.rmtree(extract_dir, ignore_errors=True)
            archive.unlink(missing_ok=True)

    @staticmethod
    def _safe_extract(archive: Path, destination: Path) -> None:
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                name = Path(info.filename)
                if name.is_absolute() or ".." in name.parts:
                    raise SetupError(f"Unsafe path inside {archive.name}: {info.filename}")
                mode = (info.external_attr >> 16) & 0o170000
                if mode == 0o120000:
                    raise SetupError(f"Symlinks are not allowed inside {archive.name}.")
            zf.extractall(destination)

    @staticmethod
    def _find_dir_with(root: Path, marker: str) -> Path | None:
        candidates = [path for path in root.rglob(marker) if path.name == marker]
        if not candidates:
            return None
        candidates.sort(key=lambda path: len(path.parts))
        return candidates[0].parent

    @staticmethod
    def _find_file(root: Path, name: str) -> Path | None:
        for path in sorted(root.rglob(name)):
            if path.is_file():
                return path
        return None


def verify_download_plan(items: Iterable[DownloadItem]) -> dict[str, object]:
    items = tuple(items)
    return {
        "count": len(items),
        "approx_mb": sum(item.approx_mb for item in items),
        "items": [item.as_dict() for item in items],
    }


def temp_workdir(prefix: str = "mahi-setup-") -> Path:
    return Path(tempfile.mkdtemp(prefix=prefix))
