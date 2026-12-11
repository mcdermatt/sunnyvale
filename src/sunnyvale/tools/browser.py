"""Browser profile tools: isolated headless Chromium navigation, ARIA inspection, and safe interaction."""

from __future__ import annotations

import json

from mcp.server.mcpserver import MCPServer

from sunnyvale.providers.browser import BrowserProvider
from sunnyvale.security import SecurityError


def register_browser_tools(mcp: MCPServer, *, browser_provider: BrowserProvider) -> None:
    """Register isolated Playwright browser automation tools."""

    @mcp.tool()
    async def browser_navigate(url: str, max_chars: int = 12000) -> str:
        """Navigate isolated headless Chromium to a public URL and return its ARIA accessibility tree."""
        try:
            res = await browser_provider.navigate(url, max_chars=max_chars)
        except SecurityError as exc:
            res = {"url": url, "error": f"Security blocked: {exc}"}
        except Exception as exc:
            res = {"url": url, "error": str(exc)}
        return json.dumps(res, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def browser_read_page(max_chars: int = 14000) -> str:
        """Read clean rendered text from the currently open browser page."""
        try:
            res = await browser_provider.read_current_page(max_chars=max_chars)
        except Exception as exc:
            res = {"error": str(exc)}
        return json.dumps(res, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def browser_accessibility_tree(max_chars: int = 14000) -> str:
        """Return the structured ARIA accessibility tree of the current page (optimized for text-only models)."""
        try:
            res = await browser_provider.accessibility_snapshot(max_chars=max_chars)
        except Exception as exc:
            res = {"error": str(exc)}
        return json.dumps(res, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def browser_click(selector: str) -> str:
        """Click an element by CSS/text selector (write/submit/login elements blocked by default)."""
        try:
            res = await browser_provider.click(selector)
        except SecurityError as exc:
            res = {"selector": selector, "error": f"Security blocked: {exc}"}
        except Exception as exc:
            res = {"selector": selector, "error": str(exc)}
        return json.dumps(res, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def browser_fill(selector: str, text: str) -> str:
        """Enter text into a form input (disabled by default unless SUNNYVALE_BROWSER_ALLOW_WRITES=true)."""
        try:
            res = await browser_provider.fill(selector, text)
        except SecurityError as exc:
            res = {"selector": selector, "error": f"Security blocked: {exc}"}
        except Exception as exc:
            res = {"selector": selector, "error": str(exc)}
        return json.dumps(res, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def browser_scroll(direction: str = "down", amount: int = 600) -> str:
        """Scroll the current browser page ('down', 'up', 'top', or 'bottom')."""
        try:
            res = await browser_provider.scroll(direction=direction, amount=amount)
        except Exception as exc:
            res = {"error": str(exc)}
        return json.dumps(res, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def browser_screenshot(filename: str = "screenshot.png", full_page: bool = False) -> str:
        """Capture a PNG screenshot of the current page into Sunnyvale's isolated downloads directory."""
        try:
            res = await browser_provider.screenshot(filename=filename, full_page=full_page)
        except SecurityError as exc:
            res = {"error": f"Security blocked: {exc}"}
        except Exception as exc:
            res = {"error": str(exc)}
        return json.dumps(res, indent=2, ensure_ascii=False)
