"""Deterministic high-level research orchestration (no backend LLM required)."""

from __future__ import annotations

import asyncio
import logging
import math
import re
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urlparse

from sunnyvale.providers.docs import DocsProvider
from sunnyvale.providers.github import GitHubProvider
from sunnyvale.providers.science import ScienceProvider
from sunnyvale.providers.search import SearchProvider
from sunnyvale.providers.stackoverflow import StackOverflowProvider
from sunnyvale.providers.webpage import WebpageProvider
from sunnyvale.providers.wikipedia import WikipediaBackend

logger = logging.getLogger("sunnyvale.services.research")

_WORD_RE = re.compile(r"[a-z0-9]{2,}")

_SOURCE_AUTHORITY: dict[str, float] = {
    "docs": 1.35,
    "science": 1.30,
    "wikipedia": 1.20,
    "stackoverflow": 1.20,
    "github": 1.15,
    "web": 1.0,
}


@dataclass
class EvidenceItem:
    title: str
    url: str
    snippet: str
    source: str
    date: str | None = None
    score: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)
    full_text: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v is not None and v != {}}


def _canonical_url(url: str) -> str:
    p = urlparse(url.strip())
    host = (p.hostname or "").lower().removeprefix("www.")
    path = p.path.rstrip("/")
    return f"{host}{path}"


def _tokenize(text: str) -> set[str]:
    return set(_WORD_RE.findall((text or "").lower()))


def _rank_evidence(query: str, items: list[EvidenceItem]) -> list[EvidenceItem]:
    """Deterministic relevance ranking using query-term overlap, title boost, and source authority."""
    q_tokens = _tokenize(query)
    if not q_tokens:
        return items

    for item in items:
        title_tokens = _tokenize(item.title)
        snip_tokens = _tokenize(item.snippet)
        title_overlap = len(q_tokens & title_tokens) / len(q_tokens)
        snip_overlap = len(q_tokens & snip_tokens) / len(q_tokens)
        authority = _SOURCE_AUTHORITY.get(item.source, 1.0)
        # Small boost for citations or Stack Overflow / GitHub stars if present
        pop = 0.0
        if isinstance(item.metadata.get("citation_count"), int):
            pop = min(0.4, math.log1p(item.metadata["citation_count"]) * 0.05)
        elif isinstance(item.metadata.get("stars"), int):
            pop = min(0.35, math.log1p(item.metadata["stars"]) * 0.04)
        elif isinstance(item.metadata.get("so_score"), int) and item.metadata["so_score"] > 0:
            pop = min(0.35, math.log1p(item.metadata["so_score"]) * 0.06)

        item.score = round((title_overlap * 2.2 + snip_overlap * 1.2 + pop) * authority, 4)

    items.sort(key=lambda x: x.score, reverse=True)
    return items


def _deduplicate_evidence(items: list[EvidenceItem]) -> list[EvidenceItem]:
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    out: list[EvidenceItem] = []
    for item in items:
        cu = _canonical_url(item.url)
        tk = re.sub(r"[^a-z0-9]+", "", item.title.lower())[:80]
        if cu in seen_urls or (tk and tk in seen_titles):
            continue
        seen_urls.add(cu)
        if tk:
            seen_titles.add(tk)
        out.append(item)
    return out


