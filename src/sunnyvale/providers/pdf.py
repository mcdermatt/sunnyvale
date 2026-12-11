"""Public PDF retrieval and page/section-level extraction using PyMuPDF (fitz)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from pathlib import Path
from typing import Any

import fitz  # PyMuPDF

from sunnyvale.config import Settings, get_settings
from sunnyvale.formatting import truncate_text
from sunnyvale.http_client import SafeHTTPClient
from sunnyvale.security import wrap_untrusted_content

logger = logging.getLogger("sunnyvale.providers.pdf")


class PDFProvider:
    """Download public PDFs safely (SSRF-checked, size-capped) and extract pages/TOC via PyMuPDF."""

    def __init__(self, http: SafeHTTPClient, settings: Settings | None = None) -> None:
        self._http = http
        self._settings = settings or get_settings()
        self._pdf_cache_dir = self._settings.data_path / "cache" / "pdfs"
        self._pdf_cache_dir.mkdir(parents=True, exist_ok=True)

    async def _ensure_cached_pdf(self, url: str) -> tuple[Path, str]:
        """Download PDF if not already cached locally; return (local_path, final_url)."""
        key = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
        pdf_path = self._pdf_cache_dir / f"{key}.pdf"
        if pdf_path.exists() and pdf_path.stat().st_size > 100:
            return pdf_path, url

        resp = await self._http.get(
            url,
            provider="web",
            headers={"Accept": "application/pdf,*/*;q=0.5"},
            cache_ttl=0,  # Stored on disk in pdf_cache_dir instead of SQLite blob
            max_bytes=self._settings.max_download_bytes,
            timeout=40.0,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code} downloading PDF from {url}")
        if not resp.content.startswith(b"%PDF"):
            ctype = resp.headers.get("content-type", "")
            raise RuntimeError(
                f"URL did not return a valid PDF document (content-type: '{ctype}')."
            )

        await asyncio.to_thread(pdf_path.write_bytes, resp.content)
        return pdf_path, resp.url

    async def inspect_pdf(self, url: str) -> dict[str, Any]:
        """Return PDF metadata, page count, and table of contents (outline) without dumping full text."""
        pdf_path, final_url = await self._ensure_cached_pdf(url)

        def _read_info() -> dict[str, Any]:
            with fitz.open(str(pdf_path)) as doc:
                toc = [
                    {"level": lvl, "title": title, "page": page}
                    for lvl, title, page in doc.get_toc()
                ]
                meta = {k: v for k, v in (doc.metadata or {}).items() if v}
                return {
                    "url": final_url,
                    "page_count": doc.page_count,
                    "size_bytes": pdf_path.stat().st_size,
                    "metadata": meta,
                    "toc": toc[:100],
                }

        return await asyncio.to_thread(_read_info)

    async def extract_pages(
        self,
        url: str,
        *,
        start_page: int = 1,
        end_page: int | None = None,
        section_title: str | None = None,
        max_chars: int = 16000,
    ) -> dict[str, Any]:
        """Extract specific pages (1-indexed) or a TOC section from a public PDF."""
        pdf_path, final_url = await self._ensure_cached_pdf(url)

        def _extract() -> dict[str, Any]:
            with fitz.open(str(pdf_path)) as doc:
                total_pages = doc.page_count
                s_page = max(1, start_page)
                e_page = end_page if end_page is not None else min(total_pages, s_page + 2)

                resolved_section: str | None = None
                if section_title:
                    toc = doc.get_toc()
                    needle = section_title.lower().strip()
                    for idx, (lvl, title, page_num) in enumerate(toc):
                        if needle in title.lower():
                            resolved_section = title
                            s_page = max(1, page_num)
                            # Find next heading of same or higher level
                            next_page = min(total_pages, s_page + 4)
                            for n_lvl, _, n_page in toc[idx + 1 :]:
                                if n_lvl <= lvl and n_page >= s_page:
                                    next_page = max(s_page, n_page)
                                    break
                            e_page = min(total_pages, next_page)
                            break

                s_page = max(1, min(s_page, total_pages))
                e_page = max(s_page, min(e_page, total_pages))
                # Cap single call to 10 pages for context safety
                if e_page - s_page >= 10:
                    e_page = s_page + 9

                chunks: list[str] = []
                for pno in range(s_page, e_page + 1):
                    page_text = doc[pno - 1].get_text("text").strip()
                    chunks.append(f"--- Page {pno} / {total_pages} ---\n{page_text}")

                combined = "\n\n".join(chunks)
                trimmed, truncated = truncate_text(combined, max_chars, source_url=final_url)
                return {
                    "url": final_url,
                    "total_pages": total_pages,
                    "extracted_pages": f"{s_page}-{e_page}",
                    "section": resolved_section,
                    "truncated": truncated,
                    "content": wrap_untrusted_content(trimmed, final_url, "pdf_pages"),
                }

        return await asyncio.to_thread(_extract)
