"""Isolated Playwright headless Chromium browser automation provider."""

from __future__ import annotations

import asyncio
import logging
import os
import re
from pathlib import Path
from typing import Any

from playwright.async_api import BrowserContext, Page, Playwright, async_playwright

from sunnyvale.config import Settings, get_settings
from sunnyvale.formatting import truncate_text
from sunnyvale.security import (
    SecurityError,
    safe_child_path,
    validate_public_url,
    wrap_untrusted_content,
)

logger = logging.getLogger("sunnyvale.providers.browser")

_SENSITIVE_CLICK_RE = re.compile(
    r"(submit|buy|purchase|checkout|pay|order|delete|remove|upload|sign\s*in|log\s*in|register|post|send|confirm)",
    re.IGNORECASE,
)


class BrowserProvider:
    """Isolated headless Chromium manager with SSRF checks, ARIA snapshots, and write gating."""

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()
        self._lock = asyncio.Lock()
        self._pw: Playwright | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None

    async def _ensure_page(self) -> Page:
        if self._page is not None and not self._page.is_closed():
            return self._page

        if self._pw is None:
            self._pw = await async_playwright().start()

        profile_dir = self._settings.browser_profile_dir
        launch_env = dict(os.environ)
        local_lib_dir = self._settings.data_path / "libs" / "usr" / "lib" / "x86_64-linux-gnu"
        if local_lib_dir.is_dir():
            existing = launch_env.get("LD_LIBRARY_PATH", "")
            launch_env["LD_LIBRARY_PATH"] = (
                f"{local_lib_dir}:{existing}" if existing else str(local_lib_dir)
            )
        self._context = await self._pw.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            headless=self._settings.browser_headless,
            accept_downloads=True,
            viewport={"width": 1280, "height": 800},
            env=launch_env,
            args=["--disable-dev-shm-usage", "--no-sandbox"],
        )
        self._context.set_default_timeout(self._settings.browser_timeout_ms)
        page = self._context.pages[0] if self._context.pages else await self._context.new_page()

        # Intercept all outgoing browser requests to enforce SSRF protection on subresources/redirects
        async def _route_guard(route: Any) -> None:
            req_url = route.request.url
            if req_url.startswith(("data:", "blob:", "about:")):
                await route.continue_()
                return
            try:
                await validate_public_url(req_url)
                await route.continue_()
            except SecurityError:
                logger.warning("Browser blocked non-public request: %s", req_url)
                await route.abort("blockedbyclient")

        await page.route("**/*", _route_guard)
        self._page = page
        return page

    async def close(self) -> None:
        async with self._lock:
            if self._context is not None:
                try:
                    await self._context.close()
                except Exception:
                    pass
                self._context = None
                self._page = None
            if self._pw is not None:
                try:
                    await self._pw.stop()
                except Exception:
                    pass
                self._pw = None

    async def render_html(self, url: str) -> str:
        """Render a JS webpage in an isolated page and return its DOM HTML (used as SPA fallback)."""
        await validate_public_url(url)
        async with self._lock:
            page = await self._ensure_page()
            await page.goto(url, wait_until="domcontentloaded", timeout=self._settings.browser_timeout_ms)
            try:
                await page.wait_for_load_state("networkidle", timeout=6000)
            except Exception:
                pass
            return await page.content()

    async def navigate(self, url: str, *, max_chars: int = 12000) -> dict[str, Any]:
        """Navigate to a public URL and return title, final URL, and ARIA accessibility snapshot."""
        await validate_public_url(url)
        async with self._lock:
            page = await self._ensure_page()
            await page.goto(url, wait_until="domcontentloaded", timeout=self._settings.browser_timeout_ms)
            try:
                await page.wait_for_load_state("networkidle", timeout=5000)
            except Exception:
                pass
            title = await page.title()
            final_url = page.url
            aria = await self._get_aria_tree(page)
            trimmed, truncated = truncate_text(aria, max_chars, source_url=final_url)
            return {
                "url": final_url,
                "title": title,
                "truncated": truncated,
                "accessibility_tree": wrap_untrusted_content(trimmed, final_url, "browser_aria"),
            }

    @staticmethod
    async def _get_aria_tree(page: Page) -> str:
        try:
            return await page.locator("body").aria_snapshot()
        except Exception:
            text = await page.inner_text("body")
            return text.strip()

    async def read_current_page(self, *, max_chars: int = 14000) -> dict[str, Any]:
        """Return clean rendered text of the currently open browser page."""
        async with self._lock:
            page = await self._ensure_page()
            final_url = page.url
            title = await page.title()
            text = await page.inner_text("body")
            trimmed, truncated = truncate_text(text.strip(), max_chars, source_url=final_url)
            return {
                "url": final_url,
                "title": title,
                "truncated": truncated,
                "content": wrap_untrusted_content(trimmed, final_url, "browser_text"),
            }

    async def accessibility_snapshot(self, *, max_chars: int = 14000) -> dict[str, Any]:
        """Return structured ARIA accessibility tree of the current page for text-only models."""
        async with self._lock:
            page = await self._ensure_page()
            final_url = page.url
            title = await page.title()
            aria = await self._get_aria_tree(page)
            trimmed, truncated = truncate_text(aria, max_chars, source_url=final_url)
            return {
                "url": final_url,
                "title": title,
                "truncated": truncated,
                "accessibility_tree": wrap_untrusted_content(trimmed, final_url, "browser_aria"),
            }

    async def click(self, selector: str) -> dict[str, Any]:
        """Click an element by CSS/text selector (write/submit elements gated by default)."""
        if not self._settings.browser_allow_writes and _SENSITIVE_CLICK_RE.search(selector):
            raise SecurityError(
                "Clicking potentially consequential/write elements is disabled by default "
                "(SUNNYVALE_BROWSER_ALLOW_WRITES=false)."
            )
        async with self._lock:
            page = await self._ensure_page()
            locator = page.locator(selector).first
            if not self._settings.browser_allow_writes:
                tag = await locator.evaluate(
                    "el => ({tag: el.tagName, type: el.type || '', text: (el.innerText || el.value || '').slice(0, 80)})"
                )
                if tag.get("type", "").lower() in ("submit", "file") or _SENSITIVE_CLICK_RE.search(
                    tag.get("text", "")
                ):
                    raise SecurityError(
                        f"Blocked click on potentially consequential element ({tag}). "
                        "Set SUNNYVALE_BROWSER_ALLOW_WRITES=true only with explicit user approval."
                    )
            await locator.click(timeout=10000)
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=5000)
            except Exception:
                pass
            return {"status": "clicked", "selector": selector, "url": page.url, "title": await page.title()}

    async def fill(self, selector: str, text: str) -> dict[str, Any]:
        """Enter text into an input element (disabled by default unless SUNNYVALE_BROWSER_ALLOW_WRITES=true)."""
        if not self._settings.browser_allow_writes:
            raise SecurityError(
                "Browser text entry / form interaction is disabled by default "
                "(SUNNYVALE_BROWSER_ALLOW_WRITES=false). Enable only with explicit user approval."
            )
        async with self._lock:
            page = await self._ensure_page()
            await page.locator(selector).first.fill(text, timeout=10000)
            return {"status": "filled", "selector": selector, "url": page.url}

    async def scroll(self, direction: str = "down", amount: int = 600) -> dict[str, Any]:
        """Scroll the current page ('down', 'up', 'top', 'bottom')."""
        async with self._lock:
            page = await self._ensure_page()
            d = direction.lower().strip()
            if d == "top":
                await page.evaluate("window.scrollTo(0, 0)")
            elif d == "bottom":
                await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            elif d == "up":
                await page.evaluate(f"window.scrollBy(0, -{abs(amount)})")
            else:
                await page.evaluate(f"window.scrollBy(0, {abs(amount)})")
            pos = await page.evaluate("({y: window.scrollY, height: document.body.scrollHeight})")
            return {"status": "scrolled", "direction": d, "url": page.url, "position": pos}

    async def screenshot(self, filename: str = "screenshot.png", *, full_page: bool = False) -> dict[str, Any]:
        """Take a PNG screenshot and save it safely inside data/downloads/."""
        if not filename.lower().endswith(".png"):
            filename += ".png"
        target: Path = safe_child_path(self._settings.downloads_dir, filename)
        async with self._lock:
            page = await self._ensure_page()
            await page.screenshot(path=str(target), full_page=full_page)
            return {
                "status": "saved",
                "url": page.url,
                "path": str(target),
                "size_bytes": target.stat().st_size,
            }
