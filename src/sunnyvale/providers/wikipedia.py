"""Wikipedia provider backed by official MediaWiki APIs (pluggable for future offline Kiwix)."""

from __future__ import annotations

import logging
import re
from typing import Any, Protocol

from bs4 import BeautifulSoup

from sunnyvale.config import Settings, get_settings
from sunnyvale.formatting import truncate_text
from sunnyvale.http_client import SafeHTTPClient
from sunnyvale.security import wrap_untrusted_content

logger = logging.getLogger("sunnyvale.providers.wikipedia")


class WikipediaBackend(Protocol):
    """Abstract interface so an offline Kiwix backend can be plugged in later."""

    async def search(self, query: str, limit: int = 8) -> dict[str, Any]: ...
    async def get_article(
        self, title: str, *, max_chars: int = 12000, include_references: bool = False
    ) -> dict[str, Any]: ...
    async def get_section(
        self, title: str, section: str, *, max_chars: int = 10000
    ) -> dict[str, Any]: ...


class MediaWikiBackend:
    """Official Wikipedia MediaWiki Action + REST API implementation."""

    def __init__(self, http: SafeHTTPClient, settings: Settings | None = None) -> None:
        self._http = http
        self._settings = settings or get_settings()
        lang = self._settings.wikipedia_lang.strip() or "en"
        self._api_url = f"https://{lang}.wikipedia.org/w/api.php"
        self._page_base = f"https://{lang}.wikipedia.org/wiki/"

    async def search(self, query: str, limit: int = 8) -> dict[str, Any]:
        limit = max(1, min(limit, 20))
        resp = await self._http.get(
            self._api_url,
            provider="wikipedia",
            params={
                "action": "query",
                "list": "search",
                "srsearch": query,
                "srlimit": limit,
                "srprop": "snippet|timestamp|wordcount|redirecttitle",
                "format": "json",
            },
            cache_ttl=3600,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Wikipedia search failed with HTTP {resp.status_code}")

        data = resp.json()
        items = data.get("query", {}).get("search", [])
        results = []
        for item in items:
            title = item.get("title", "")
            snippet = BeautifulSoup(item.get("snippet", ""), "lxml").get_text(" ").strip()
            results.append(
                {
                    "title": title,
                    "pageid": item.get("pageid"),
                    "snippet": snippet,
                    "wordcount": item.get("wordcount"),
                    "timestamp": item.get("timestamp"),
                    "url": self._page_base + title.replace(" ", "_"),
                }
            )
        return {
            "backend": "mediawiki",
            "query": query,
            "total_returned": len(results),
            "results": results,
        }

    async def get_article(
        self,
        title: str,
        *,
        max_chars: int = 12000,
        include_references: bool = False,
    ) -> dict[str, Any]:
        """Retrieve article summary, sections list, redirect/disambiguation info, and text."""
        resp = await self._http.get(
            self._api_url,
            provider="wikipedia",
            params={
                "action": "query",
                "titles": title,
                "redirects": 1,
                "prop": "extracts|info|pageprops",
                "explaintext": 1,
                "inprop": "url",
                "format": "json",
            },
            cache_ttl=3600,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Wikipedia article fetch failed with HTTP {resp.status_code}")

        data = resp.json()
        query_block = data.get("query", {})
        redirects = query_block.get("redirects", [])
        pages = query_block.get("pages", {})
        if not pages:
            return {"error": f"No Wikipedia page found for '{title}'."}

        page = next(iter(pages.values()))
        if "missing" in page:
            return {"error": f"Wikipedia article '{title}' does not exist."}

        canonical_title = page.get("title", title)
        full_url = page.get("fullurl") or (self._page_base + canonical_title.replace(" ", "_"))
        pageprops = page.get("pageprops", {})
        is_disambiguation = "disambiguation" in pageprops
        extract = page.get("extract", "")

        # Fetch section table of contents via action=parse
        sections = await self._list_sections(canonical_title)
        references: list[str] = []
        if include_references:
            references = await self._get_external_references(canonical_title)

        text, truncated = truncate_text(extract, max_chars, source_url=full_url)
        result: dict[str, Any] = {
            "backend": "mediawiki",
            "title": canonical_title,
            "pageid": page.get("pageid"),
            "url": full_url,
            "redirected_from": [r.get("from") for r in redirects] if redirects else None,
            "is_disambiguation": is_disambiguation,
            "sections": sections,
            "truncated": truncated,
            "total_chars": len(extract),
            "content": wrap_untrusted_content(text, full_url, "wikipedia"),
        }
        if include_references:
            result["references"] = references
        return result

    async def _list_sections(self, title: str) -> list[dict[str, Any]]:
        try:
            resp = await self._http.get(
                self._api_url,
                provider="wikipedia",
                params={
                    "action": "parse",
                    "page": title,
                    "prop": "sections",
                    "redirects": 1,
                    "format": "json",
                },
                cache_ttl=3600,
            )
            if resp.status_code != 200:
                return []
            raw_sections = resp.json().get("parse", {}).get("sections", [])
            return [
                {
                    "index": s.get("index"),
                    "level": int(s.get("toclevel", 1)),
                    "title": s.get("line", ""),
                }
                for s in raw_sections
            ]
        except Exception:
            return []

    async def _get_external_references(self, title: str, limit: int = 30) -> list[str]:
        try:
            resp = await self._http.get(
                self._api_url,
                provider="wikipedia",
                params={
                    "action": "parse",
                    "page": title,
                    "prop": "externallinks",
                    "redirects": 1,
                    "format": "json",
                },
                cache_ttl=3600,
            )
            if resp.status_code != 200:
                return []
            links = resp.json().get("parse", {}).get("externallinks", [])
            return links[:limit]
        except Exception:
            return []

    async def get_section(
        self, title: str, section: str, *, max_chars: int = 10000
    ) -> dict[str, Any]:
        """Retrieve a specific Wikipedia section by index or heading name."""
        sections = await self._list_sections(title)
        target_index: str | None = None
        target_name: str | None = None

        if section.isdigit():
            target_index = section
            for s in sections:
                if str(s["index"]) == section:
                    target_name = s["title"]
                    break
        else:
            needle = section.lower().strip()
            for s in sections:
                if needle in s["title"].lower():
                    target_index = str(s["index"])
                    target_name = s["title"]
                    break

        if target_index is None:
            return {
                "title": title,
                "error": f"Section '{section}' not found.",
                "available_sections": sections,
            }

        resp = await self._http.get(
            self._api_url,
            provider="wikipedia",
            params={
                "action": "parse",
                "page": title,
                "section": target_index,
                "prop": "text",
                "redirects": 1,
                "format": "json",
            },
            cache_ttl=3600,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Wikipedia section fetch failed with HTTP {resp.status_code}")

        parse_data = resp.json().get("parse", {})
        canonical = parse_data.get("title", title)
        html = (parse_data.get("text") or {}).get("*", "")
        soup = BeautifulSoup(html, "lxml")
        for tag in soup(["style", "script", "sup"]):
            tag.decompose()
        plain = re.sub(r"\n{3,}", "\n\n", soup.get_text("\n")).strip()
        url = self._page_base + canonical.replace(" ", "_")
        text, truncated = truncate_text(plain, max_chars, source_url=url)
        return {
            "backend": "mediawiki",
            "title": canonical,
            "section_index": target_index,
            "section_title": target_name or section,
            "url": url,
            "truncated": truncated,
            "content": wrap_untrusted_content(text, url, "wikipedia_section"),
        }


def create_wikipedia_provider(
    http: SafeHTTPClient, settings: Settings | None = None
) -> WikipediaBackend:
    """Factory that allows future addition of an offline Kiwix backend."""
    cfg = settings or get_settings()
    if cfg.wikipedia_backend.lower() == "mediawiki":
        return MediaWikiBackend(http, cfg)
    raise ValueError(
        f"Unsupported Wikipedia backend '{cfg.wikipedia_backend}'. Currently supported: mediawiki."
    )
