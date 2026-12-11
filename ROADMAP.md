# Sunnyvale Roadmap

## Completed
- [x] Phase 1: Core architecture, `uv` + Python 3.12 project, `SafeHTTPClient`, SSRF/security layer, SearXNG deployment, web search, Trafilatura webpage extraction, MediaWiki Wikipedia provider, Streamable HTTP MCP server, Cline configuration.

## In Progress / Planned
- [ ] Phase 2: Stack Overflow, read-only GitHub, Context7 technical docs, Scientific literature (arXiv, Semantic Scholar, OpenAlex, Crossref), PyMuPDF page/section PDF extraction.
- [ ] Phase 3: Isolated Playwright browser automation, high-level deterministic research tools (`research`, `research_coding`, `research_science`, `compare_sources`), full capability profile endpoints.
- [ ] Phase 4: Persistent SQLite+FTS5 knowledge store, backup/restore CLI, portable Markdown skills (`skills/*.md`), MCP resources & prompts.
- [ ] Phase 5: Security & performance hardening, full live integration test suite across all 15 acceptance criteria, final documentation.

## Future Enhancements
- [ ] Offline Kiwix Wikipedia backend (`SUNNYVALE_WIKIPEDIA_BACKEND=kiwix`) using the existing `WikipediaBackend` protocol.
- [ ] Semantic / vector retrieval backend for `KnowledgeStore` using local CPU embeddings (e.g., `sqlite-vec` or `fastembed`).
- [ ] Optional authenticated LAN mode with TLS reverse proxy (Caddy/nginx) for multi-machine Wheatley/Woodhouse robotics clusters.
- [ ] Systemd user unit templates for automatic startup on WSL2/Ubuntu boot.
