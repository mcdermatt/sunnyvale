"""Sunnyvale MCP Streamable HTTP Server (Starlette + official MCP SDK FastMCP)."""

from __future__ import annotations

import contextlib
import json
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from sunnyvale import __version__
from sunnyvale.config import Settings, get_settings
from sunnyvale.http_client import SafeHTTPClient
from sunnyvale.providers.browser import BrowserProvider
from sunnyvale.providers.docs import DocsProvider
from sunnyvale.providers.github import GitHubProvider
from sunnyvale.providers.pdf import PDFProvider
from sunnyvale.providers.science import ScienceProvider
from sunnyvale.providers.search import SearchProvider
from sunnyvale.providers.stackoverflow import StackOverflowProvider
from sunnyvale.providers.webpage import WebpageProvider
from sunnyvale.providers.wikipedia import create_wikipedia_provider
from sunnyvale.resources import register_resources_and_prompts
from sunnyvale.security import SecretRedactingFilter
from sunnyvale.services.knowledge import SQLiteKnowledgeStore
from sunnyvale.services.research import ResearchService
from sunnyvale.tools.browser import register_browser_tools
from sunnyvale.tools.coding import register_coding_tools
from sunnyvale.tools.core import register_core_tools
from sunnyvale.tools.knowledge import register_knowledge_tools
from sunnyvale.tools.research import register_research_tools

logger = logging.getLogger("sunnyvale.server")

PROFILE_GROUPS: dict[str, tuple[str, ...]] = {
    "core": ("core",),
    "coding": ("coding",),
    "research": ("research",),
    "browser": ("browser",),
    "knowledge": ("knowledge",),
    "default": ("core", "coding", "research", "knowledge"),
    "full": ("core", "coding", "research", "browser", "knowledge"),
}


