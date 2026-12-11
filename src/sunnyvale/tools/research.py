"""Research profile tools: scientific literature search, citation graphs, and PDF extraction."""

from __future__ import annotations

import json

from mcp.server.mcpserver import MCPServer

from sunnyvale.providers.pdf import PDFProvider
from sunnyvale.providers.science import ScienceProvider
from sunnyvale.security import SecurityError
from sunnyvale.services.research import ResearchService


def register_research_tools(
    mcp: MCPServer,
    *,
    science_provider: ScienceProvider,
    pdf_provider: PDFProvider,
    research_service: ResearchService,
) -> None:
    """Register scientific literature, PDF extraction, and high-level deterministic research tools."""

    @mcp.tool()
    async def research(
        query: str,
        sources: list[str] | None = None,
        max_results: int = 10,
        fetch_full_text: bool = False,
        time_range: str | None = None,
    ) -> str:
        """High-level deterministic multi-source research: searches concurrently, deduplicates, ranks, and returns cited evidence.

        Args:
            query: Research question or topic.
            sources: Subset of ['web', 'wikipedia', 'stackoverflow', 'github', 'science', 'docs']. Defaults to ['web', 'wikipedia', 'science'].
            max_results: Max ranked results to return (1-20).
            fetch_full_text: If true, concurrently fetches full text of the top 3 results.
            time_range: Optional recency filter for web search ('day', 'week', 'month', 'year').
        """
        res = await research_service.research(
            query,
            sources=sources,
            max_results=max_results,
            fetch_full_text=fetch_full_text,
            time_range=time_range,
        )
        return json.dumps(res, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def research_coding(
        query: str,
        language: str | None = None,
        max_results: int = 10,
    ) -> str:
        """High-level coding problem research across Stack Overflow, GitHub, and web concurrently."""
        res = await research_service.research_coding(
            query, language=language, max_results=max_results
        )
        return json.dumps(res, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def research_science(
        query: str,
        max_results: int = 10,
        year_from: int | None = None,
    ) -> str:
        """High-level scientific topic research combining arXiv, OpenAlex, Semantic Scholar, Crossref, and Wikipedia."""
        res = await research_service.research_science(
            query, max_results=max_results, year_from=year_from
        )
        return json.dumps(res, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def compare_sources(urls: list[str], max_chars_per_url: int = 4500) -> str:
        """Concurrently fetch up to 6 URLs and return structured side-by-side excerpts and metadata."""
        res = await research_service.compare_sources(
            urls, max_chars_per_url=max_chars_per_url
        )
        return json.dumps(res, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def science_search(
        query: str,
        sources: list[str] | None = None,
        max_results: int = 10,
        year_from: int | None = None,
    ) -> str:
        """Search scientific papers concurrently across arXiv, OpenAlex, Semantic Scholar, and Crossref.

        Args:
            query: Research topic (e.g. 'LiDAR scan matching ICP NDT').
            sources: Optional subset of ['arxiv', 'openalex', 'semantic_scholar', 'crossref'].
            max_results: Max deduplicated papers to return (1-25).
            year_from: Optional minimum publication year.
        """
        res = await science_provider.search_papers(
            query, sources=sources, max_results=max_results, year_from=year_from
        )
        return json.dumps(res, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def science_paper_details(identifier: str) -> str:
        """Resolve a DOI, arXiv ID (e.g. '2102.07089'), or Semantic Scholar ID into full metadata & PDF URL."""
        res = await science_provider.resolve_paper(identifier)
        return json.dumps(res, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def science_paper_graph(
        identifier: str,
        kind: str = "citations",
        limit: int = 10,
    ) -> str:
        """Find citing papers ('citations'), referenced papers ('references'), or 'related' papers.

        Args:
            identifier: DOI, arXiv ID, or Semantic Scholar paper ID.
            kind: 'citations', 'references', or 'related'.
            limit: Max papers to return (1-25).
        """
        res = await science_provider.get_citations_and_references(
            identifier, kind=kind, limit=limit
        )
        return json.dumps(res, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def pdf_inspect(url: str) -> str:
        """Inspect a publicly accessible PDF's metadata, page count, and table of contents."""
        try:
            res = await pdf_provider.inspect_pdf(url)
        except SecurityError as exc:
            res = {"url": url, "error": f"Security blocked: {exc}"}
        except Exception as exc:
            res = {"url": url, "error": str(exc)}
        return json.dumps(res, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def pdf_extract_pages(
        url: str,
        start_page: int = 1,
        end_page: int | None = None,
        section_title: str | None = None,
        max_chars: int = 16000,
    ) -> str:
        """Extract specific pages (1-indexed) or a TOC section from a publicly accessible PDF.

        Args:
            url: Public URL of the PDF (e.g. an arXiv PDF URL).
            start_page: First page to extract (1-indexed).
            end_page: Last page to extract (inclusive; defaults to start_page + 2, max 10 pages/call).
            section_title: Optional TOC heading substring to extract instead of manual page numbers.
            max_chars: Output character budget.
        """
        try:
            res = await pdf_provider.extract_pages(
                url,
                start_page=start_page,
                end_page=end_page,
                section_title=section_title,
                max_chars=max_chars,
            )
        except SecurityError as exc:
            res = {"url": url, "error": f"Security blocked: {exc}"}
        except Exception as exc:
            res = {"url": url, "error": str(exc)}
        return json.dumps(res, indent=2, ensure_ascii=False)