class ResearchService:
    """Deterministic multi-source research workflows for local and cloud agents."""

    def __init__(
        self,
        *,
        search: SearchProvider,
        webpage: WebpageProvider,
        wikipedia: WikipediaBackend,
        stackoverflow: StackOverflowProvider,
        github: GitHubProvider,
        docs: DocsProvider,
        science: ScienceProvider,
    ) -> None:
        self._search = search
        self._webpage = webpage
        self._wikipedia = wikipedia
        self._so = stackoverflow
        self._github = github
        self._docs = docs
        self._science = science

    async def research(
        self,
        query: str,
        *,
        sources: list[str] | None = None,
        max_results: int = 10,
        fetch_full_text: bool = False,
        time_range: str | None = None,
    ) -> dict[str, Any]:
        """Run concurrent multi-source search, normalize, deduplicate, rank, and optionally fetch full text."""
        max_results = max(1, min(max_results, 20))
        selected = [s.lower() for s in (sources or ["web", "wikipedia", "science"])]

        coros: dict[str, Any] = {}
        if "web" in selected:
            coros["web"] = self._search.search(query, max_results=max_results, time_range=time_range)
        if "wikipedia" in selected:
            coros["wikipedia"] = self._wikipedia.search(query, limit=min(5, max_results))
        if "stackoverflow" in selected:
            coros["stackoverflow"] = self._so.search_questions(query, max_results=min(6, max_results))
        if "github" in selected:
            coros["github"] = self._github.search_repositories(query, max_results=min(6, max_results))
        if "science" in selected:
            coros["science"] = self._science.search_papers(
                query, sources=["arxiv", "openalex", "crossref"], max_results=min(6, max_results)
            )
        if "docs" in selected:
            coros["docs"] = self._docs.resolve_library(query, max_results=4)

        keys = list(coros.keys())
        outcomes = await asyncio.gather(*coros.values(), return_exceptions=True)

        evidence: list[EvidenceItem] = []
        warnings: list[dict[str, str]] = []
        succeeded: list[str] = []

        for key, outcome in zip(keys, outcomes, strict=True):
            if isinstance(outcome, Exception):
                logger.warning("Research source '%s' failed: %s", key, outcome)
                warnings.append({"source": key, "error": str(outcome)})
                continue
            succeeded.append(key)
            evidence.extend(self._normalize_source(key, outcome))

        deduped = _deduplicate_evidence(evidence)
        ranked = _rank_evidence(query, deduped)[:max_results]

        if fetch_full_text and ranked:
            top_urls = [e.url for e in ranked[:3] if e.url.startswith("http")]
            fetched = await self._webpage.read_urls(top_urls, max_chars_per_url=4000)
            by_url = {p["url"]: p for p in fetched.get("pages", []) if "content" in p}
            for item in ranked[:3]:
                page = by_url.get(item.url)
                if page:
                    item.full_text = page["content"]

        return {
            "query": query,
            "sources_requested": selected,
            "sources_succeeded": succeeded,
            "warnings": warnings,
            "total_results": len(ranked),
            "results": [e.to_dict() for e in ranked],
        }

    @staticmethod
    def _normalize_source(source: str, payload: dict[str, Any]) -> list[EvidenceItem]:
        items: list[EvidenceItem] = []
        if source == "web":
            for r in payload.get("results", []):
                items.append(
                    EvidenceItem(
                        title=r.get("title", ""),
                        url=r.get("url", ""),
                        snippet=r.get("snippet", ""),
                        source="web",
                        date=r.get("published_date"),
                    )
                )
        elif source == "wikipedia":
            for r in payload.get("results", []):
                items.append(
                    EvidenceItem(
                        title=r.get("title", ""),
                        url=r.get("url", ""),
                        snippet=r.get("snippet", ""),
                        source="wikipedia",
                        date=r.get("timestamp"),
                    )
                )
        elif source == "stackoverflow":
            for q in payload.get("questions", []):
                items.append(
                    EvidenceItem(
                        title=q.get("title", ""),
                        url=q.get("url", ""),
                        snippet=f"Tags: {', '.join(q.get('tags', []))} | Answers: {q.get('answer_count')} | Accepted: {bool(q.get('accepted_answer_id'))}",
                        source="stackoverflow",
                        date=q.get("created_date"),
                        metadata={
                            "question_id": q.get("question_id"),
                            "so_score": q.get("score"),
                            "accepted_answer_id": q.get("accepted_answer_id"),
                        },
                    )
                )
        elif source == "github":
            for repo in payload.get("repositories", []):
                items.append(
                    EvidenceItem(
                        title=repo.get("full_name", ""),
                        url=repo.get("url", ""),
                        snippet=repo.get("description") or "",
                        source="github",
                        date=repo.get("updated_at"),
                        metadata={"stars": repo.get("stars"), "language": repo.get("language")},
                    )
                )
        elif source == "science":
            for p in payload.get("papers", []):
                items.append(
                    EvidenceItem(
                        title=p.get("title", ""),
                        url=p.get("url") or p.get("pdf_url") or "",
                        snippet=(p.get("abstract") or "")[:450],
                        source="science",
                        date=p.get("published_date") or (str(p["year"]) if p.get("year") else None),
                        metadata={
                            "doi": p.get("doi"),
                            "arxiv_id": p.get("arxiv_id"),
                            "pdf_url": p.get("pdf_url"),
                            "citation_count": p.get("citation_count"),
                            "authors": p.get("authors", [])[:5],
                        },
                    )
                )
        elif source == "docs":
            for lib in payload.get("libraries", []):
                lid = lib.get("id") or ""
                if lid:
                    items.append(
                        EvidenceItem(
                            title=lib.get("title") or lid,
                            url=f"https://context7.com{lid if lid.startswith('/') else '/' + lid}",
                            snippet=lib.get("description") or "",
                            source="docs",
                            metadata={"library_id": lid, "versions": lib.get("versions")},
                        )
                    )
        return [i for i in items if i.url]

    async def research_coding(
        self,
        query: str,
        *,
        language: str | None = None,
        max_results: int = 10,
    ) -> dict[str, Any]:
        """Dedicated coding problem research across Stack Overflow, GitHub, docs, and web."""
        full_q = f"{language} {query}".strip() if language else query
        return await self.research(
            full_q,
            sources=["stackoverflow", "github", "web"],
            max_results=max_results,
            fetch_full_text=False,
        )

    async def research_science(
        self,
        query: str,
        *,
        max_results: int = 10,
        year_from: int | None = None,
    ) -> dict[str, Any]:
        """Dedicated scientific topic research combining academic databases and Wikipedia background."""
        papers_coro = self._science.search_papers(
            query,
            sources=["arxiv", "openalex", "semantic_scholar", "crossref"],
            max_results=max_results,
            year_from=year_from,
        )
        wiki_coro = self._wikipedia.search(query, limit=3)
        papers_res, wiki_res = await asyncio.gather(papers_coro, wiki_coro, return_exceptions=True)
        return {
            "query": query,
            "year_from": year_from,
            "scientific_papers": (
                papers_res if not isinstance(papers_res, Exception) else {"error": str(papers_res)}
            ),
            "background_wikipedia": (
                wiki_res if not isinstance(wiki_res, Exception) else {"error": str(wiki_res)}
            ),
        }

    async def compare_sources(
        self, urls: list[str], *, max_chars_per_url: int = 4500
    ) -> dict[str, Any]:
        """Fetch multiple URLs concurrently and return structured side-by-side excerpts with metadata."""
        fetched = await self._webpage.read_urls(urls[:6], max_chars_per_url=max_chars_per_url)
        comparisons = []
        for p in fetched.get("pages", []):
            comparisons.append(
                {
                    "url": p.get("url"),
                    "title": (p.get("metadata") or {}).get("title"),
                    "date": (p.get("metadata") or {}).get("date"),
                    "sitename": (p.get("metadata") or {}).get("sitename"),
                    "error": p.get("error"),
                    "excerpt": p.get("content"),
                }
            )
        return {
            "requested": fetched.get("requested"),
            "succeeded": fetched.get("succeeded"),
            "failed": fetched.get("failed"),
            "sources": comparisons,
        }
