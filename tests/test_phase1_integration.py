"""Live integration tests for Phase 1 over MCP Streamable HTTP."""

from __future__ import annotations

import json

import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

SUNNYVALE_URL = "http://127.0.0.1:9000/mcp"


async def _call_tool(url: str, name: str, arguments: dict) -> dict:
    async with streamable_http_client(url) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            res = await session.call_tool(name, arguments)
            assert res.content, f"Empty response for tool {name}"
            return json.loads(res.content[0].text)


@pytest.mark.integration
async def test_phase1_list_tools_and_capabilities() -> None:
    async with streamable_http_client(SUNNYVALE_URL) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            tools = await session.list_tools()
            names = {t.name for t in tools.tools}
            assert "web_search" in names
            assert "read_webpage" in names
            assert "wikipedia_search" in names
            assert "list_capabilities" in names

    caps = await _call_tool(SUNNYVALE_URL, "list_capabilities", {})
    assert caps["server"] == "sunnyvale"
    assert caps["searxng_healthy"] is True


@pytest.mark.integration
async def test_phase1_web_search() -> None:
    data = await _call_tool(
        SUNNYVALE_URL,
        "web_search",
        {"query": "Model Context Protocol Streamable HTTP", "max_results": 5},
    )
    assert data["provider"] == "searxng"
    assert data["total_returned"] >= 1
    assert data["results"][0]["url"].startswith("http")


@pytest.mark.integration
async def test_phase1_read_webpage_and_ssrf_block() -> None:
    page = await _call_tool(
        SUNNYVALE_URL,
        "read_webpage",
        {"url": "https://example.com", "max_chars": 4000, "use_browser_fallback": False},
    )
    assert page["metadata"].get("title") == "Example Domain"
    assert "documentation examples" in page["content"]
    assert "<untrusted_external_data" in page["content"]

    blocked = await _call_tool(
        SUNNYVALE_URL,
        "read_webpage",
        {"url": "http://127.0.0.1:8080/health", "use_browser_fallback": False},
    )
    assert "Security blocked" in blocked.get("error", "")


@pytest.mark.integration
async def test_phase1_wikipedia() -> None:
    search = await _call_tool(
        SUNNYVALE_URL,
        "wikipedia_search",
        {"query": "Simultaneous localization and mapping", "limit": 5},
    )
    assert search["total_returned"] >= 1
    article = await _call_tool(
        SUNNYVALE_URL,
        "wikipedia_article",
        {"title": "Simultaneous localization and mapping", "max_chars": 3000},
    )
    assert "mapping" in article["content"].lower()
    assert len(article["sections"]) >= 1
