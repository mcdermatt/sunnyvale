# Cline in VS Code (WSL2)

How to point Cline — the VS Code extension, running as a **Remote-WSL** session against
this repo — at Sunnyvale's MCP server. Verified 2026-12-13 against Cline
`saoudrizwan.claude-dev-4.1.28` on WSL2/Ubuntu, `wslinfo --networking-mode` = `nat`.

For the LLM that *drives* Cline, see [inference.md](inference.md); that is a separate
concern and Sunnyvale is model-agnostic.

## 1. Know which side of the WSL boundary Cline runs on

This is the only step that genuinely varies, because it decides whether `127.0.0.1` in the
MCP config means *this* Linux or the Windows host.

| Cline installed in | Extension host | `127.0.0.1:9000` reaches |
| --- | --- | --- |
| WSL (Remote-WSL window) | `~/.vscode-server/` | Sunnyvale in WSL — **works as-is** |
| Windows (native, no remote) | `%USERPROFILE%\.vscode\extensions\` | the Windows host, not WSL |

```bash
ls ~/.vscode-server/extensions   | grep -i claude-dev   # WSL-side install
ls /mnt/c/Users/*/.vscode/extensions | grep -i claude-dev   # Windows-side install
echo "$TERM_PROGRAM $WSLENV"      # vscode + VSCODE_WSL_EXT_LOCATION => remote window
```

Grep for `claude-dev`, not "Cline": the extension is published as
`saoudrizwan.claude-dev`, so a `grep cline` matches nothing even when it is installed.

The templates assume the WSL-side layout, which is the recommended one: Sunnyvale binds
`127.0.0.1` only (`src/sunnyvale/config.py`), so it is not reachable from Windows anyway,
and keeping both halves in one kernel avoids WSL2's localhost-forwarding quirks entirely.

If you do run Cline on the Windows side, you depend on WSL2's localhost forwarding for
`localhost:9000`, and the Host header Cline then sends must still pass the server's
DNS-rebinding allowlist (`SUNNYVALE_ALLOWED_HOSTS`, default `127.0.0.1,localhost,[::1]`).
Diagnosing that from the WSL side is two commands:

```bash
./scripts/sunnyvale.sh health    # does the server answer at all?
ss -ltnp | grep 9000             # is it listening, and on which address?
```

## 2. Start Sunnyvale first

Cline does not launch or re-dial the server for you. A server that was down when VS Code
opened stays disconnected, so start it *before*, not after:

```bash
./scripts/sunnyvale.sh start     # SearXNG on :8888, then MCP on :9000
./scripts/sunnyvale.sh health    # expect "status": "ok"
curl -s http://127.0.0.1:9000/health | python3 -m json.tool
```

`/health` reports `version`, `profile`, `uptime_seconds`, the `endpoints` map and
`providers` (including `searxng.healthy`). If `searxng.healthy` is `false` the MCP endpoint
still answers but `web_search` will not — worth reading before blaming Cline. For
unattended startup use the systemd user unit in the README.
## 3. Add the server to Cline

Use Cline's **MCP Servers → Edit Global MCP Settings** action rather than hand-editing a
path you have to remember; the file lives in the extension's own globalStorage:

```
~/.vscode-server/data/User/globalStorage/saoudrizwan.claude-dev/settings/cline_mcp_settings.json
```

(For a Windows-side install the same relative layout sits under `%USERPROFILE%\.vscode\`,
so the *directory* is the part to confirm, not the filename. Cline also keeps a `.bak`
beside it.)

Paste [`clients/cline_mcp_settings.json`](../clients/cline_mcp_settings.json); the one
required entry is:

```json
{
  "mcpServers": {
    "sunnyvale": {
      "type": "streamableHttp",
      "url": "http://127.0.0.1:9000/mcp",
      "disabled": false
    }
  }
}
```

Two details are easy to get wrong, and both fail quietly rather than loudly:

- **`type` must be `streamableHttp`.** The server uses the MCP Streamable HTTP transport
  with `stateless_http=True` (`src/sunnyvale/server.py`, via `streamable_http_app()`),
  which supersedes the legacy SSE transport. An `sse` entry will not negotiate.
- **The path matters.** The endpoint is `/mcp`, not the bare port — there is no handler at
  `/`.

Reload the window afterwards so Cline re-reads the file, then confirm the tool list
appears under the MCP section of the Cline panel before asking it for anything.

### Profiles are just extra URLs

`/mcp` is whichever profile `SUNNYVALE_PROFILE` selects (default: core + coding +
research + knowledge). If a small local model drowns in 17 tool definitions, register a
narrow profile as its own entry instead — `core`, `coding`, `research`, `browser`,
`knowledge` each answer on `/mcp/<name>`:

| Entry | URL | Use for |
| --- | --- | --- |
| `sunnyvale-core` | `http://127.0.0.1:9000/mcp/core` | search, page reads, Wikipedia |
| `sunnyvale-coding` | `http://127.0.0.1:9000/mcp/coding` | GitHub, Stack Overflow, docs |
| `sunnyvale-research` | `http://127.0.0.1:9000/mcp/research` | arXiv/Semantic Scholar, PDF extraction |

## 4. The `autoApprove` list is a decision, not boilerplate

The shipped template pre-approves 17 read-only tools (`list_capabilities`, `web_search`,
`read_webpage`, `wikipedia_*`, `stackoverflow_*`, `github_search_repos`,
`github_get_file`, `docs_*`, `science_*`, `knowledge_*`) so routine lookups don't prompt.
Anything that writes, browses, or can't be undone is **deliberately absent** and asks
every time. Keep that split when editing it: approval here is also the control that bounds
the untrusted-data risk described in [architecture.md](architecture.md) §4 — fetched pages
are delimiter-wrapped and scanned, but auto-approved calls are precisely where injected
instructions get to run unattended.
## 5. Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| "Failed to connect" / connection refused | Sunnyvale isn't running | `./scripts/sunnyvale.sh start`, then `health` |
| MCP connects but `web_search` errors | SearXNG down | check `searxng.healthy` in `/health` |
| Tool list empty though the config is right | config edited after the window opened | reload the VS Code window |
| Transport / negotiation error | `type` is `sse`, or `/mcp` missing | use `streamableHttp` + `/mcp` |
| HTTP 401 | `SUNNYVALE_AUTH_TOKEN` is set | unset it for loopback, or send the bearer header |
| Host rejected | request `Host` not in the allowlist | add it to `SUNNYVALE_ALLOWED_HOSTS` |
| No Cline panel entries at all | Cline is installed Windows-side | see §1 |

## Note on scope

This page covers only the Cline side of the join. The server, its capability profiles and
provider backends are in [architecture.md](architecture.md); the lifecycle commands are in
the README and, for the model behind Cline itself, [inference.md](inference.md).