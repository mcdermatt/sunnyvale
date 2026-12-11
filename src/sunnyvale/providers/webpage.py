"""Webpage retrieval and clean Markdown extraction using Trafilatura (+ optional JS fallback)."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urljoin, urlparse

import trafilatura
from bs4 import BeautifulSoup

from sunnyvale.config import Settings, get_settings
from sunnyvale.formatting import split_markdown_sections, truncate_text
from sunnyvale.http_client import SafeHTTPClient
from sunnyvale.security import SecurityError, wrap_untrusted_content

logger = logging.getLogger("sunnyvale.providers.webpage")


class WebpageProvider:
    """Fetch public webpages safely and extract clean Markdown, metadata, links, and sections."""

    def __init__(
        self,
        http: SafeHTTPClient,
        settings: Settings | None = None,
        js_renderer: Callable[[str], Awaitable[str]] | None = None,
    ) -> None:
        self._http = http
        self._settings = settings or get_settings()
        self._js_renderer = js_renderer

    def set_js_renderer(self, js_renderer: Callable[[str], Awaitable[str]]) -> None:
        """Attach a browser-based JS renderer callback (used for SPA fallback)."""
        self._js_renderer = js_renderer

    async def _fetch_html(
        self, url: str, *, use_browser_fallback: bool = True
    ) -> tuple[str, str, bool]:
        """Return (final_url, html_text, rendered_with_browser)."""
        resp = await self._http.get(
            url,
            provider="web",
            headers={
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,text/plain;q=0.8,*/*;q=0.5"
            },
            cache_ttl=1800,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code} fetching {url}")

        ctype = resp.headers.get("content-type", "").lower()
        if "pdf" in ctype:
            raise RuntimeError(
                "Target URL is a PDF document. Use the PDF retrieval tool (get_pdf_pages) instead."
            )

        html = resp.text
        final_url = resp.url

        # Heuristic: detect JS-only shells when fallback is enabled and renderer is attached
        if use_browser_fallback and self._js_renderer is not None and self._looks_js_rendered(html):
            try:
                rendered_html = await self._js_renderer(final_url)
                if rendered_html and len(rendered_html) > len(html):
                    return final_url, rendered_html, True
            except Exception as exc:
                logger.warning("Browser JS fallback failed for %s: %s", final_url, exc)

        return final_url, html, False

    @staticmethod
    def _looks_js_rendered(html: str) -> bool:
        if len(html) < 400:
            return True
        lower = html.lower()
        js_markers = (
            "enable javascript",
            "you need to enable javascript",
            "__next_data__",
            'id="root"></div>',
            'id="app"></div>',
        )
        extracted = trafilatura.extract(html, output_format="txt") or ""
        if len(extracted.strip()) < 120 and any(m in lower for m in js_markers):
            return True
        return False

    @staticmethod
    def _extract_markdown_and_meta(html: str, url: str) -> dict[str, Any]:
        """Extract clean Markdown and metadata via Trafilatura (pure CPU, fast)."""
        md = trafilatura.extract(
            html,
            url=url,
            output_format="markdown",
            include_links=True,
            include_tables=True,
            include_formatting=True,
            include_comments=False,
            favor_precision=False,
        )
        meta_json = trafilatura.extract(
            html,
            url=url,
            output_format="json",
            with_metadata=True,
            include_comments=False,
        )
        meta: dict[str, Any] = {}
        if meta_json:
            try:
                parsed = json.loads(meta_json)
                meta = {
                    "title": parsed.get("title"),
                    "author": parsed.get("author"),
                    "date": parsed.get("date"),
                    "sitename": parsed.get("sitename"),
                    "description": parsed.get("description"),
                    "hostname": parsed.get("hostname"),
                }
            except Exception:
                pass

        # Fallback to BeautifulSoup text if Trafilatura returns empty (e.g. minimal HTML)
        if not md:
            soup = BeautifulSoup(html, "lxml")
            for tag in soup(["script", "style", "noscript"]):
                tag.decompose()
            if not meta.get("title") and soup.title and soup.title.string:
                meta["title"] = soup.title.string.strip()
            md = "\n".join(line.strip() for line in soup.get_text("\n").splitlines() if line.strip())

        return {"markdown": md or "", "metadata": {k: v for k, v in meta.items() if v}}

    async def read_url(
        self,
        url: str,
        *,
        max_chars: int | None = None,
        section: str | None = None,
        list_sections_only: bool = False,
        use_browser_fallback: bool = True,
    ) -> dict[str, Any]:
        """Fetch a single URL and return clean Markdown (or specific section/outline)."""
        budget = max_chars or self._settings.default_output_budget
        final_url, html, used_browser = await self._fetch_html(
            url, use_browser_fallback=use_browser_fallback
        )
        extracted = await asyncio.to_thread(self._extract_markdown_and_meta, html, final_url)
        md = extracted["markdown"]
        meta = extracted["metadata"]
        sections = split_markdown_sections(md)

        if list_sections_only:
            return {
                "url": final_url,
                "metadata": meta,
                "rendered_with_browser": used_browser,
                "total_chars": len(md),
                "sections": [
                    {
                        "index": s["index"],
                        "level": s["level"],
                        "title": s["title"],
                        "char_count": s["char_count"],
                    }
                    for s in sections
                ],
            }

        selected_title: str | None = None
        body = md
        if section is not None:
            matched = None
            if section.isdigit():
                idx = int(section)
                if 0 <= idx < len(sections):
                    matched = sections[idx]
            else:
                needle = section.lower().strip()
                for s in sections:
                    if needle in s["title"].lower():
                        matched = s
                        break
            if matched is None:
                return {
                    "url": final_url,
                    "metadata": meta,
                    "error": f"Section '{section}' not found.",
                    "available_sections": [
                        {"index": s["index"], "title": s["title"]} for s in sections
                    ],
                }
            selected_title = matched["title"]
            body = f"## {matched['title']}\n\n{matched['content']}"

        truncated_body, was_truncated = truncate_text(body, budget, source_url=final_url)
        return {
            "url": final_url,
            "metadata": meta,
            "rendered_with_browser": used_browser,
            "section": selected_title,
            "truncated": was_truncated,
            "total_chars": len(body),
            "sections_available": len(sections),
            "content": wrap_untrusted_content(truncated_body, final_url, "webpage"),
        }

    async def read_urls(
        self,
        urls: list[str],
        *,
        max_chars_per_url: int = 6000,
        use_browser_fallback: bool = False,
    ) -> dict[str, Any]:
        """Fetch and extract multiple URLs concurrently, reporting partial failures gracefully."""
        clean_urls = [u.strip() for u in urls if u and u.strip()][:10]

        async def _one(u: str) -> dict[str, Any]:
            try:
                return await self.read_url(
                    u,
                    max_chars=max_chars_per_url,
                    use_browser_fallback=use_browser_fallback,
                )
            except SecurityError as exc:
                return {"url": u, "error": f"Security blocked: {exc}"}
            except Exception as exc:
                return {"url": u, "error": str(exc)}

        results = await asyncio.gather(*(_one(u) for u in clean_urls))
        succeeded = sum(1 for r in results if "error" not in r)
        return {
            "requested": len(clean_urls),
            "succeeded": succeeded,
            "failed": len(clean_urls) - succeeded,
            "pages": results,
        }

    async def extract_links(
        self,
        url: str,
        *,
        same_domain_only: bool = False,
        max_links: int = 50,
    ) -> dict[str, Any]:
        """Extract normalized, deduplicated hyperlinks from a webpage."""
        final_url, html, _ = await self._fetch_html(url, use_browser_fallback=False)
        base_host = (urlparse(final_url).hostname or "").lower()

        def _parse() -> list[dict[str, str]]:
            soup = BeautifulSoup(html, "lxml")
            seen: set[str] = set()
            links: list[dict[str, str]] = []
            for a in soup.find_all("a", href=True):
                href = a["href"].strip()
                if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
                    continue
                abs_url = urljoin(final_url, href)
                parsed = urlparse(abs_url)
                if parsed.scheme not in ("http", "https"):
                    continue
                if same_domain_only and (parsed.hostname or "").lower() != base_host:
                    continue
                if abs_url in seen:
                    continue
                seen.add(abs_url)
                text = " ".join(a.get_text(" ").split())[:140]
                links.append({"text": text or abs_url, "url": abs_url})
                if len(links) >= max_links:
                    break
            return links

        links = await asyncio.to_thread(_parse)
        return {
            "url": final_url,
            "same_domain_only": same_domain_only,
            "total_returned": len(links),
            "links": links,
        }
