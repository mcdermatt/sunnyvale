"""Live integration tests for Phase 2 (Stack Overflow, GitHub, Docs, Science, PDF)."""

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
async def test_phase2_stackoverflow() -> None:
    search = await _call_tool(
        SUNNYVALE_URL,
        "stackoverflow_search",
        {
            "query": "python asyncio gather return_exceptions",
            "tags": ["python"],
            "accepted_only": True,
            "max_results": 3,
        },
    )
    assert search["total_returned"] >= 1
    qid = search["questions"][0]["question_id"]
    detail = await _call_tool(
        SUNNYVALE_URL,
        "stackoverflow_question",
        {"question_id": qid, "max_answers": 2, "max_chars": 6000},
    )
    assert detail["question_id"] == qid
    assert len(detail["answers_summary"]) >= 1
    assert "<untrusted_external_data" in detail["content"]


@pytest.mark.integration
async def test_phase2_github() -> None:
    repos = await _call_tool(
        SUNNYVALE_URL,
        "github_search_repos",
        {"query": "modelcontextprotocol python-sdk", "max_results": 5},
    )
    assert repos["total_returned"] >= 1
    readme = await _call_tool(
        SUNNYVALE_URL,
        "github_get_file",
        {"owner": "modelcontextprotocol", "repo": "python-sdk", "path": "README", "max_chars": 4000},
    )
    assert "mcp" in readme["content"].lower()
    assert "<untrusted_external_data" in readme["content"]


@pytest.mark.integration
async def test_phase2_technical_docs() -> None:
    docs = await _call_tool(
        SUNNYVALE_URL,
        "docs_lookup",
        {"library": "pydantic", "topic": "BaseModel field_validator", "max_chars": 4000},
    )
    assert "error" not in docs
    content_str = docs.get("content") or (docs.get("page") or {}).get("content", "")
    assert len(content_str) > 100


@pytest.mark.integration
async def test_phase2_science_and_pdf() -> None:
    papers = await _call_tool(
        SUNNYVALE_URL,
        "science_search",
        {
            "query": "LiDAR scan matching ICP SLAM",
            "sources": ["arxiv", "openalex", "crossref"],
            "max_results": 6,
        },
    )
    assert papers["total_deduplicated"] >= 1
    assert len(papers["providers_succeeded"]) >= 2

    # Resolve a known robotics LiDAR paper on arXiv (KISS-ICP: 2209.15397) and inspect + extract page 1
    details = await _call_tool(
        SUNNYVALE_URL,
        "science_paper_details",
        {"identifier": "2209.15397"},
    )
    paper = details["paper"]
    assert "kiss-icp" in paper["title"].lower()
    pdf_url = paper["pdf_url"]
    assert pdf_url and "arxiv.org/pdf" in pdf_url

    info = await _call_tool(SUNNYVALE_URL, "pdf_inspect", {"url": pdf_url})
    assert info["page_count"] >= 4

    pages = await _call_tool(
        SUNNYVALE_URL,
        "pdf_extract_pages",
        {"url": pdf_url, "start_page": 1, "end_page": 1, "max_chars": 5000},
    )
    assert "KISS-ICP" in pages["content"] or "LiDAR" in pages["content"]
    assert "<untrusted_external_data" in pages["content"]
