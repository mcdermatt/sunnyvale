# AGENTS.md — Coding Agent Guide for Developing Sunnyvale

This document is for **coding agents** maintaining and extending the Sunnyvale repository.
(For runtime AI agents *using* Sunnyvale's tools, see `skills/` and `prompts/global_instructions.md`.)

## Repository Layout

- `src/sunnyvale/config.py` — `pydantic-settings` configuration (`SUNNYVALE_*` env vars).
- `src/sunnyvale/security.py` — SSRF / private IP / DNS rebinding guards, safe path confinement, untrusted data framing, secret redaction.
- `src/sunnyvale/http_client.py` — Shared `SafeHTTPClient` (rate limiting, retries, streaming byte cap, safe redirects, SQLite HTTP cache).
- `src/sunnyvale/formatting.py` — Deterministic output budgets, attribution-preserving truncation, Markdown section splitting, pagination.
- `src/sunnyvale/providers/` — Pure external API/service adapters (no MCP dependencies).
- `src/sunnyvale/services/` — Deterministic orchestration (`research.py`) and persistent storage (`knowledge.py`).
- `src/sunnyvale/tools/` — Thin MCP tool wrappers grouped by capability profile.
- `src/sunnyvale/resources.py` — MCP resources and prompts exposing `skills/*.md`.
- `src/sunnyvale/server.py` — Starlette ASGI server mounting `/health` and Streamable HTTP `/mcp` + profile endpoints.
- `config/searxng/` — SearXNG settings (local and Docker).
- `scripts/sunnyvale.sh` — Unified lifecycle CLI (`install`, `start`, `stop`, `restart`, `status`, `health`, `logs`, `test`, `update`, `backup`, `restore`).
- `tests/` — Unit tests (`pytest -m "not integration"`) and live integration tests (`pytest -m integration`).

## Development Conventions

1. **Python & Dependencies**: Use `uv` with Python 3.12 (`uv sync --extra dev`). Commit `pyproject.toml` and `uv.lock`; never commit `.venv/` or `data/`.
2. **Layer Separation**: Never import `mcp` inside `providers/` or `services/`. Keep tool schemas concise for local models.
3. **Security Invariants**:
   - Every external URL fetch MUST go through `SafeHTTPClient` or `validate_public_url()`.
   - Never expose external write/mutation endpoints (GitHub writes, browser form submits) by default.
   - Wrap untrusted external content with `wrap_untrusted_content()`.
   - Never commit `.env`, API keys, browser profiles, caches, or `data/knowledge/knowledge.sqlite`.
4. **Local Inference Port**: Port `127.0.0.1:8080` is reserved for `llama-server`. SearXNG uses `127.0.0.1:8888`, Sunnyvale MCP uses `127.0.0.1:9000`.
5. **Testing**: Run `uv run pytest` and `uv run ruff check src tests` before committing. Make atomic commits per phase/feature.