def configure_logging(settings: Settings) -> None:
    """Configure structured logging with secret redaction."""
    level = getattr(logging, settings.log_level.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    redactor = SecretRedactingFilter(settings.configured_secrets())
    root = logging.getLogger()
    for handler in root.handlers:
        handler.addFilter(redactor)


class OptionalBearerAuthMiddleware(BaseHTTPMiddleware):
    """Optional bearer token middleware for future LAN deployments (inactive if token unset)."""

    def __init__(self, app: Any, token: str) -> None:
        super().__init__(app)
        self._token = token

    async def dispatch(self, request: Request, call_next: Any) -> Response:
        if not self._token or request.url.path == "/health":
            return await call_next(request)
        auth = request.headers.get("authorization", "")
        if auth != f"Bearer {self._token}":
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        return await call_next(request)


class SunnyvaleContext:
    """Holds shared providers, services, and lifecycle resources."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.started_at = time.time()
        self.http = SafeHTTPClient(settings)
        self.search = SearchProvider(self.http, settings)
        self.webpage = WebpageProvider(self.http, settings)
        self.wikipedia = create_wikipedia_provider(self.http, settings)
        self.stackoverflow = StackOverflowProvider(self.http, settings)
        self.github = GitHubProvider(self.http, settings)
        self.docs = DocsProvider(self.http, self.search, self.webpage, settings)
        self.science = ScienceProvider(self.http, settings)
        self.pdf = PDFProvider(self.http, settings)
        self.browser = BrowserProvider(settings)
        self.webpage.set_js_renderer(self.browser.render_html)
        self.research = ResearchService(
            search=self.search,
            webpage=self.webpage,
            wikipedia=self.wikipedia,
            stackoverflow=self.stackoverflow,
            github=self.github,
            docs=self.docs,
            science=self.science,
        )
        self.knowledge = SQLiteKnowledgeStore(settings=settings)
        self.extra_closers: list[Any] = [self.browser.close]

    async def close(self) -> None:
        for closer in self.extra_closers:
            try:
                await closer()
            except Exception as exc:
                logger.warning("Error closing component: %s", exc)
        await self.http.close()


def _build_mcp_server(
    name: str,
    groups: tuple[str, ...],
    ctx: SunnyvaleContext,
) -> MCPServer:
    """Create an MCPServer instance configured with selected tool groups."""
    mcp = MCPServer(
        name,
        version=__version__,
    )

    if "core" in groups:
        register_core_tools(
            mcp,
            search_provider=ctx.search,
            webpage_provider=ctx.webpage,
            wikipedia_provider=ctx.wikipedia,
        )
    if "coding" in groups:
        register_coding_tools(
            mcp,
            stackoverflow_provider=ctx.stackoverflow,
            github_provider=ctx.github,
            docs_provider=ctx.docs,
        )
    if "research" in groups:
        register_research_tools(
            mcp,
            science_provider=ctx.science,
            pdf_provider=ctx.pdf,
            research_service=ctx.research,
        )
    if "browser" in groups:
        register_browser_tools(mcp, browser_provider=ctx.browser)
    if "knowledge" in groups:
        register_knowledge_tools(mcp, knowledge_store=ctx.knowledge)

    register_resources_and_prompts(mcp)

    @mcp.tool()
    async def list_capabilities() -> str:
        """List active Sunnyvale capability profile, available tool groups, and provider status."""
        searx_ok = await ctx.search.searxng_healthy()
        payload = {
            "server": "sunnyvale",
            "version": __version__,
            "endpoint_profile": name,
            "active_groups": list(groups),
            "available_profiles": {k: list(v) for k, v in PROFILE_GROUPS.items()},
            "search_providers": ctx.search.available_providers(),
            "searxng_healthy": searx_ok,
            "wikipedia_backend": ctx.settings.wikipedia_backend,
        }
        return json.dumps(payload, indent=2)

    return mcp


def create_app(settings: Settings | None = None) -> Starlette:
    """Build the Starlette ASGI application exposing Streamable HTTP MCP endpoints and /health."""
    cfg = settings or get_settings()
    configure_logging(cfg)
    ctx = SunnyvaleContext(cfg)

    default_profile = cfg.profile.lower()
    if default_profile not in PROFILE_GROUPS:
        logger.warning("Unknown profile '%s'; falling back to 'default'", default_profile)
        default_profile = "default"

    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=cfg.allowed_hosts_list,
    )

    # Build MCPServer instances for /mcp (configured default profile) and named profile endpoints
    mcp_instances: dict[str, MCPServer] = {
        "default": _build_mcp_server(
            f"sunnyvale ({default_profile})", PROFILE_GROUPS[default_profile], ctx
        ),
        "core": _build_mcp_server("sunnyvale-core", PROFILE_GROUPS["core"], ctx),
        "coding": _build_mcp_server("sunnyvale-coding", PROFILE_GROUPS["coding"], ctx),
        "research": _build_mcp_server("sunnyvale-research", PROFILE_GROUPS["research"], ctx),
        "browser": _build_mcp_server("sunnyvale-browser", PROFILE_GROUPS["browser"], ctx),
        "knowledge": _build_mcp_server("sunnyvale-knowledge", PROFILE_GROUPS["knowledge"], ctx),
    }

    profile_paths: dict[str, str] = {
        "default": "/mcp",
        "core": "/mcp/core",
        "coding": "/mcp/coding",
        "research": "/mcp/research",
        "browser": "/mcp/browser",
        "knowledge": "/mcp/knowledge",
    }

    mcp_apps = {
        k: inst.streamable_http_app(
            streamable_http_path=profile_paths[k],
            stateless_http=True,
            transport_security=security,
            host=cfg.host,
        )
        for k, inst in mcp_instances.items()
    }

    @contextlib.asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        async with contextlib.AsyncExitStack() as stack:
            for inst in mcp_instances.values():
                await stack.enter_async_context(inst.session_manager.run())
            logger.info(
                "Sunnyvale v%s started on http://%s:%s/mcp (profile=%s)",
                __version__,
                cfg.host,
                cfg.port,
                default_profile,
            )
            try:
                yield
            finally:
                logger.info("Shutting down Sunnyvale...")
                await ctx.close()

    async def health(_request: Request) -> JSONResponse:
        searx_ok = await ctx.search.searxng_healthy()
        return JSONResponse(
            {
                "status": "ok",
                "version": __version__,
                "profile": default_profile,
                "uptime_seconds": round(time.time() - ctx.started_at, 1),
                "endpoints": {
                    "default": "/mcp",
                    "profiles": [f"/mcp/{k}" for k in mcp_apps if k != "default"],
                },
                "providers": {
                    "searxng": {"url": cfg.searxng_url, "healthy": searx_ok},
                    "search_providers": ctx.search.available_providers(),
                    "wikipedia": cfg.wikipedia_backend,
                },
            }
        )

    routes: list[Any] = [Route("/health", health, methods=["GET"])]
    for k in ("core", "coding", "research", "browser", "knowledge", "default"):
        routes.extend(mcp_apps[k].routes)

    app = Starlette(routes=routes, lifespan=lifespan)
    if cfg.auth_token:
        app.add_middleware(OptionalBearerAuthMiddleware, token=cfg.auth_token)
    return app


def main() -> None:
    cfg = get_settings()
    app = create_app(cfg)
    uvicorn.run(
        app,
        host=cfg.host,
        port=cfg.port,
        log_level=cfg.log_level.lower(),
    )


if __name__ == "__main__":
    main()
