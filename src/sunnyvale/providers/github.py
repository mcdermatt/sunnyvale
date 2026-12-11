"""Read-only GitHub REST API provider (no write operations exposed)."""

from __future__ import annotations

import base64
import logging
from typing import Any

from sunnyvale.config import Settings, get_settings
from sunnyvale.formatting import truncate_text
from sunnyvale.http_client import SafeHTTPClient
from sunnyvale.security import wrap_untrusted_content

logger = logging.getLogger("sunnyvale.providers.github")

API_BASE = "https://api.github.com"


class GitHubProvider:
    """Strictly read-only GitHub REST API v3 adapter with optional GITHUB_TOKEN auth."""

    def __init__(self, http: SafeHTTPClient, settings: Settings | None = None) -> None:
        self._http = http
        self._settings = settings or get_settings()

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self._settings.github_token:
            headers["Authorization"] = f"Bearer {self._settings.github_token}"
        return headers

    @property
    def is_authenticated(self) -> bool:
        return bool(self._settings.github_token)

    async def search_repositories(
        self, query: str, *, sort: str = "stars", max_results: int = 10
    ) -> dict[str, Any]:
        max_results = max(1, min(max_results, 20))
        params: dict[str, Any] = {"q": query, "per_page": max_results}
        if sort in ("stars", "forks", "updated"):
            params["sort"] = sort
        resp = await self._http.get(
            f"{API_BASE}/search/repositories",
            provider="github",
            params=params,
            headers=self._headers(),
            cache_ttl=1800,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"GitHub repo search failed (HTTP {resp.status_code}): {resp.text[:200]}")

        items = resp.json().get("items", [])
        return {
            "provider": "github",
            "authenticated": self.is_authenticated,
            "query": query,
            "total_returned": len(items),
            "repositories": [
                {
                    "full_name": r.get("full_name"),
                    "description": r.get("description"),
                    "stars": r.get("stargazers_count"),
                    "forks": r.get("forks_count"),
                    "language": r.get("language"),
                    "license": (r.get("license") or {}).get("spdx_id"),
                    "updated_at": r.get("updated_at"),
                    "url": r.get("html_url"),
                }
                for r in items
            ],
        }

    async def search_code(
        self, query: str, *, repo: str | None = None, max_results: int = 10
    ) -> dict[str, Any]:
        """Search code across GitHub. Note: GitHub's /search/code endpoint requires GITHUB_TOKEN."""
        if not self.is_authenticated:
            return {
                "provider": "github",
                "error": (
                    "GitHub code search (/search/code) requires authentication. "
                    "Set GITHUB_TOKEN in .env (read-only public_repo or fine-grained token)."
                ),
            }
        q = f"{query} repo:{repo}" if repo else query
        resp = await self._http.get(
            f"{API_BASE}/search/code",
            provider="github",
            params={"q": q, "per_page": max(1, min(max_results, 20))},
            headers=self._headers(),
            cache_ttl=900,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"GitHub code search failed (HTTP {resp.status_code}): {resp.text[:200]}")
        items = resp.json().get("items", [])
        return {
            "provider": "github",
            "query": q,
            "total_returned": len(items),
            "matches": [
                {
                    "repository": (i.get("repository") or {}).get("full_name"),
                    "path": i.get("path"),
                    "name": i.get("name"),
                    "url": i.get("html_url"),
                }
                for i in items
            ],
        }

    async def search_issues(
        self,
        query: str,
        *,
        repo: str | None = None,
        kind: str = "all",
        state: str | None = None,
        max_results: int = 10,
    ) -> dict[str, Any]:
        """Search GitHub issues and/or pull requests (read-only)."""
        parts = [query]
        if repo:
            parts.append(f"repo:{repo}")
        if kind == "issue":
            parts.append("is:issue")
        elif kind == "pr":
            parts.append("is:pr")
        if state in ("open", "closed"):
            parts.append(f"is:{state}")
        q = " ".join(parts)

        resp = await self._http.get(
            f"{API_BASE}/search/issues",
            provider="github",
            params={"q": q, "per_page": max(1, min(max_results, 20))},
            headers=self._headers(),
            cache_ttl=900,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"GitHub issue search failed (HTTP {resp.status_code}): {resp.text[:200]}")

        items = resp.json().get("items", [])
        return {
            "provider": "github",
            "query": q,
            "total_returned": len(items),
            "items": [
                {
                    "number": i.get("number"),
                    "title": i.get("title"),
                    "state": i.get("state"),
                    "is_pr": "pull_request" in i,
                    "comments": i.get("comments"),
                    "created_at": i.get("created_at"),
                    "updated_at": i.get("updated_at"),
                    "labels": [lb.get("name") for lb in i.get("labels", [])],
                    "url": i.get("html_url"),
                }
                for i in items
            ],
        }

    async def get_repo_info(self, owner: str, repo: str) -> dict[str, Any]:
        resp = await self._http.get(
            f"{API_BASE}/repos/{owner}/{repo}",
            provider="github",
            headers=self._headers(),
            cache_ttl=1800,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"GitHub repo metadata failed (HTTP {resp.status_code})")
        r = resp.json()
        return {
            "provider": "github",
            "full_name": r.get("full_name"),
            "description": r.get("description"),
            "default_branch": r.get("default_branch"),
            "stars": r.get("stargazers_count"),
            "forks": r.get("forks_count"),
            "open_issues": r.get("open_issues_count"),
            "language": r.get("language"),
            "topics": r.get("topics", []),
            "license": (r.get("license") or {}).get("spdx_id"),
            "created_at": r.get("created_at"),
            "updated_at": r.get("updated_at"),
            "homepage": r.get("homepage"),
            "url": r.get("html_url"),
        }

    async def get_releases(self, owner: str, repo: str, *, limit: int = 5) -> dict[str, Any]:
        resp = await self._http.get(
            f"{API_BASE}/repos/{owner}/{repo}/releases",
            provider="github",
            params={"per_page": max(1, min(limit, 15))},
            headers=self._headers(),
            cache_ttl=1800,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"GitHub releases fetch failed (HTTP {resp.status_code})")
        releases = resp.json()
        return {
            "provider": "github",
            "repository": f"{owner}/{repo}",
            "releases": [
                {
                    "tag_name": rel.get("tag_name"),
                    "name": rel.get("name"),
                    "published_at": rel.get("published_at"),
                    "prerelease": rel.get("prerelease"),
                    "url": rel.get("html_url"),
                    "notes_preview": (rel.get("body") or "")[:800],
                }
                for rel in releases
            ],
        }

    async def get_file(
        self,
        owner: str,
        repo: str,
        path: str = "README.md",
        *,
        ref: str | None = None,
        max_chars: int = 16000,
    ) -> dict[str, Any]:
        """Read a file (or README) from a GitHub repository."""
        is_readme = path.upper() == "README"
        endpoint = (
            f"{API_BASE}/repos/{owner}/{repo}/readme"
            if is_readme
            else f"{API_BASE}/repos/{owner}/{repo}/contents/{path.lstrip('/')}"
        )
        params = {"ref": ref} if ref else None
        resp = await self._http.get(
            endpoint,
            provider="github",
            params=params,
            headers=self._headers(),
            cache_ttl=1800,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"GitHub file fetch failed (HTTP {resp.status_code}) for {owner}/{repo}/{path}")
        data = resp.json()
        if isinstance(data, list):
            return {
                "provider": "github",
                "repository": f"{owner}/{repo}",
                "path": path,
                "type": "directory",
                "entries": [
                    {"name": e.get("name"), "type": e.get("type"), "path": e.get("path"), "size": e.get("size")}
                    for e in data[:100]
                ],
            }

        encoded = data.get("content", "")
        encoding = data.get("encoding", "")
        if encoding == "base64" and encoded:
            raw_text = base64.b64decode(encoded).decode("utf-8", errors="replace")
        else:
            raw_text = encoded

        url = data.get("html_url") or f"https://github.com/{owner}/{repo}/blob/{ref or 'HEAD'}/{path}"
        trimmed, truncated = truncate_text(raw_text, max_chars, source_url=url)
        return {
            "provider": "github",
            "repository": f"{owner}/{repo}",
            "path": data.get("path", path),
            "size": data.get("size"),
            "sha": data.get("sha"),
            "url": url,
            "truncated": truncated,
            "content": wrap_untrusted_content(trimmed, url, "github_file"),
        }
