"""Deterministic formatting, output budgeting, truncation, and section splitting."""

from __future__ import annotations

import re
from typing import Any


def truncate_text(
    text: str,
    max_chars: int,
    source_url: str | None = None,
) -> tuple[str, bool]:
    """Truncate text cleanly at a line/word boundary while preserving source attribution."""
    if max_chars <= 0 or len(text) <= max_chars:
        return text, False

    footer = "\n\n[Truncated due to output budget."
    if source_url:
        footer += f" Source: {source_url}"
    footer += "]"

    cutoff = max(0, max_chars - len(footer))
    sliced = text[:cutoff]
    # Prefer breaking on a newline or space
    nl = sliced.rfind("\n")
    if nl > cutoff * 0.7:
        sliced = sliced[:nl]
    else:
        sp = sliced.rfind(" ")
        if sp > cutoff * 0.8:
            sliced = sliced[:sp]

    return sliced.rstrip() + footer, True


def split_markdown_sections(markdown_text: str) -> list[dict[str, Any]]:
    """Split Markdown document into heading-delimited sections for selective retrieval."""
    lines = markdown_text.splitlines()
    sections: list[dict[str, Any]] = []
    current_title = "Introduction"
    current_level = 0
    current_lines: list[str] = []

    heading_re = re.compile(r"^(#{1,6})\s+(.+?)\s*$")

    for line in lines:
        match = heading_re.match(line)
        if match:
            if current_lines or sections:
                body = "\n".join(current_lines).strip()
                if body or current_title != "Introduction":
                    sections.append(
                        {
                            "index": len(sections),
                            "level": current_level,
                            "title": current_title,
                            "char_count": len(body),
                            "content": body,
                        }
                    )
            current_level = len(match.group(1))
            current_title = match.group(2).strip()
            current_lines = []
        else:
            current_lines.append(line)

    body = "\n".join(current_lines).strip()
    if body or not sections:
        sections.append(
            {
                "index": len(sections),
                "level": current_level,
                "title": current_title,
                "char_count": len(body),
                "content": body,
            }
        )

    return sections


def paginate_items(
    items: list[Any],
    page: int = 1,
    page_size: int = 10,
) -> dict[str, Any]:
    """Return a deterministic paginated slice of items."""
    page = max(1, page)
    page_size = max(1, min(page_size, 50))
    total = len(items)
    start = (page - 1) * page_size
    end = start + page_size
    return {
        "items": items[start:end],
        "page": page,
        "page_size": page_size,
        "total": total,
        "has_more": end < total,
    }
