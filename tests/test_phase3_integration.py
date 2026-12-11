"""Live integration tests for Phase 3 (Browser automation, high-level research, capability profiles)."""

from __future__ import annotations

import json

import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

BASE = "http://127.0.0.1:9000"


async def _list_tools(url: str) -> set[str]:
    async with streamable_http_client(url) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            res = await session.list_tools()
            return {t.name for t in res.tools}


async def _call_tool(url: str, name: str, arguments: dict) -> dict:
    async with streamable_http_client(url) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            res = await session.call_tool(name, arguments)
            assert res.content, f"Empty response for {name}"
            return json.loads(res.content[0].text)


@pytest.mark.integration
async def test_phase3_capability_profiles_isolated() -> None:
    core_tools = await _list_tools(f"{BASE}/mcp/core")
    coding_tools = await _list_tools(f"{BASE}/mcp/coding")
    browser_tools = await _list_tools(f"{BASE}/mcp/browser")

    assert "web_search" in core_tools and "github_search_repos" not in core_tools
    assert "github_search_repos" in coding_tools and "web_search" not in coding_tools
    assert "browser_navigate" in browser_tools and "web_search" not in browser_tools


@pytest.mark.integration
async def test_phase3_browser_navigate_aria_and_write_gate() -> None:
    # Navigate to a real JS-capable page and inspect its ARIA accessibility tree
    nav = await _call_tool(
        f"{BASE}/mcp/browser",
        "browser_navigate",
        {"url": "https://quotes.toscrape.com/js/", "max_chars": 6000},
    )
    assert "error" not in nav, f"Browser navigate error: {nav}"
    assert "Quotes to Scrape" in nav.get("title", "")
    # JS-rendered quote text should appear in the rendered ARIA tree
    assert "Einstein" in nav["accessibility_tree"] or "quote" in nav["accessibility_tree"].lower()

    # SSRF block in browser
    ssrf = await _call_tool(
        f"{BASE}/mcp/browser",
        "browser_navigate",
        {"url": "http://127.0.0.1:8080/health"},
    )
    assert "Security blocked" in ssrf.get("error", "")

    # Write gating in browser (form fill disabled by default)
    fill_blocked = await _call_tool(
        f"{BASE}/mcp/browser",
        "browser_fill",
        {"selector": "input", "text": "test"},
    )
    assert "Security blocked" in fill_blocked.get("error", "")


@pytest.mark.integration
async def test_phase3_high_level_concurrent_research() -> None:
    res = await _call_tool(
        f"{BASE}/mcp",
        "research",
        {
            "query": "iterative closest point LiDAR SLAM",
            "sources": ["web", "wikipedia", "science"],
            "max_results": 8,
            "fetch_full_text": False,
        },
    )
    assert len(res["sources_succeeded"]) >= 2
    assert res["total_results"] >= 3
    assert all("url" in item and "score" in item for item in res["results"])
