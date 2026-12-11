# Sunnyvale Roadmap

## Completed
- [x] **Phase 1 — Core Infrastructure**: Modular Python 3.12 (`uv`) project, official `mcp` v2 Streamable HTTP server on `127.0.0.1:9000/mcp`, self-hosted SearXNG (`127.0.0.1:8888`, JSON API enabled), `SafeHTTPClient` (SSRF, redirects, retries, rate limits, SQLite HTTP cache), Trafilatura webpage extraction, MediaWiki Wikipedia provider (pluggable `WikipediaBackend` protocol), Cline integration.
- [x] **Phase 2 — Technical & Scientific Research**: Stack Overflow (Stack Exchange API v2.3), read-only GitHub REST API, Context7 technical docs + official docs fallback, multi-provider scientific literature search (arXiv, OpenAlex, Semantic Scholar, Crossref) with DOI/arXiv/title deduplication, PyMuPDF page/TOC PDF extraction.
- [x] **Phase 3 — Advanced Capabilities**: Isolated Playwright headless Chromium browser automation with ARIA accessibility snapshots and write gating, JS-rendered webpage fallback, high-level deterministic research tools (`research`, `research_coding`, `research_science`, `compare_sources`), isolated capability profile endpoints (`/mcp/core`, `/mcp/coding`, `/mcp/research`, `/mcp/browser`).
- [x] **Phase 4 — Persistent Knowledge & Portable Skills**: SQLite + FTS5 persistent knowledge store (`KnowledgeStore` protocol) with tags, provenance, confirmation-gated deletion, and JSON backup/restore CLI; 7 portable Markdown skills in `skills/`; `prompts/global_instructions.md`; MCP resources and prompts.
- [x] **Phase 5 — Hardening & Validation**: Comprehensive security & unit tests, live integration tests covering all 15 acceptance criteria, full documentation, and clean atomic Git history.

## Known Limitations
- **Docker not installed on current host**: `docker-compose.yml` and `Dockerfile` are provided and ready for Docker hosts, while the current WSL2 host runs SearXNG natively in an isolated `uv` virtualenv (`data/searxng-env/`) via `scripts/sunnyvale.sh`.
- **GitHub Code Search**: GitHub's `/search/code` API requires a `GITHUB_TOKEN`; all other GitHub tools (repo search, issues/PRs, file/README reading, metadata, releases) work unauthenticated within GitHub's 60 req/hr limit.
- **Prompt Injection Defense**: `<untrusted_external_data>` framing and heuristic notices provide defense-in-depth but cannot guarantee immunity against novel adversarial prompts; harnesses should maintain tool-approval controls.
- **Semantic Scholar Unauthenticated Rate Limits**: Without `SEMANTIC_SCHOLAR_API_KEY`, Semantic Scholar may occasionally return HTTP 429; Sunnyvale handles this gracefully via partial-failure reporting and OpenAlex fallback.

## Future Roadmap
- [ ] Offline **Kiwix** Wikipedia backend (`SUNNYVALE_WIKIPEDIA_BACKEND=kiwix`) implementing `WikipediaBackend`.
- [ ] Local CPU semantic/vector retrieval backend for `KnowledgeStore` (e.g., `sqlite-vec` + lightweight CPU embeddings).
- [ ] Optional authenticated TLS reverse proxy (Caddy/nginx) for multi-machine LAN access across Wheatley and Woodhouse robotics hardware.
- [ ] Optional `systemd --user` installer subcommand in `scripts/sunnyvale.sh`.
