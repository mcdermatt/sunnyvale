"""Coding profile tools: Stack Overflow, read-only GitHub, and technical documentation."""

from __future__ import annotations

import json

from mcp.server.mcpserver import MCPServer

from sunnyvale.providers.docs import DocsProvider
from sunnyvale.providers.github import GitHubProvider
from sunnyvale.providers.stackoverflow import StackOverflowProvider


def register_coding_tools(
    mcp: MCPServer,
    *,
    stackoverflow_provider: StackOverflowProvider,
    github_provider: GitHubProvider,
    docs_provider: DocsProvider,
) -> None:
    """Register Stack Overflow, GitHub (read-only), and Technical Docs tools."""

    @mcp.tool()
    async def stackoverflow_search(
        query: str,
        tags: list[str] | None = None,
        accepted_only: bool = False,
        sort: str = "relevance",
        max_results: int = 8,
    ) -> str:
        """Search Stack Overflow questions with optional tag/language filters.

        Args:
            query: Search keywords or error message.
            tags: Optional list of tags (e.g. ['python', 'asyncio']).
            accepted_only: If true, only return questions with an accepted answer.
            sort: 'relevance', 'votes', 'activity', or 'creation'.
            max_results: Max questions to return (1-20).
        """
        res = await stackoverflow_provider.search_questions(
            query, tags=tags, accepted_only=accepted_only, sort=sort, max_results=max_results
        )
        return json.dumps(res, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def stackoverflow_question(
        question_id: int,
        max_answers: int = 3,
        include_comments: bool = True,
        max_chars: int = 14000,
    ) -> str:
        """Retrieve a Stack Overflow question, its accepted answer, top answers, and comments.

        Args:
            question_id: Numeric Stack Overflow question ID.
            max_answers: Number of top answers to include (accepted answer is always first).
            include_comments: Include top-voted question comments.
            max_chars: Output character budget.
        """
        res = await stackoverflow_provider.get_question(
            question_id,
            max_answers=max_answers,
            include_comments=include_comments,
            max_chars=max_chars,
        )
        return json.dumps(res, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def github_search_repos(
        query: str, sort: str = "stars", max_results: int = 8
    ) -> str:
        """Search public GitHub repositories (read-only).

        Args:
            query: GitHub repository search query.
            sort: 'stars', 'forks', or 'updated'.
            max_results: Max repositories to return (1-20).
        """
        res = await github_provider.search_repositories(
            query, sort=sort, max_results=max_results
        )
        return json.dumps(res, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def github_search_code(
        query: str, repo: str | None = None, max_results: int = 8
    ) -> str:
        """Search code on GitHub (read-only; requires GITHUB_TOKEN).

        Args:
            query: Code search query.
            repo: Optional 'owner/repo' filter.
            max_results: Max code matches (1-20).
        """
        res = await github_provider.search_code(query, repo=repo, max_results=max_results)
        return json.dumps(res, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def github_search_issues(
        query: str,
        repo: str | None = None,
        kind: str = "all",
        state: str | None = None,
        max_results: int = 8,
    ) -> str:
        """Search GitHub issues and pull requests (read-only).

        Args:
            query: Search keywords.
            repo: Optional 'owner/repo' filter.
            kind: 'all', 'issue', or 'pr'.
            state: Optional 'open' or 'closed'.
            max_results: Max items (1-20).
        """
        res = await github_provider.search_issues(
            query, repo=repo, kind=kind, state=state, max_results=max_results
        )
        return json.dumps(res, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def github_repo_info(owner: str, repo: str, include_releases: bool = True) -> str:
        """Get GitHub repository metadata and optional recent releases (read-only)."""
        info = await github_provider.get_repo_info(owner, repo)
        if include_releases:
            try:
                rels = await github_provider.get_releases(owner, repo, limit=5)
                info["recent_releases"] = rels.get("releases", [])
            except Exception as exc:
                info["releases_warning"] = str(exc)
        return json.dumps(info, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def github_get_file(
        owner: str,
        repo: str,
        path: str = "README",
        ref: str | None = None,
        max_chars: int = 16000,
    ) -> str:
        """Read a file, directory listing, or README from a public GitHub repository (read-only).

        Args:
            owner: GitHub organization or username.
            repo: Repository name.
            path: File path within the repo, or 'README' for the default README.
            ref: Optional branch, tag, or commit SHA.
            max_chars: Output character budget.
        """
        res = await github_provider.get_file(
            owner, repo, path=path, ref=ref, max_chars=max_chars
        )
        return json.dumps(res, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def docs_resolve_library(library_name: str, max_results: int = 6) -> str:
        """Resolve a library name to Context7 library IDs and available versions."""
        res = await docs_provider.resolve_library(library_name, max_results=max_results)
        return json.dumps(res, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def docs_query(
        library_id: str,
        query: str,
        version: str | None = None,
        max_chars: int = 14000,
    ) -> str:
        """Retrieve version-specific API documentation and code examples from Context7.

        Args:
            library_id: Library ID returned by docs_resolve_library (e.g. '/pydantic/pydantic').
            query: API or feature question.
            version: Optional version target.
            max_chars: Output character budget.
        """
        res = await docs_provider.query_docs(
            library_id, query, version=version, max_chars=max_chars
        )
        return json.dumps(res, indent=2, ensure_ascii=False)

    @mcp.tool()
    async def docs_lookup(
        library: str,
        topic: str,
        version: str | None = None,
        max_chars: int = 12000,
    ) -> str:
        """One-step documentation lookup: resolves library via Context7 with official-docs fallback."""
        res = await docs_provider.search_official_docs(
            library, topic, version=version, max_chars=max_chars
        )
        return json.dumps(res, indent=2, ensure_ascii=False)
