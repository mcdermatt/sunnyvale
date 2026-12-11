# Sunnyvale Architecture & Technical Decisions

## 1. Design Philosophy

Sunnyvale is a **persistent, self-hosted, model-agnostic MCP infrastructure server** designed to serve local and remote AI agents (such as Cline, Gemini CLI, and future Wheatley/Woodhouse robotics agents) independently of the underlying LLM, inference engine (`llama-server`), or agent harness.

Key principles:
- **Single modular Python service** (no unnecessary microservices) exposing standardized **MCP Streamable HTTP** (`http://127.0.0.1:9000/mcp`).
- **Strict separation of layers**: external providers (`src/sunnyvale/providers/`) and orchestration/storage services (`src/sunnyvale/services/`) have zero coupling to the MCP transport (`src/sunnyvale/tools/`, `src/sunnyvale/server.py`).
- **Free & self-hosted first**: SearXNG, MediaWiki, Stack Exchange, GitHub, Context7, arXiv, Semantic Scholar, OpenAlex, Crossref, Playwright, and SQLite+FTS5 work with zero paid subscriptions. Commercial search fallbacks (Brave, Tavily, SerpAPI, Exa) remain disabled unless credentials are explicitly configured.
- **CPU-only**: Sunnyvale never requires GPU resources, leaving the RTX 3090 completely dedicated to LLM inference (`llama-server` on `127.0.0.1:8080`).

## 2. Technology Selection (Verified Research)

| Component | Selected Implementation | Rationale |
|---|---|---|
| **MCP SDK & Transport** | Official `mcp` Python SDK (`FastMCP`, `stateless_http=True`, `streamable_http_app()`) mounted on Starlette + Uvicorn | Standardized Streamable HTTP transport (succeeds legacy SSE), built-in DNS rebinding protection (`TransportSecuritySettings`), clean ASGI composition for `/health` and profile endpoints. |
| **Package Management** | `uv` + Python 3.12 + `pyproject.toml` + `uv.lock` | Reproducible pinned installs without requiring root/system-wide Python changes; Python 3.12 guarantees prebuilt wheels for `lxml`, `pymupdf`, `playwright`, and `trafilatura`. |
| **General Search** | Self-hosted **SearXNG** on `127.0.0.1:8888` (JSON API enabled) | Avoids port `8080` (occupied by `llama-server`). Supported via both `docker-compose.yml` (when Docker is available) and an isolated local `uv` virtualenv (`data/searxng-env/`) when Docker is not installed. |
| **Webpage Extraction** | **Trafilatura** (primary) + **Playwright** headless Chromium (optional JS-rendered fallback) | Trafilatura leads independent article-extraction F1 benchmarks and runs in milliseconds on CPU; Playwright fallback handles SPAs without making every fetch pay browser overhead. |
| **Wikipedia** | Official MediaWiki Action API behind `WikipediaBackend` protocol | Full support for search, redirects, disambiguation detection, section-level retrieval, and references; protocol abstraction allows plugging in offline **Kiwix** later without changing MCP tools. |
| **Stack Overflow** | Official Stack Exchange API v2.3 | Direct structured access to questions, tag filtering, accepted answers, top-voted answers, scores, and attribution with quota tracking. |
| **GitHub** | Official GitHub REST API v3 (read-only) | Clean read-only repository/code/issue/PR search, file & README reading, metadata, and releases. Write endpoints are never exposed. |
| **Technical Docs** | **Context7** REST API (`/api/v2/libs/search`, `/api/v2/context`) + official docs fallback | Version-specific, up-to-date library documentation and code snippets; works without an API key (higher rate limits with `CONTEXT7_API_KEY`). |
| **Scientific Literature** | arXiv Atom API + Semantic Scholar + OpenAlex + Crossref + **PyMuPDF** (`fitz`) | Multi-source search normalized and deduplicated by DOI/arXiv ID/title; PyMuPDF provides fast CPU page-level and section/TOC-level PDF extraction. |
| **Browser Automation** | Isolated **Playwright** headless Chromium (`data/browser_profile/`) | Exposes structured accessibility tree snapshots for text-only models, isolated from personal browser profiles/cookies; write/submit actions disabled by default (`SUNNYVALE_BROWSER_ALLOW_WRITES=false`). |
| **Persistent Knowledge** | **SQLite + FTS5** behind `KnowledgeStore` protocol (`data/knowledge/knowledge.sqlite`) | Zero-daemon, durable, fast full-text search with provenance & tags; strictly separated from temporary HTTP cache (`data/cache/http_cache.sqlite`); protocol ready for future local embeddings/vector search. |

## 3. Capability Profiles & Context Efficiency

Local models have smaller context windows and can struggle with dozens of simultaneous tool definitions. Sunnyvale exposes configurable profiles without code changes:

- `/mcp` — Active default profile controlled by `SUNNYVALE_PROFILE` (`default` = core + coding + research + knowledge)
- `/mcp/core` — Web search, webpage reading, Wikipedia
- `/mcp/coding` — GitHub, Stack Overflow, technical documentation
- `/mcp/research` — Scientific literature, PDF extraction, high-level research
- `/mcp/browser` — Isolated Playwright browser automation
- `/mcp/knowledge` — Persistent knowledge storage and retrieval

All tools enforce configurable output budgets (`SUNNYVALE_DEFAULT_OUTPUT_BUDGET`), clean truncation preserving source attribution, and pagination where applicable.

## 4. Security Model & Limitations

- **Untrusted External Data**: All retrieved webpage, Wikipedia, Stack Overflow, GitHub, PDF, and browser text is wrapped in `<untrusted_external_data ...>` delimiters with a notice if common prompt-injection phrases are detected.
  - *Limitation*: Delimiter framing and heuristic scanning are defense-in-depth only; no prompt-injection filter is 100% effective against novel adversarial inputs. Agents and harnesses must still enforce tool-approval boundaries and never execute untrusted code automatically.
- **SSRF & DNS Rebinding Protection**: Every public URL fetch (and every HTTP redirect hop) resolves DNS and rejects loopback, RFC1918 private, link-local/cloud metadata (`169.254.169.254`), CGNAT, and reserved IP ranges, as well as `.local`/`.internal` hostnames and non-`http(s)` schemes.
- **Resource & Filesystem Bounds**: Streaming download size cap (`SUNNYVALE_MAX_DOWNLOAD_BYTES`), per-provider token-bucket rate limiting, concurrency semaphore, bounded retries, and `safe_child_path()` confinement for browser downloads (`data/downloads/`).
- **Network Binding**: Bound strictly to `127.0.0.1:9000` (and SearXNG to `127.0.0.1:8888`) by default, with MCP `TransportSecuritySettings` host-header validation. Optional `SUNNYVALE_AUTH_TOKEN` bearer middleware is built in for future LAN deployments.
- **Secret Redaction**: Configured API keys and bearer tokens are scrubbed from logs via `SecretRedactingFilter`.
