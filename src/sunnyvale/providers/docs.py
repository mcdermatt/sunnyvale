"""Technical documentation provider backed by Context7 REST API (+ official docs fallback)."""

from __future__ import annotations

import logging
from typing import Any

from sunnyvale.config import Settings, get_settings
from sunnyvale.formatting import truncate_text
from sunnyvale.http_client import SafeHTTPClient
from sunnyvale.providers.search import SearchProvider
from sunnyvale.providers.webpage import WebpageProvider
from sunnyvale.security import wrap_untrusted_content

logger = logging.getLogger("sunnyvale.providers.docs")

CONTEXT7_BASE = "https://context7.com"


class DocsProvider:
    """Version-specific technical documentation retrieval via Context7 with official-docs fallback."""

    def __init__(
        self,
        http: SafeHTTPClient,
        search_provider: SearchProvider,
        webpage_provider: WebpageProvider,
        settings: Settings | None = None,
    ) -> None:
        self._http = http
        self._search = search_provider
        self._webpage = webpage_provider
        self._settings = settings or get_settings()

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self._settings.context7_api_key:
            headers["Authorization"] = f"Bearer {self._settings.context7_api_key}"
        return headers

    async def resolve_library(self, library_name: str, *, max_results: int = 8) -> dict[str, Any]:
        """Resolve a human-readable library name to Context7 library IDs and versions."""
        resp = await self._http.get(
            f"{CONTEXT7_BASE}/api/v2/libs/search",
            provider="context7",
            params={"libraryName": library_name, "query": library_name},
            headers=self._headers(),
            cache_ttl=3600,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Context7 library search failed (HTTP {resp.status_code}): {resp.text[:200]}")

        data = resp.json()
        raw = data.get("results") if isinstance(data, dict) else data
        if not isinstance(raw, list):
            raw = []

        libraries = []
        for item in raw[:max_results]:
            libraries.append(
                {
                    "id": item.get("id"),
                    "title": item.get("title") or item.get("name"),
                    "description": item.get("description"),
                    "versions": item.get("versions"),
                    "trust_score": item.get("trustScore") or item.get("benchmarkScore"),
                    "total_snippets": item.get("totalSnippets"),
                }
            )
        return {
            "provider": "context7",
            "query": library_name,
            "total_returned": len(libraries),
            "libraries": libraries,
        }

    async def query_docs(
        self,
        library_id: str,
        query: str,
        *,
        version: str | None = None,
        max_chars: int = 14000,
    ) -> dict[str, Any]:
        """Query version-specific documentation and code snippets from Context7."""
        params: dict[str, Any] = {
            "libraryId": library_id,
            "query": query,
            "type": "txt",
        }
        if version:
            params["version"] = version

        resp = await self._http.get(
            f"{CONTEXT7_BASE}/api/v2/context",
            provider="context7",
            params=params,
            headers=self._headers(),
            cache_ttl=3600,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Context7 docs query failed (HTTP {resp.status_code}): {resp.text[:200]}")

        source_url = f"{CONTEXT7_BASE}{library_id if library_id.startswith('/') else '/' + library_id}"
        text = resp.text.strip()
        trimmed, truncated = truncate_text(text, max_chars, source_url=source_url)
        return {
            "provider": "context7",
            "library_id": library_id,
            "version": version,
            "query": query,
            "source_url": source_url,
            "truncated": truncated,
            "content": wrap_untrusted_content(trimmed, source_url, "technical_docs"),
        }

    async def search_official_docs(
        self,
        library: str,
        topic: str,
        *,
        version: str | None = None,
        max_chars: int = 12000,
    ) -> dict[str, Any]:
        """Try Context7 first; fall back to searching & reading official documentation sites."""
        try:
            resolved = await self.resolve_library(library, max_results=5)
            libs = resolved.get("libraries", [])
            if libs and libs[0].get("id"):
                lib_id = libs[0]["id"]
                docs = await self.query_docs(lib_id, topic, version=version, max_chars=max_chars)
                if docs.get("content") and len(docs["content"]) > 150:
                    docs["resolved_library"] = libs[0]
                    return docs
        except Exception as exc:
            logger.warning("Context7 lookup failed for '%s', falling back to web docs: %s", library, exc)

        ver_part = f" {version}" if version else ""
        search_res = await self._search.search(
            f"{library}{ver_part} {topic} official documentation",
            max_results=5,
        )
        results = search_res.get("results", [])
        if not results:
            return {"error": f"No documentation found for {library} ({topic})."}

        top_url = results[0]["url"]
        page = await self._webpage.read_url(top_url, max_chars=max_chars, use_browser_fallback=False)
        return {
            "provider": "official_docs_web_fallback",
            "library": library,
            "topic": topic,
            "version": version,
            "source_url": top_url,
            "alternatives": [{"title": r["title"], "url": r["url"]} for r in results[1:4]],
            "page": page,
        }
