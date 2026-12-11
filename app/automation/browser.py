"""Optional Playwright browser automation, restricted to http(s) URLs."""

from __future__ import annotations

import importlib.util
import logging
import urllib.parse
from pathlib import Path
from typing import Any, Self

from app.core.errors import BrowserError
from app.security.paths import PathGuard


def _playwright_present() -> bool:
    return importlib.util.find_spec("playwright") is not None


class BrowserSession:
    def __init__(
        self,
        guard: PathGuard,
        *,
        headless: bool = True,
        timeout_ms: int = 30_000,
    ) -> None:
        self.guard = guard
        self.headless = headless
        self.timeout_ms = timeout_ms
        self._playwright: Any = None
        self._browser: Any = None
        self._page: Any = None

    @property
    def available(self) -> bool:
        return _playwright_present()

    def status(self) -> dict[str, Any]:
        return {
            "backend": "playwright",
            "available": self.available,
            "headless": self.headless,
            "hint": ""
            if self.available
            else "pip install playwright && python -m playwright install chromium",
        }

    @staticmethod
    def _validate_url(url: str) -> str:
        parsed = urllib.parse.urlparse(str(url).strip())
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise BrowserError("Browser URLs must start with http:// or https://.")
        return parsed.geturl()

    def start(self) -> BrowserSession:
        if not self.available:
            raise BrowserError(
                "Playwright is not installed.",
                hint="pip install playwright && python -m playwright install chromium",
            )
        try:
            from playwright.sync_api import sync_playwright

            self._playwright = sync_playwright().start()
            self._browser = self._playwright.chromium.launch(headless=self.headless)
            self._page = self._browser.new_page()
            self._page.set_default_timeout(self.timeout_ms)
        except Exception as exc:
            self.close()
            raise BrowserError(
                f"Could not start Chromium: {exc}",
                hint="Run 'python -m playwright install chromium' and retry.",
            ) from exc
        return self

    def goto(self, url: str) -> dict[str, Any]:
        page = self._require_page()
        target = self._validate_url(url)
        try:
            response = page.goto(target, wait_until="domcontentloaded")
            return {
                "url": page.url,
                "title": page.title(),
                "status": response.status if response is not None else None,
            }
        except Exception as exc:
            raise BrowserError(f"Could not open {target}: {exc}") from exc

    def click(self, selector: str) -> None:
        try:
            self._require_page().click(selector)
        except Exception as exc:
            raise BrowserError(f"Could not click '{selector}': {exc}") from exc

    def fill(self, selector: str, value: str) -> None:
        try:
            self._require_page().fill(selector, value)
        except Exception as exc:
            raise BrowserError(f"Could not fill '{selector}': {exc}") from exc

    def text(self, selector: str) -> str:
        try:
            return self._require_page().inner_text(selector)
        except Exception as exc:
            raise BrowserError(f"Could not read '{selector}': {exc}") from exc

    def screenshot(self, output: str | Path) -> Path:
        path = self.guard.unique_path(self.guard.resolve(output))
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._require_page().screenshot(path=str(path), full_page=True)
        except Exception as exc:
            raise BrowserError(f"Could not save screenshot: {exc}") from exc
        return path

    def close(self) -> None:
        if self._browser is not None:
            try:
                self._browser.close()
            except Exception:
                logging.getLogger("mahi.browser").debug("browser close failed", exc_info=True)
            self._browser = None
        if self._playwright is not None:
            try:
                self._playwright.stop()
            except Exception:
                logging.getLogger("mahi.browser").debug("playwright stop failed", exc_info=True)
            self._playwright = None
        self._page = None

    def _require_page(self) -> Any:
        if self._page is None:
            raise BrowserError("Browser session is not started; call start() first.")
        return self._page

    def __enter__(self) -> Self:
        return self.start()

    def __exit__(self, *_exc: object) -> None:
        self.close()
