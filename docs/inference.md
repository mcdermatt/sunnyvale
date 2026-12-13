# Local Inference Layer

Sunnyvale's MCP servers are model-agnostic and run on CPU. This document covers the
*optional* local LLM runtime that agent harnesses (Cline, Gemini CLI, custom agents,
scripts) can point at instead of a cloud provider. It is a separate concern from the
MCP server: nothing in `src/sunnyvale/` imports or requires it.

Everything is driven by one script:

```
scripts/inference/llm-server.sh          # lifecycle: start/status/verify/bench/stop
scripts/inference/inference.conf         # config (no secrets)
~/.config/sunnyvale/inference.conf       # optional per-host override (not committed)
```

## Backends

| Backend | `LLM_BACKEND` | Why |
| --- | --- | --- |
| `seppia` (default) | `seppia` | Native DFlash2 speculative decoding + `seal2` KV cache. |
| `llamacpp` | `llamacpp` | Fallback to an existing llama.cpp build (`LLM_LLAMA_CPP_DIR`, `LLM_LLAMACPP_BIN`). No speculative decoding. |

```bash
./scripts/inference/llm-server.sh backend  # active backend + endpoint for clients
./scripts/inference/llm-server.sh config   # every resolved value, incl. discovered model
./scripts/inference/llm-server.sh start    # load model in background, wait for /health
./scripts/inference/llm-server.sh status   # pid, uptime, VRAM, bound port
./scripts/inference/llm-server.sh verify   # /health + /v1/models round trip
./scripts/inference/llm-server.sh bench    # throughput sweep (see Benchmarks)
./scripts/inference/llm-server.sh stop     # SIGTERM, then SIGKILL after the timeout
```

`start --dry-run` prints the exact argv the backend would receive without launching
anything — use it when changing flags.

## Client contract

The endpoint is OpenAI-compatible:

- base URL `http://127.0.0.1:8080/v1`
- model id `qwen4` (from `LLM_SEPPCIA_MODEL_ID`) — **not** the GGUF filename
- auth only if `LLM_SEPPCIA_API_KEY` / `LLM_SEPPCIA_API_KEY_FILE` is set; empty means
  *no auth*, which is acceptable only because the bind address is loopback.

```bash
curl http://127.0.0.1:8080/v1/chat/completions \
  -H 'Content-Type: application/json' -H "Authorization: Bearer ${LLM_API_KEY:-local}" \
  -d '{"model":"qwen4","messages":[{"role":"user","content":"hi"}]}'
```

Two streaming details that clients must handle:

1. The first SSE frame is a bare `{"choices":[{"delta":{"role":"assistant"}}]}` with no
   content. Treating "first frame" as "first token" reports a TTFT of ~0 ms.
2. This model streams `reasoning_content` deltas before `content`. Both count as
   generated tokens in `usage.completion_tokens`, with
   `usage.completion_tokens_details.reasoning_tokens` reporting the split.

## Configuration

Resolution order: process environment → `~/.config/sunnyvale/inference.conf` → the
tracked `scripts/inference/inference.conf`.

| Variable | Default | Notes |
| --- | --- | --- |
| `LLM_HOST` / `LLM_PORT` | `127.0.0.1` / `8080` | port 8080 is why SearXNG listens on 8888 |
| `LLM_SEPPCIA_CTX` | `49152` | ceiling for this card; see the VRAM note below |
| `LLM_SEPPCIA_KV_MEM` | `seal2` | passed through as `--quant kv=seal2` |
| `LLM_SEPPCIA_VISION` | `off` | explicit `off`; bare `--vision` means auto |
| `LLM_SEPPCIA_MODEL_GLOB` / `_HINT` | discovery | snapshot hashes change on re-download, so the GGUF is found, not hard-coded; `LLM_SEPPCIA_MODEL` overrides |
| `LLM_SEPPCIA_MODEL_ID` | `qwen4` | the id clients must pass as `model` |
| `LLM_SEPPCIA_DRAFTER_PATH` | `~/models/Qwen4-DFlash2` | draft heads for DFlash2; must exist |
| `LLM_SEPPCIA_API_KEY_FILE` | empty | preferred over `LLM_SEPPCIA_API_KEY`: keeps the secret out of `ps` |
| `LLM_BENCH_*` | see conf | defaults for a bare `bench` |
| `LLM_HEALTH_TIMEOUT` | `900` | seconds to wait for the first `/health` 200 during load |
| `LLM_DATA_DIR` | `~/.local/share/sunnyvale/inference` | pid + log |
| `LLM_LOG_KEEP` | `3` | how many `server.log.N` archives a `start` retains; `0` keeps appending |

### Secrets

Never add a key to the tracked `inference.conf`. Put it in
`~/.config/sunnyvale/inference.conf` (chmod 600, uncommitted), and prefer
`LLM_SEPPCIA_API_KEY_FILE` over the literal `LLM_SEPPCIA_API_KEY` so the value is not
visible in the process list. `doctor` fails if a cloud inference key is present in the
environment: a local-LLM health check must never silently exercise a paid provider.

## Checking a host

