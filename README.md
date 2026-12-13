# Sunnyvale — Model-Agnostic Agent Infrastructure

**Sunnyvale** is a persistent, self-hosted, model-agnostic [Model Context Protocol (MCP)](https://modelcontextprotocol.io) infrastructure platform that gives local and cloud AI agents (including robotics projects like **Wheatley** and **Woodhouse**) reliable internet access, technical documentation, scientific literature retrieval, isolated browser automation, high-level deterministic research, and persistent knowledge storage.

Sunnyvale runs completely on **CPU** (zero GPU requirement) and is independent of your LLM, inference server (`llama-server`), or agent harness (Cline, Gemini CLI, or any MCP Streamable HTTP client).

---

## Architecture Overview

- **Transport**: Standardized MCP **Streamable HTTP** (`http://127.0.0.1:9000/mcp`) using the official Python `mcp` v2 SDK (`MCPServer`) mounted on Starlette + Uvicorn.
- **Capability Profiles** (no code changes required):
  - `/mcp` — Default general-purpose profile (configured via `SUNNYVALE_PROFILE=default`: Core + Coding + Research + Knowledge)
  - `/mcp/core` — Web search (SearXNG), webpage extraction (Trafilatura + JS fallback), Wikipedia (MediaWiki API)
  - `/mcp/coding` — Stack Overflow (Stack Exchange API v2.3), GitHub (read-only REST API), Technical Docs (Context7 + official docs fallback)
  - `/mcp/research` — Scientific papers (arXiv, OpenAlex, Semantic Scholar, Crossref), PyMuPDF page/section PDF extraction, high-level concurrent research (`research`, `research_coding`, `research_science`, `compare_sources`)
  - `/mcp/browser` — Isolated Playwright headless Chromium with ARIA accessibility snapshots and write gating
  - `/mcp/knowledge` — Persistent SQLite + FTS5 knowledge store with provenance, tags, and backup/restore
  - `/health` — JSON health check
- **Self-Hosted Search**: Local **SearXNG** on `http://127.0.0.1:8888` (avoiding port `8080` used by `llama-server`), with JSON API enabled. Supports both Docker Compose (`docker-compose.yml`) and an isolated local `uv` virtualenv (`data/searxng-env/`).
- **Portable Skills**: Reusable runtime Markdown guides in `skills/*.md` and `prompts/global_instructions.md`, also exposed as MCP resources (`sunnyvale://skills/<name>`, `sunnyvale://instructions`) and prompts.

See [`docs/architecture.md`](docs/architecture.md) for detailed design rationale and security model.

---

## Quick Start (Ubuntu / WSL2)

```bash
# 1. Install dependencies, Playwright Chromium, and local SearXNG (if Docker is not installed)
./scripts/sunnyvale.sh install

# 2. (Optional) Copy environment template to configure optional API keys or profile
cp .env.example .env

# 3. Start SearXNG + Sunnyvale MCP server
./scripts/sunnyvale.sh start

# 4. Verify health
./scripts/sunnyvale.sh health
```

### Docker Compose Deployment (Optional)

If Docker Engine + Docker Compose are installed:

```bash
docker compose up -d
```

---

## Management Commands

```bash
./scripts/sunnyvale.sh install          # Install deps, Chromium, and local SearXNG
./scripts/sunnyvale.sh start            # Start SearXNG and Sunnyvale MCP server
./scripts/sunnyvale.sh stop             # Stop services cleanly
./scripts/sunnyvale.sh restart          # Restart services
./scripts/sunnyvale.sh status           # Show running PIDs / status
./scripts/sunnyvale.sh health           # Check /health and SearXNG /healthz
./scripts/sunnyvale.sh logs [server|searxng]
./scripts/sunnyvale.sh test             # Run unit and integration tests
./scripts/sunnyvale.sh update           # Refresh uv.lock and sync deps
./scripts/sunnyvale.sh backup [path]    # Export persistent knowledge to JSON
./scripts/sunnyvale.sh restore <path>   # Restore persistent knowledge from JSON
```

---

## Client Configuration

Ready-to-use client templates are provided in [`clients/`](clients/):
- **Cline (VS Code / WSL2)**: [`clients/cline_mcp_settings.json`](clients/cline_mcp_settings.json) — uses `"type": "streamableHttp"` pointing to `http://127.0.0.1:9000/mcp`. Setup, WSL-vs-Windows networking, and troubleshooting: [`docs/cline-vscode.md`](docs/cline-vscode.md).
- **Gemini CLI**: [`clients/gemini_cli_settings.json`](clients/gemini_cli_settings.json)
- **Generic MCP Clients**: [`clients/generic_mcp.json`](clients/generic_mcp.json)

### Optional Automatic Startup (systemd user service)

To start Sunnyvale automatically on WSL2/Ubuntu login (requires systemd enabled in `/etc/wsl.conf`):

```ini
# ~/.config/systemd/user/sunnyvale.service
[Unit]
Description=Sunnyvale MCP Infrastructure
After=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=/home/derm/sunnyvale
ExecStart=/home/derm/sunnyvale/scripts/sunnyvale.sh start
ExecStop=/home/derm/sunnyvale/scripts/sunnyvale.sh stop

[Install]
WantedBy=default.target
```

Enable with `systemctl --user enable --now sunnyvale.service`.

---

## Optional API Credentials

Sunnyvale works completely free with **zero API keys**. Optional environment variables in `.env` unlock higher rate limits or additional providers:

| Variable | Benefit |
|---|---|
| `GITHUB_TOKEN` | Raises GitHub rate limit from 60/hr to 5,000/hr and enables `github_search_code` |
| `STACKEXCHANGE_API_KEY` | Raises Stack Overflow daily quota from 300 to 10,000 requests/day |
| `CONTEXT7_API_KEY` | Higher rate limits for Context7 technical documentation lookups |
| `SEMANTIC_SCHOLAR_API_KEY` | Dedicated rate limit for Semantic Scholar citation/reference graphs |
| `OPENALEX_EMAIL` / `CROSSREF_MAILTO` | Polite-pool faster routing for OpenAlex and Crossref |
| `BRAVE_SEARCH_API_KEY` / `TAVILY_API_KEY` / `SERPAPI_API_KEY` / `EXA_API_KEY` | Optional commercial web search fallbacks (disabled unless set) |
| `SUNNYVALE_AUTH_TOKEN` | Enables Bearer token auth for future authenticated LAN deployments |

---

## Security

- Bound to `127.0.0.1` by default with DNS rebinding protection (`TransportSecuritySettings`).
- Every external URL fetch and redirect hop enforces SSRF blocking against loopback, RFC1918 private, link-local/cloud metadata (`169.254.169.254`), and `.local`/`.internal` targets.
- External content is wrapped in `<untrusted_external_data>` tags with prompt-injection heuristic notices.
- GitHub is strictly read-only; browser form entry and consequential clicks are disabled by default (`SUNNYVALE_BROWSER_ALLOW_WRITES=false`); browser runs in an isolated profile (`data/browser_profile/`).
- Configured secrets are automatically redacted from logs.
