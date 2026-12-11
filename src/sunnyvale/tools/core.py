"""Core profile tools: web search, webpage extraction, and Wikipedia."""

from __future__ import annotations

import json

from mcp.server.mcpserver import MCPServer

from sunnyvale.providers.search import SearchProvider
from sunnyvale.providers.webpage import WebpageProvider
from sunnyvale.providers.wikipedia import WikipediaBackend
from sunnyvale.security import SecurityError


def register_core_tools(
    mcp: MCPServer,
    *,
    search_provider: SearchProvider,
    webpage_provider: WebpageProvider,
    wikipedia_provider: WikipediaBackend,
) -> None:
    """Register Core web search, webpage retrieval, and Wikipedia tools on an MCPServer instance."""

    @mcp.tool()
    async def web_search(
        query: str,
        category: str = "general",
        max_results: int = 10,
        domains: list[str] | None = None,
        time_range: str | None = None,
        provider: str | None = None,
    ) -> str:
        """Search the web via local SearXNG (or optional configured fallback).

        Args:
            query: Search query string.
            category: One of 'general', 'news', 'images', 'science', 'it'.
            max_results: Maximum results to return (1-25).
            domains: Optional list of domains to restrict search (e.g. ['docs.python.org']).
            time_range: Optional recency filter: 'day', 'week', 'month', or 'year'.
            provider: Optional explicit provider name ('searxng', 'brave', 'tavily', 'serpapi', 'exa').
        """
        result = await search_provider.search(
            query,
            category=category,
            max_results=max_results,
            domains=domains,
            time_range=time_range,
            provider=provider,
        )
        return json.dumps(result, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def read_webpage(
        url: str,
        max_chars: int = 16000,
        section: str | None = None,
        list_sections_only: bool = False,
        use_browser_fallback: bool = True,
    ) -> str:
        """Fetch a public webpage and extract clean Markdown with metadata and citations.

        Args:
            url: Public http/https URL to retrieve.
            max_chars: Output character budget (default 16000).
            section: Optional section index (e.g. '2') or heading substring to retrieve only that section.
            list_sections_only: If true, return only the heading outline and character counts.
            use_browser_fallback: If true, render with headless Chromium when JS shell is detected.
        """
        try:
            result = await webpage_provider.read_url(
                url,
                max_chars=max_chars,
                section=section,
                list_sections_only=list_sections_only,
                use_browser_fallback=use_browser_fallback,
            )
        except SecurityError as exc:
            result = {"url": url, "error": f"Security blocked: {exc}"}
        except Exception as exc:
            result = {"url": url, "error": str(exc)}
        return json.dumps(result, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def read_webpages(
        urls: list[str],
        max_chars_per_url: int = 6000,
    ) -> str:
        """Fetch and extract up to 10 public webpages concurrently.

        Args:
            urls: List of public http/https URLs (max 10).
            max_chars_per_url: Character budget per page.
        """
        result = await webpage_provider.read_urls(
            urls, max_chars_per_url=max_chars_per_url
        )
        return json.dumps(result, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def extract_links(
        url: str,
        same_domain_only: bool = False,
        max_links: int = 50,
    ) -> str:
        """Extract deduplicated links from a public webpage.

        Args:
            url: Public http/https URL.
            same_domain_only: If true, keep only links on the same hostname.
            max_links: Maximum links to return (default 50).
        """
        try:
            result = await webpage_provider.extract_links(
                url, same_domain_only=same_domain_only, max_links=max_links
            )
        except SecurityError as exc:
            result = {"url": url, "error": f"Security blocked: {exc}"}
        except Exception as exc:
            result = {"url": url, "error": str(exc)}
        return json.dumps(result, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def wikipedia_search(query: str, limit: int = 8) -> str:
        """Search Wikipedia articles via the official MediaWiki API.

        Args:
            query: Search query string.
            limit: Maximum number of matching articles (1-20).
        """
        result = await wikipedia_provider.search(query, limit=limit)
        return json.dumps(result, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def wikipedia_article(
        title: str,
        max_chars: int = 12000,
        include_references: bool = False,
    ) -> str:
        """Retrieve a Wikipedia article, its sections outline, and redirect/disambiguation status.

        Args:
            title: Exact or approximate Wikipedia article title (redirects resolved automatically).
            max_chars: Output character budget.
            include_references: If true, include external reference URLs.
        """
        result = await wikipedia_provider.get_article(
            title, max_chars=max_chars, include_references=include_references
        )
        return json.dumps(result, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def wikipedia_section(
        title: str,
        section: str,
        max_chars: int = 10000,
    ) -> str:
        """Retrieve a specific section of a Wikipedia article by index or heading name.

        Args:
            title: Wikipedia article title.
            section: Section index (from wikipedia_article) or heading substring.
            max_chars: Output character budget.
        """
        result = await wikipedia_provider.get_section(
            title, section, max_chars=max_chars
        )
        return json.dumps(result, indent=2, ensure_ascii=False)