```bash
./scripts/inference/llm-server.sh doctor          # fast checks
./scripts/inference/llm-server.sh doctor --full   # also runs `seppia doctor`
./scripts/inference/llm-server.sh gpu             # compute processes: pid, VRAM, owner
```

`doctor` verifies the binary resolves, the model is complete **per shard** (a split
GGUF is `*-00001-of-00002.gguf`, and HF snapshots are symlink farms, so sizes come from
`du -shL` and every shard is checked for existence and non-zero size), the drafter has
weights plus `config.json`, ctx is within budget, the port is not squatted by an
unmanaged process (a warning, not a failure), there is disk for
logs, and no cloud key leaked in. Over-budget ctx is reported as a note, not a failure,
since a smaller ctx still loads. `gpu` exists because a squatter process holding the
GPU looks identical to "the model is slow" otherwise. Under WSL2 `nvidia-smi` reports
per-process memory as `N/A`, so `gpu` falls back to host RSS and labels it `~NNNM(rss)`
— that is CPU-side footprint, not VRAM; the aggregate usage line is still the GPU's.

## Benchmarks

`bench.py` measures prompt-agnostic throughput per (workload, prompt size) cell: TTFT,
prefill tok/s, decode tok/s, total tok/s. Warmup rounds are excluded from the
aggregates. Prompt sizes are approximate — the server's reported prompt token count is
what the maths uses.

```bash
./scripts/inference/llm-server.sh bench                      # conf defaults
./scripts/inference/llm-server.sh bench --sizes 2048 --workloads chat --reps 1
./scripts/inference/llm-server.sh bench --max-tokens 256 --warmup 1
# gate a run instead of just reporting:
./scripts/inference/llm-server.sh bench --min-decode-tok-s 200 --max-ttft-s 1.0
```

Prompts use deterministic filler at a fixed chars-per-token ratio, so sizes are
approximations and only the position/values differ per rep — that is what makes runs
comparable. Prefix caching is therefore *on* by default (shared prompt prefix), which is
the realistic case; pass `--defeat-cache` for the cold-cache figure. `bench.py` also
writes `--json`/`--markdown` artifacts for diffing across builds, and the three
`--min-*`/`--max-*` gates exit non-zero so this can gate CI.

### Reference numbers

RTX 3090 (24 GB), `seppia` on `http://127.0.0.1:8080/v1` with model id `qwen4`,
measured 2026-12-13 15:45 EST with
`bench.py --sizes 512,2048 --workloads chat,reasoning --reps 1 --max-tokens 256 --warmup 0`
(no warmup; the numbers below are single-rep, so treat them as order-of-magnitude):

| workload | ~prompt | real prompt | TTFT s | prefill tok/s | decode tok/s | total tok/s | SSE frames |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| chat | 512 | 627 | 0.121 | 5172 | 249.7 | 773 | 96 |
| chat | 2048 | 2373 | 0.384 | 6180 | 230.4 | 1763 | 94 |
| reasoning | 512 | 635 | 0.126 | 5047 | 277.2 | 852 | 84 |
| reasoning | 2048 | 2381 | 0.388 | 6141 | 206.7 | 1627 | 105 |

Decode rate is measured from the first content-bearing frame, so it excludes prefill,
and `usage.completion_tokens` (not the SSE delta count) is the token basis — that is
what billing/throughput accounting uses. For regression gating collect `--reps 3` and
compare medians; single-rep cells vary by a few percent.

Two caveats visible in that run: the backend coalesces several tokens into one SSE
frame (~2.5 in the table above), so a frame is not a token; and `reasoning` hit the
256-token cap entirely inside reasoning (256/256), whereas `chat` spent 126 of 256 on
reasoning — expected at `max_tokens=256`, and worth knowing before comparing the sizes.

### Context / VRAM ceiling

49152 ctx is the ceiling for this card at ~21.6 GiB committed. 65536 measured 23.8 GiB
and made the WSL2 desktop sluggish; 131072 was not usable. `doctor` notes an over-budget
ctx rather than blocking it, on the assumption that a smaller ctx is still a working
model config — but raising it past 49152 is the operator's call, not a config tweak.

## Known pitfalls

- **Split GGUF, incomplete download.** One missing shard loads as a partially valid
  model. `doctor` asserts shard count, per-shard size and non-zero bytes.
- **First-frame TTFT.** See the client contract: the role-only frame is not a token.
- **Port 8080 owned by something unmanaged.** `start` refuses to bind over it;
  `status`/`gpu` label which pid holds the port and how much VRAM it owns.
- **`uv pip install` in the repo root**, which pollutes the tree with a second venv —
  this project uses `uv sync` only.
- **Bare `--vision`** means auto, not on; the script passes `off` explicitly to keep
  behaviour reproducible.
- **Coalesced SSE frames.** The backend pushes ~2.5 tokens per `data:` frame, so counting
  frames is not counting tokens. Token counts come from `usage.completion_tokens`; the
  frame count is reported only as a ratio check.
- **`--max-tokens` truncating reasoning.** This model emits `reasoning_content` inside the
  same budget as visible text, so `--max-tokens 256` can spend the whole budget thinking
  and answer nothing. Use ≥1024 when you care about answers, not just speed.