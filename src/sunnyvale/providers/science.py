"""Scientific literature provider aggregating arXiv, Semantic Scholar, OpenAlex, and Crossref."""

from __future__ import annotations

import asyncio
import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from typing import Any

from sunnyvale.config import Settings, get_settings
from sunnyvale.http_client import SafeHTTPClient

logger = logging.getLogger("sunnyvale.providers.science")

ARXIV_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "arxiv": "http://arxiv.org/schemas/atom",
}


@dataclass
class PaperRecord:
    title: str
    authors: list[str] = field(default_factory=list)
    abstract: str | None = None
    published_date: str | None = None
    year: int | None = None
    venue: str | None = None
    doi: str | None = None
    arxiv_id: str | None = None
    citation_count: int | None = None
    url: str | None = None
    pdf_url: str | None = None
    sources: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v is not None and v != []}


def _norm_doi(doi: str | None) -> str | None:
    if not doi:
        return None
    d = doi.strip().lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "doi:"):
        if d.startswith(prefix):
            d = d[len(prefix) :]
    return d or None


def _norm_arxiv(aid: str | None) -> str | None:
    if not aid:
        return None
    m = re.search(r"(\d{4}\.\d{4,5})(v\d+)?", aid)
    return m.group(1) if m else aid.strip()


def _norm_title_key(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", title.lower())[:90]


def _reconstruct_openalex_abstract(inverted_index: dict[str, list[int]] | None) -> str | None:
    if not inverted_index:
        return None
    positions: dict[int, str] = {}
    for word, idxs in inverted_index.items():
        for idx in idxs:
            positions[idx] = word
    if not positions:
        return None
    return " ".join(positions[i] for i in sorted(positions))


def deduplicate_papers(papers: list[PaperRecord]) -> list[PaperRecord]:
    """Merge and deduplicate paper records across providers by DOI, arXiv ID, or normalized title."""
    merged: list[PaperRecord] = []
    by_doi: dict[str, int] = {}
    by_arxiv: dict[str, int] = {}
    by_title: dict[str, int] = {}

    for p in papers:
        doi = _norm_doi(p.doi)
        aid = _norm_arxiv(p.arxiv_id)
        tkey = _norm_title_key(p.title)
        idx = None
        if doi and doi in by_doi:
            idx = by_doi[doi]
        elif aid and aid in by_arxiv:
            idx = by_arxiv[aid]
        elif tkey and tkey in by_title:
            idx = by_title[tkey]

        if idx is None:
            p.doi = doi
            p.arxiv_id = aid
            new_idx = len(merged)
            merged.append(p)
            if doi:
                by_doi[doi] = new_idx
            if aid:
                by_arxiv[aid] = new_idx
            if tkey:
                by_title[tkey] = new_idx
        else:
            existing = merged[idx]
            for s in p.sources:
                if s not in existing.sources:
                    existing.sources.append(s)
            if not existing.abstract and p.abstract:
                existing.abstract = p.abstract
            if not existing.doi and doi:
                existing.doi = doi
                by_doi[doi] = idx
            if not existing.arxiv_id and aid:
                existing.arxiv_id = aid
                by_arxiv[aid] = idx
            if not existing.pdf_url and p.pdf_url:
                existing.pdf_url = p.pdf_url
            if not existing.venue and p.venue:
                existing.venue = p.venue
            if not existing.published_date and p.published_date:
                existing.published_date = p.published_date
            if not existing.year and p.year:
                existing.year = p.year
            if len(p.authors) > len(existing.authors):
                existing.authors = p.authors
            if p.citation_count is not None and (
                existing.citation_count is None or p.citation_count > existing.citation_count
            ):
                existing.citation_count = p.citation_count

    return merged


class ScienceProvider:
    """Multi-provider scientific literature search & citation graph explorer."""

    def __init__(self, http: SafeHTTPClient, settings: Settings | None = None) -> None:
        self._http = http
        self._settings = settings or get_settings()

    async def search_papers(
        self,
        query: str,
        *,
        sources: list[str] | None = None,
        max_results: int = 10,
        year_from: int | None = None,
    ) -> dict[str, Any]:
        """Search arXiv, OpenAlex, Semantic Scholar, and Crossref concurrently and deduplicate."""
        max_results = max(1, min(max_results, 25))
        selected = [s.lower() for s in (sources or ["arxiv", "openalex", "semantic_scholar", "crossref"])]

        tasks: dict[str, Any] = {}
        per_source = max(5, min(max_results, 12))
        if "arxiv" in selected:
            tasks["arxiv"] = self._search_arxiv(query, max_results=per_source)
        if "openalex" in selected:
            tasks["openalex"] = self._search_openalex(query, max_results=per_source, year_from=year_from)
        if "semantic_scholar" in selected:
            tasks["semantic_scholar"] = self._search_semantic_scholar(query, max_results=per_source)
        if "crossref" in selected:
            tasks["crossref"] = self._search_crossref(query, max_results=per_source)

        keys = list(tasks.keys())
        outcomes = await asyncio.gather(*tasks.values(), return_exceptions=True)

        all_papers: list[PaperRecord] = []
        warnings: list[dict[str, str]] = []
        succeeded: list[str] = []

        for key, outcome in zip(keys, outcomes, strict=True):
            if isinstance(outcome, Exception):
                logger.warning("Science provider '%s' failed: %s", key, outcome)
                warnings.append({"provider": key, "error": str(outcome)})
            else:
                succeeded.append(key)
                all_papers.extend(outcome)

        if year_from:
            all_papers = [p for p in all_papers if p.year is None or p.year >= year_from]

        deduped = deduplicate_papers(all_papers)
        # Prefer papers found in multiple sources or with higher citations / abstracts / PDFs
        deduped.sort(
            key=lambda p: (
                len(p.sources),
                1 if p.pdf_url else 0,
                1 if p.abstract else 0,
                p.citation_count or 0,
            ),
            reverse=True,
        )

        return {
            "query": query,
            "providers_succeeded": succeeded,
            "warnings": warnings,
            "total_deduplicated": len(deduped),
            "papers": [p.to_dict() for p in deduped[:max_results]],
        }

    async def resolve_paper(self, identifier: str) -> dict[str, Any]:
        """Resolve a DOI, arXiv ID, or Semantic Scholar ID into normalized metadata & PDF URL."""
        ident = identifier.strip()
        aid = _norm_arxiv(ident) if ("arxiv" in ident.lower() or re.match(r"^\d{4}\.\d{4,5}", ident)) else None
        doi = _norm_doi(ident) if ("10." in ident and not aid) else None

        records: list[PaperRecord] = []
        warnings: list[dict[str, str]] = []

        if aid:
            try:
                recs = await self._search_arxiv(f"id:{aid}", max_results=1, raw_query=True)
                records.extend(recs)
            except Exception as exc:
                warnings.append({"provider": "arxiv", "error": str(exc)})
            try:
                s2 = await self._get_s2_paper(f"ARXIV:{aid}")
                if s2:
                    records.append(s2)
            except Exception as exc:
                warnings.append({"provider": "semantic_scholar", "error": str(exc)})
        elif doi:
            try:
                cr = await self._get_crossref_doi(doi)
                if cr:
                    records.append(cr)
            except Exception as exc:
                warnings.append({"provider": "crossref", "error": str(exc)})
            try:
                oa = await self._get_openalex_doi(doi)
                if oa:
                    records.append(oa)
            except Exception as exc:
                warnings.append({"provider": "openalex", "error": str(exc)})
            try:
                s2 = await self._get_s2_paper(f"DOI:{doi}")
                if s2:
                    records.append(s2)
            except Exception as exc:
                warnings.append({"provider": "semantic_scholar", "error": str(exc)})
        else:
            try:
                s2 = await self._get_s2_paper(ident)
                if s2:
                    records.append(s2)
            except Exception as exc:
                warnings.append({"provider": "semantic_scholar", "error": str(exc)})

        deduped = deduplicate_papers(records)
        if not deduped:
            return {"identifier": identifier, "error": "Paper not found.", "warnings": warnings}
        return {"identifier": identifier, "paper": deduped[0].to_dict(), "warnings": warnings}

    async def get_citations_and_references(
        self,
        identifier: str,
        *,
        kind: str = "citations",
        limit: int = 10,
    ) -> dict[str, Any]:
        """Find citing papers ('citations'), referenced papers ('references'), or 'related' papers."""
        limit = max(1, min(limit, 25))
        ident = identifier.strip()
        if re.match(r"^\d{4}\.\d{4,5}", ident):
            s2_id = f"ARXIV:{_norm_arxiv(ident)}"
        elif ident.lower().startswith("10.") or "doi.org/" in ident.lower():
            s2_id = f"DOI:{_norm_doi(ident)}"
        else:
            s2_id = ident

        # Try Semantic Scholar first, fall back to OpenAlex if rate-limited
        try:
            return await self._s2_graph_query(s2_id, kind=kind, limit=limit)
        except Exception as exc:
            logger.warning("Semantic Scholar graph query failed (%s), trying OpenAlex fallback", exc)
            if kind in ("citations", "references"):
                return await self._openalex_graph_fallback(identifier, kind=kind, limit=limit, prior_error=str(exc))
            return {"identifier": identifier, "kind": kind, "error": str(exc)}

    async def _search_arxiv(
        self, query: str, *, max_results: int = 10, raw_query: bool = False
    ) -> list[PaperRecord]:
        params = {
            "search_query": query if raw_query else f"all:{query}",
            "start": 0,
            "max_results": max_results,
            "sortBy": "relevance",
        }
        resp = await self._http.get(
            "https://export.arxiv.org/api/query",
            provider="arxiv",
            params=params,
            cache_ttl=3600,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"arXiv returned HTTP {resp.status_code}")

        root = ET.fromstring(resp.text)
        papers: list[PaperRecord] = []
        for entry in root.findall("atom:entry", ARXIV_NS):
            title = " ".join((entry.findtext("atom:title", "", ARXIV_NS) or "").split())
            if not title:
                continue
            raw_id = entry.findtext("atom:id", "", ARXIV_NS) or ""
            aid = _norm_arxiv(raw_id)
            abstract = " ".join((entry.findtext("atom:summary", "", ARXIV_NS) or "").split())
            published = (entry.findtext("atom:published", "", ARXIV_NS) or "")[:10]
            year = int(published[:4]) if published[:4].isdigit() else None
            authors = [
                (a.findtext("atom:name", "", ARXIV_NS) or "").strip()
                for a in entry.findall("atom:author", ARXIV_NS)
                if a.findtext("atom:name", "", ARXIV_NS)
            ]
            doi = _norm_doi(entry.findtext("arxiv:doi", None, ARXIV_NS))
            pdf_url = f"https://arxiv.org/pdf/{aid}.pdf" if aid else None
            for link in entry.findall("atom:link", ARXIV_NS):
                if link.attrib.get("title") == "pdf" and link.attrib.get("href"):
                    pdf_url = link.attrib["href"]
            papers.append(
                PaperRecord(
                    title=title,
                    authors=authors,
                    abstract=abstract or None,
                    published_date=published or None,
                    year=year,
                    venue="arXiv",
                    doi=doi,
                    arxiv_id=aid,
                    url=raw_id or (f"https://arxiv.org/abs/{aid}" if aid else None),
                    pdf_url=pdf_url,
                    sources=["arxiv"],
                )
            )
        return papers

    async def _search_openalex(
        self, query: str, *, max_results: int = 10, year_from: int | None = None
    ) -> list[PaperRecord]:
        params: dict[str, Any] = {"search": query, "per-page": max_results}
        if year_from:
            params["filter"] = f"from_publication_date:{year_from}-01-01"
        if self._settings.openalex_email:
            params["mailto"] = self._settings.openalex_email

        resp = await self._http.get(
            "https://api.openalex.org/works",
            provider="openalex",
            params=params,
            cache_ttl=3600,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"OpenAlex returned HTTP {resp.status_code}")

        papers: list[PaperRecord] = []
        for w in resp.json().get("results", []):
            title = w.get("title") or w.get("display_name")
            if not title:
                continue
            authors = [
                (a.get("author") or {}).get("display_name", "")
                for a in w.get("authorships", [])
                if (a.get("author") or {}).get("display_name")
            ]
            primary = w.get("primary_location") or {}
            source_info = primary.get("source") or {}
            oa = w.get("open_access") or {}
            pdf_url = primary.get("pdf_url") or oa.get("oa_url")
            papers.append(
                PaperRecord(
                    title=title,
                    authors=authors,
                    abstract=_reconstruct_openalex_abstract(w.get("abstract_inverted_index")),
                    published_date=w.get("publication_date"),
                    year=w.get("publication_year"),
                    venue=source_info.get("display_name"),
                    doi=_norm_doi(w.get("doi")),
                    citation_count=w.get("cited_by_count"),
                    url=primary.get("landing_page_url") or w.get("id"),
                    pdf_url=pdf_url,
                    sources=["openalex"],
                )
            )
        return papers

    async def _get_openalex_doi(self, doi: str) -> PaperRecord | None:
        params = {"mailto": self._settings.openalex_email} if self._settings.openalex_email else None
        resp = await self._http.get(
            f"https://api.openalex.org/works/https://doi.org/{doi}",
            provider="openalex",
            params=params,
            cache_ttl=3600,
        )
        if resp.status_code != 200:
            return None
        w = resp.json()
        primary = w.get("primary_location") or {}
        oa = w.get("open_access") or {}
        return PaperRecord(
            title=w.get("title") or w.get("display_name") or doi,
            authors=[
                (a.get("author") or {}).get("display_name", "")
                for a in w.get("authorships", [])
                if (a.get("author") or {}).get("display_name")
            ],
            abstract=_reconstruct_openalex_abstract(w.get("abstract_inverted_index")),
            published_date=w.get("publication_date"),
            year=w.get("publication_year"),
            venue=(primary.get("source") or {}).get("display_name"),
            doi=_norm_doi(w.get("doi")),
            citation_count=w.get("cited_by_count"),
            url=primary.get("landing_page_url") or w.get("id"),
            pdf_url=primary.get("pdf_url") or oa.get("oa_url"),
            sources=["openalex"],
        )

    async def _search_semantic_scholar(self, query: str, *, max_results: int = 10) -> list[PaperRecord]:
        headers = {}
        if self._settings.semantic_scholar_api_key:
            headers["x-api-key"] = self._settings.semantic_scholar_api_key
        resp = await self._http.get(
            "https://api.semanticscholar.org/graph/v1/paper/search",
            provider="semantic_scholar",
            params={
                "query": query,
                "limit": max_results,
                "fields": "title,authors,abstract,year,publicationDate,venue,citationCount,externalIds,openAccessPdf,url",
            },
            headers=headers,
            cache_ttl=3600,
            max_retries=1,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Semantic Scholar returned HTTP {resp.status_code}")

        papers: list[PaperRecord] = []
        for item in resp.json().get("data", []):
            papers.append(self._parse_s2_item(item))
        return papers

    def _parse_s2_item(self, item: dict[str, Any]) -> PaperRecord:
        ext = item.get("externalIds") or {}
        oa_pdf = item.get("openAccessPdf") or {}
        return PaperRecord(
            title=item.get("title") or "",
            authors=[a.get("name", "") for a in item.get("authors", []) if a.get("name")],
            abstract=item.get("abstract"),
            published_date=item.get("publicationDate"),
            year=item.get("year"),
            venue=item.get("venue") or None,
            doi=_norm_doi(ext.get("DOI")),
            arxiv_id=_norm_arxiv(ext.get("ArXiv")),
            citation_count=item.get("citationCount"),
            url=item.get("url"),
            pdf_url=oa_pdf.get("url"),
            sources=["semantic_scholar"],
        )

    async def _get_s2_paper(self, paper_id: str) -> PaperRecord | None:
        headers = {}
        if self._settings.semantic_scholar_api_key:
            headers["x-api-key"] = self._settings.semantic_scholar_api_key
        resp = await self._http.get(
            f"https://api.semanticscholar.org/graph/v1/paper/{paper_id}",
            provider="semantic_scholar",
            params={
                "fields": "title,authors,abstract,year,publicationDate,venue,citationCount,externalIds,openAccessPdf,url"
            },
            headers=headers,
            cache_ttl=3600,
            max_retries=1,
        )
        if resp.status_code != 200:
            return None
        return self._parse_s2_item(resp.json())

    async def _s2_graph_query(self, s2_id: str, *, kind: str, limit: int) -> dict[str, Any]:
        headers = {}
        if self._settings.semantic_scholar_api_key:
            headers["x-api-key"] = self._settings.semantic_scholar_api_key

        if kind == "related":
            url = f"https://api.semanticscholar.org/recommendations/v1/papers/forpaper/{s2_id}"
            params = {"limit": limit, "fields": "title,authors,year,venue,citationCount,externalIds,openAccessPdf,url"}
        elif kind == "references":
            url = f"https://api.semanticscholar.org/graph/v1/paper/{s2_id}/references"
            params = {"limit": limit, "fields": "title,authors,year,venue,citationCount,externalIds,openAccessPdf,url"}
        else:
            url = f"https://api.semanticscholar.org/graph/v1/paper/{s2_id}/citations"
            params = {"limit": limit, "fields": "title,authors,year,venue,citationCount,externalIds,openAccessPdf,url"}

        resp = await self._http.get(
            url, provider="semantic_scholar", params=params, headers=headers, cache_ttl=3600, max_retries=1
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Semantic Scholar {kind} returned HTTP {resp.status_code}")

        data = resp.json()
        raw_list = data.get("recommendedPapers") if kind == "related" else data.get("data", [])
        papers = []
        for entry in raw_list:
            sub = entry.get("citingPaper") or entry.get("citedPaper") or entry
            if sub and sub.get("title"):
                papers.append(self._parse_s2_item(sub).to_dict())
        return {
            "provider": "semantic_scholar",
            "identifier": s2_id,
            "kind": kind,
            "total_returned": len(papers),
            "papers": papers,
        }

    async def _openalex_graph_fallback(
        self, identifier: str, *, kind: str, limit: int, prior_error: str
    ) -> dict[str, Any]:
        doi = _norm_doi(identifier)
        if not doi:
            return {"identifier": identifier, "kind": kind, "error": prior_error}
        resp = await self._http.get(
            f"https://api.openalex.org/works/https://doi.org/{doi}",
            provider="openalex",
            cache_ttl=3600,
        )
        if resp.status_code != 200:
            return {"identifier": identifier, "kind": kind, "error": prior_error}
        work = resp.json()
        oa_id = (work.get("id") or "").rsplit("/", 1)[-1]
        if kind == "citations":
            q_resp = await self._http.get(
                "https://api.openalex.org/works",
                provider="openalex",
                params={"filter": f"cites:{oa_id}", "per-page": limit},
                cache_ttl=3600,
            )
            items = q_resp.json().get("results", []) if q_resp.status_code == 200 else []
            papers = [
                {
                    "title": w.get("title"),
                    "year": w.get("publication_year"),
                    "doi": _norm_doi(w.get("doi")),
                    "citation_count": w.get("cited_by_count"),
                    "url": (w.get("primary_location") or {}).get("landing_page_url") or w.get("id"),
                }
                for w in items
                if w.get("title")
            ]
            return {
                "provider": "openalex_fallback",
                "identifier": identifier,
                "kind": kind,
                "total_returned": len(papers),
                "papers": papers,
            }
        refs = work.get("referenced_works", [])[:limit]
        return {
            "provider": "openalex_fallback",
            "identifier": identifier,
            "kind": "references",
            "total_returned": len(refs),
            "referenced_openalex_ids": refs,
        }

    async def _search_crossref(self, query: str, *, max_results: int = 10) -> list[PaperRecord]:
        params: dict[str, Any] = {"query": query, "rows": max_results}
        if self._settings.crossref_mailto:
            params["mailto"] = self._settings.crossref_mailto
        resp = await self._http.get(
            "https://api.crossref.org/works",
            provider="crossref",
            params=params,
            cache_ttl=3600,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Crossref returned HTTP {resp.status_code}")

        papers: list[PaperRecord] = []
        for item in resp.json().get("message", {}).get("items", []):
            titles = item.get("title") or []
            if not titles:
                continue
            authors = [
                f"{a.get('given', '')} {a.get('family', '')}".strip()
                for a in item.get("author", [])
                if a.get("family") or a.get("given")
            ]
            issued = (item.get("issued") or {}).get("date-parts") or [[]]
            year = issued[0][0] if issued and issued[0] else None
            venue = (item.get("container-title") or [None])[0]
            papers.append(
                PaperRecord(
                    title=titles[0],
                    authors=authors,
                    year=year,
                    venue=venue,
                    doi=_norm_doi(item.get("DOI")),
                    citation_count=item.get("is-referenced-by-count"),
                    url=item.get("URL"),
                    sources=["crossref"],
                )
            )
        return papers

    async def _get_crossref_doi(self, doi: str) -> PaperRecord | None:
        resp = await self._http.get(
            f"https://api.crossref.org/works/{doi}",
            provider="crossref",
            cache_ttl=3600,
        )
        if resp.status_code != 200:
            return None
        item = resp.json().get("message", {})
        titles = item.get("title") or []
        if not titles:
            return None
        issued = (item.get("issued") or {}).get("date-parts") or [[]]
        year = issued[0][0] if issued and issued[0] else None
        return PaperRecord(
            title=titles[0],
            authors=[
                f"{a.get('given', '')} {a.get('family', '')}".strip()
                for a in item.get("author", [])
                if a.get("family") or a.get("given")
            ],
            year=year,
            venue=(item.get("container-title") or [None])[0],
            doi=_norm_doi(item.get("DOI")),
            citation_count=item.get("is-referenced-by-count"),
            url=item.get("URL"),
            sources=["crossref"],
        )
