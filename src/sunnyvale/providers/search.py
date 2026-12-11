"""Web search provider: primary self-hosted SearXNG + optional credentialed fallbacks."""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import urlparse

from sunnyvale.config import Settings, get_settings
from sunnyvale.http_client import SafeHTTPClient

logger = logging.getLogger("sunnyvale.providers.search")

_TIME_RANGE_MAP = {
    "day": "day",
    "week": "week",
    "month": "month",
    "year": "year",
}

_CATEGORY_MAP = {
    "general": "general",
    "web": "general",
    "news": "news",
    "images": "images",
    "science": "science",
    "it": "it",
}


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str
    published_date: str | None = None
    source: str = "searxng"
    engines: list[str] | None = None
    category: str = "general"
    image_url: str | None = None
    score: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v is not None}


class SearchProvider:
    """Self-hosted SearXNG search with optional commercial fallbacks (disabled without keys)."""

    def __init__(self, http: SafeHTTPClient, settings: Settings | None = None) -> None:
        self._http = http
        self._settings = settings or get_settings()

    def available_providers(self) -> list[str]:
        providers = ["searxng"]
        if self._settings.brave_search_api_key:
            providers.append("brave")
        if self._settings.tavily_api_key:
            providers.append("tavily")
        if self._settings.serpapi_api_key:
            providers.append("serpapi")
        if self._settings.exa_api_key:
            providers.append("exa")
        return providers

    async def searxng_healthy(self) -> bool:
        try:
            resp = await self._http.get(
                f"{self._settings.searxng_url.rstrip('/')}/healthz",
                provider="searxng",
                allow_private=True,
                cache_ttl=0,
                max_retries=0,
                timeout=3.0,
            )
            return resp.status_code == 200
        except Exception:
            return False

    async def search(
        self,
        query: str,
        *,
        category: str = "general",
        max_results: int = 10,
        domains: list[str] | None = None,
        time_range: str | None = None,
        language: str = "en",
        provider: str | None = None,
    ) -> dict[str, Any]:
        """Execute a search query using SearXNG first, falling back only if configured."""
        max_results = max(1, min(max_results, 25))
        effective_query = query.strip()
        if domains:
            domain_clause = " OR ".join(f"site:{d.strip()}" for d in domains if d.strip())
            if domain_clause:
                effective_query = f"({effective_query}) ({domain_clause})"

        cat = _CATEGORY_MAP.get(category.lower(), "general")
        tr = _TIME_RANGE_MAP.get((time_range or "").lower()) if time_range else None

        order = [provider] if provider else self.available_providers()
        errors: list[dict[str, str]] = []

        for prov in order:
            try:
                if prov == "searxng":
                    results = await self._search_searxng(
                        effective_query,
                        category=cat,
                        max_results=max_results,
                        time_range=tr,
                        language=language,
                    )
                elif prov == "brave" and self._settings.brave_search_api_key:
                    results = await self._search_brave(
                        effective_query, category=cat, max_results=max_results, time_range=tr
                    )
                elif prov == "tavily" and self._settings.tavily_api_key:
                    results = await self._search_tavily(
                        effective_query, category=cat, max_results=max_results, domains=domains
                    )
                elif prov == "serpapi" and self._settings.serpapi_api_key:
                    results = await self._search_serpapi(
                        effective_query, category=cat, max_results=max_results
                    )
                elif prov == "exa" and self._settings.exa_api_key:
                    results = await self._search_exa(
                        effective_query, max_results=max_results, domains=domains
                    )
                else:
                    errors.append(
                        {
                            "provider": str(prov),
                            "error": "Provider not configured or missing credentials.",
                        }
                    )
                    continue

                if domains:
                    allowed = tuple(d.lower().lstrip(".") for d in domains if d.strip())
                    filtered = [
                        r
                        for r in results
                        if any(
                            (urlparse(r.url).hostname or "").lower().endswith(dom)
                            for dom in allowed
                        )
                    ]
                    if filtered:
                        results = filtered

                return {
                    "query": query,
                    "effective_query": effective_query,
                    "provider": prov,
                    "category": cat,
                    "time_range": tr,
                    "total_returned": len(results),
                    "results": [r.to_dict() for r in results[:max_results]],
                    "warnings": errors,
                }
            except Exception as exc:
                logger.warning("Search provider '%s' failed: %s", prov, exc)
                errors.append({"provider": str(prov), "error": str(exc)})

        return {
            "query": query,
            "effective_query": effective_query,
            "provider": None,
            "category": cat,
            "time_range": tr,
            "total_returned": 0,
            "results": [],
            "warnings": errors,
            "error": "All configured search providers failed or were unavailable.",
        }

    async def _search_searxng(
        self,
        query: str,
        *,
        category: str,
        max_results: int,
        time_range: str | None,
        language: str,
    ) -> list[SearchResult]:
        params: dict[str, Any] = {
            "q": query,
            "format": "json",
            "categories": category,
            "language": language,
        }
        if time_range:
            params["time_range"] = time_range

        resp = await self._http.get(
            f"{self._settings.searxng_url.rstrip('/')}/search",
            provider="searxng",
            params=params,
            allow_private=True,  # SearXNG is our trusted local service
            cache_ttl=900,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"SearXNG returned HTTP {resp.status_code}")

        data = resp.json()
        raw_results = data.get("results", [])
        results: list[SearchResult] = []
        seen: set[str] = set()
        for item in raw_results:
            url = item.get("url") or ""
            if not url or url in seen:
                continue
            seen.add(url)
            results.append(
                SearchResult(
                    title=(item.get("title") or "").strip() or url,
                    url=url,
                    snippet=(item.get("content") or "").strip(),
                    published_date=item.get("publishedDate") or item.get("pubdate"),
                    source="searxng",
                    engines=item.get("engines") or ([item["engine"]] if item.get("engine") else None),
                    category=category,
                    image_url=item.get("img_src") or item.get("thumbnail_src"),
                    score=item.get("score"),
                )
            )
            if len(results) >= max_results:
                break
        return results

    async def _search_brave(
        self,
        query: str,
        *,
        category: str,
        max_results: int,
        time_range: str | None,
    ) -> list[SearchResult]:
        endpoint = "https://api.search.brave.com/res/v1/web/search"
        if category == "news":
            endpoint = "https://api.search.brave.com/res/v1/news/search"
        elif category == "images":
            endpoint = "https://api.search.brave.com/res/v1/images/search"

        freshness_map = {"day": "pd", "week": "pw", "month": "pm", "year": "py"}
        params: dict[str, Any] = {"q": query, "count": min(max_results, 20)}
        if time_range and time_range in freshness_map:
            params["freshness"] = freshness_map[time_range]

        resp = await self._http.get(
            endpoint,
            provider="brave",
            params=params,
            headers={
                "Accept": "application/json",
                "X-Subscription-Token": self._settings.brave_search_api_key,
            },
            cache_ttl=900,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Brave Search returned HTTP {resp.status_code}")

        data = resp.json()
        bucket = data.get("web", {}).get("results") or data.get("results") or []
        return [
            SearchResult(
                title=item.get("title", ""),
                url=item.get("url", ""),
                snippet=item.get("description", ""),
                published_date=item.get("age") or item.get("page_age"),
                source="brave",
                category=category,
                image_url=(item.get("thumbnail") or {}).get("src"),
            )
            for item in bucket[:max_results]
            if item.get("url")
        ]

    async def _search_tavily(
        self,
        query: str,
        *,
        category: str,
        max_results: int,
        domains: list[str] | None,
    ) -> list[SearchResult]:
        payload: dict[str, Any] = {
            "api_key": self._settings.tavily_api_key,
            "query": query,
            "max_results": min(max_results, 20),
            "topic": "news" if category == "news" else "general",
        }
        if domains:
            payload["include_domains"] = domains
        resp = await self._http.post(
            "https://api.tavily.com/search",
            provider="tavily",
            json_body=payload,
            cache_ttl=0,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Tavily returned HTTP {resp.status_code}")
        data = resp.json()
        return [
            SearchResult(
                title=item.get("title", ""),
                url=item.get("url", ""),
                snippet=item.get("content", ""),
                published_date=item.get("published_date"),
                source="tavily",
                category=category,
                score=item.get("score"),
            )
            for item in data.get("results", [])[:max_results]
            if item.get("url")
        ]

    async def _search_serpapi(
        self, query: str, *, category: str, max_results: int
    ) -> list[SearchResult]:
        params: dict[str, Any] = {
            "q": query,
            "api_key": self._settings.serpapi_api_key,
            "num": min(max_results, 20),
            "engine": "google",
        }
        if category == "news":
            params["tbm"] = "nws"
        elif category == "images":
            params["tbm"] = "isch"
        resp = await self._http.get(
            "https://serpapi.com/search.json",
            provider="serpapi",
            params=params,
            cache_ttl=900,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"SerpAPI returned HTTP {resp.status_code}")
        data = resp.json()
        items = data.get("organic_results") or data.get("news_results") or []
        return [
            SearchResult(
                title=item.get("title", ""),
                url=item.get("link", ""),
                snippet=item.get("snippet", ""),
                published_date=item.get("date"),
                source="serpapi",
                category=category,
            )
            for item in items[:max_results]
            if item.get("link")
        ]

    async def _search_exa(
        self, query: str, *, max_results: int, domains: list[str] | None
    ) -> list[SearchResult]:
        payload: dict[str, Any] = {
            "query": query,
            "numResults": min(max_results, 20),
            "contents": {"text": {"maxCharacters": 500}},
        }
        if domains:
            payload["includeDomains"] = domains
        resp = await self._http.post(
            "https://api.exa.ai/search",
            provider="exa",
            headers={"x-api-key": self._settings.exa_api_key},
            json_body=payload,
            cache_ttl=0,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Exa returned HTTP {resp.status_code}")
        data = resp.json()
        return [
            SearchResult(
                title=item.get("title", ""),
                url=item.get("url", ""),
                snippet=item.get("text", ""),
                published_date=item.get("publishedDate"),
                source="exa",
                score=item.get("score"),
            )
            for item in data.get("results", [])[:max_results]
            if item.get("url")
        ]
