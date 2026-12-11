"""Knowledge profile tools: persistent SQLite + FTS5 knowledge storage and retrieval."""

from __future__ import annotations

import json

from mcp.server.mcpserver import MCPServer

from sunnyvale.services.knowledge import KnowledgeStore


def register_knowledge_tools(mcp: MCPServer, *, knowledge_store: KnowledgeStore) -> None:
    """Register persistent knowledge management tools."""

    @mcp.tool()
    async def knowledge_save(
        title: str,
        content: str,
        tags: list[str] | None = None,
        source_url: str | None = None,
        source_type: str | None = None,
        notes: str | None = None,
    ) -> str:
        """Save curated, persistent knowledge with provenance and tags (survives server restarts).

        Args:
            title: Short descriptive title.
            content: Knowledge body (facts, architecture notes, verified findings, references).
            tags: Optional list of tags (e.g. ['slam', 'wheatley', 'lidar']).
            source_url: Optional provenance URL.
            source_type: Optional source category (e.g. 'paper', 'docs', 'manual').
            notes: Optional extra context or caveats.
        """
        res = await knowledge_store.save(
            title,
            content,
            tags=tags,
            source_url=source_url,
            source_type=source_type,
            notes=notes,
        )
        return json.dumps(res, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def knowledge_search(
        query: str,
        tags: list[str] | None = None,
        limit: int = 10,
    ) -> str:
        """Full-text search (SQLite FTS5) across saved persistent knowledge records."""
        res = await knowledge_store.search(query, tags=tags, limit=limit)
        return json.dumps(res, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def knowledge_get(record_id: str) -> str:
        """Retrieve a full persistent knowledge record by ID."""
        res = await knowledge_store.get(record_id)
        return json.dumps(res, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def knowledge_list(
        tag: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> str:
        """List saved persistent knowledge records, optionally filtered by tag."""
        res = await knowledge_store.list_records(tag=tag, page=page, page_size=page_size)
        return json.dumps(res, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def knowledge_delete(record_id: str, confirm: bool = False) -> str:
        """Delete a persistent knowledge record by ID (requires confirm=true)."""
        res = await knowledge_store.delete(record_id, confirm=confirm)
        return json.dumps(res, indent=2, ensure_ascii=False)
