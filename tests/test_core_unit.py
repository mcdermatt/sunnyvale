"""Unit tests for formatting, truncation, section splitting, and config."""

from __future__ import annotations

from sunnyvale.formatting import paginate_items, split_markdown_sections, truncate_text


def test_truncate_text_preserves_attribution() -> None:
    long_text = "word " * 500
    out, truncated = truncate_text(long_text, 200, source_url="https://example.com/doc")
    assert truncated is True
    assert len(out) <= 210
    assert "https://example.com/doc" in out


def test_split_markdown_sections() -> None:
    md = "Intro paragraph.\n\n# Overview\nFirst body.\n\n## Details\nSecond body."
    sections = split_markdown_sections(md)
    assert len(sections) == 3
    assert sections[0]["title"] == "Introduction"
    assert sections[1]["title"] == "Overview"
    assert sections[2]["title"] == "Details"


def test_paginate_items() -> None:
    res = paginate_items(list(range(25)), page=2, page_size=10)
    assert res["items"] == list(range(10, 20))
    assert res["has_more"] is True
    assert res["total"] == 25
