#!/usr/bin/env python3
"""Benchmark the local Sunnyvale inference layer.

Measures time-to-first-token (TTFT), prefill throughput and decode
throughput for an OpenAI-compatible endpoint, across prompt sizes and
workloads, and optionally gates the run on minimum performance targets.

Standard library only, so it runs under the repo venv or system python.

Examples
--------
    # default sweep used to reproduce the documented numbers
    python3 scripts/inference/bench.py

    # fast smoke test with gates
    python3 scripts/inference/bench.py --sizes 512,2048 --reps 1 \
        --min-prefill-tok-s 100 --min-decode-tok-s 50 --max-ttft-s 5

    # machine-readable output for later comparison
    python3 scripts/inference/bench.py --json bench.json --markdown bench.md

Exit code is 1 when a gate fails, 0 otherwise (2 on usage/IO errors).
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

DEFAULT_BASE_URL = os.environ.get("LLM_BASE_URL", "http://127.0.0.1:8080/v1")
DEFAULT_MODEL = os.environ.get("LLM_MODEL_ID", "qwen4")
DEFAULT_API_KEY = os.environ.get("LLM_API_KEY", "local")
DEFAULT_SIZES = (512, 2048, 8192, 16384)
DEFAULT_REPS = 3

# Filler is deterministic and shared across runs so that token counts are
# comparable; only the nonce changes to defeat prefix caching.
_FILLER = (
    "The retention policy for the nightly aggregate differs from the "
    "transactional ledger, and reconciliation runs after the warehouse load "
    "completes. Consider the following ordering constraints when you plan the "
    "migration, because the scheduler will retry a failed stage twice before "
    "paging the on-call engineer."
)
_TOKEN_CHARS = 4.0  # rough chars-per-token ratio, used only for prompt sizing


@dataclass
class Sample:
    """One measured request."""

    workload: str
    size: int
    rep: int
    cached: bool
    ttft_s: float | None = None
    prefill_s: float | None = None
    decode_s: float | None = None
    wall_s: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    stream_frames: int = 0
    prefill_tok_s: float = 0.0
    decode_tok_s: float = 0.0
    total_tok_s: float = 0.0
    error: str | None = None


@dataclass
class Bench:
    """Aggregate results plus the gate thresholds the caller supplied."""

    samples: list[Sample] = field(default_factory=list)
    min_prefill_tok_s: float | None = None
    min_decode_tok_s: float | None = None
    max_ttft_s: float | None = None

    @property
    def failures(self) -> list[str]:
        """Threshold violations gathered from every successful sample."""
        bad: list[str] = []
        for s in self.samples:
            if s.error:
                continue
            if self.min_prefill_tok_s and s.prefill_tok_s < self.min_prefill_tok_s:
                bad.append(
                    f"{s.workload}/{s.size}: prefill {s.prefill_tok_s:.1f} tok/s "
                    f"< {self.min_prefill_tok_s:.1f}"
                )
            if self.min_decode_tok_s and s.decode_tok_s < self.min_decode_tok_s:
                bad.append(
                    f"{s.workload}/{s.size}: decode {s.decode_tok_s:.1f} tok/s "
                    f"< {self.min_decode_tok_s:.1f}"
                )
            if self.max_ttft_s and s.ttft_s is not None and s.ttft_s > self.max_ttft_s:
                bad.append(
                    f"{s.workload}/{s.size}: TTFT {s.ttft_s:.3f}s "
                    f"> {self.max_ttft_s:.3f}s"
                )
        return bad


def build_prompt(workload: str, size: int, nonce: str) -> list[dict[str, str]]:
    """Build a chat prompt whose rendered length is close to `size` tokens.

    Sizes are approximations; the server reports the authoritative prompt token
    count and that is what the throughput maths uses.
    """
    target_words = max(24, int(size * _TOKEN_CHARS / 4.0))
    filler_words: list[str] = []
    while len(filler_words) < target_words:
        filler_words.extend(_FILLER.split())
    body = " ".join(filler_words[:target_words])

    instructions = {
        "chat": "Summarise the passage above in three bullet points.",
        "coding": (
            "Refactor the passage above into a numbered list of actionable "
            "tasks, then write a Python function named `schedule_tasks` that "
            "models the ordering constraints described in it."
        ),
        "reasoning": (
            "Reason step by step about the passage above, then state the "
            "strongest objection to the implied plan."
        ),
    }
    return [
        {"role": "system", "content": "You are a precise engineering assistant."},
        {
            "role": "user",
            # With --defeat-cache the nonce keeps the prefix cache cold between
            # reps without materially changing the workload; it sits at the
            # front so every later token still sees identical context.
            "content": (
                f"[run-{nonce}] " if nonce else ""
            )
            + body
            + "\n\n"
            + instructions[workload],
        },
    ]


def _split_usage(usage: dict) -> tuple[int, int, int]:
    """Return (prompt_tokens, total_completion_tokens, reasoning_tokens)."""
    details = usage.get("completion_tokens_details") or {}
    reasoning = details.get("reasoning_tokens") or 0
    return (
        usage.get("prompt_tokens") or 0,
        usage.get("completion_tokens") or 0,
        reasoning,
    )


def measure_streaming(
    args: argparse.Namespace,
    workload: str,
    size: int,
    rep: int,
    nonce: str,
) -> Sample:
    """Run one streaming chat completion and derive TTFT/throughput from it."""
    sample = Sample(workload=workload, size=size, rep=rep, cached=False)
    payload = {
        "model": args.model,
        "messages": build_prompt(workload, size, nonce),
        "max_tokens": args.max_tokens,
        "temperature": 0,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    url = f"{args.base_url.rstrip('/')}/chat/completions"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {args.api_key}",
            "Accept": "text/event-stream",
        },
        method="POST",
    )

    started = time.perf_counter()
    first_event = None
    # The backend emits a stripped `{"delta":{"role":"assistant"}}` frame before
    # any token exists. Timing that frame would report a TTFT of ~0 ms and an
    # absurd prefill rate, so measure from the first frame carrying content
    # (reasoning counts as generated output on this model).
    first_content = None
    prompt_tokens = 0
    completion_tokens = 0
    reasoning_tokens = 0
    stream_tokens = 0  # fallback when the server omits usage
    frames = 0  # SSE data frames; the backend coalesces several tokens per frame

    try:
        with urllib.request.urlopen(req, timeout=args.request_timeout) as resp:
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                frames += 1
                if data == "[DONE]":
                    break
                if first_event is None:
                    first_event = time.perf_counter()
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue
                usage = chunk.get("usage")
                if usage:
                    prompt_tokens, completion_tokens, reasoning_tokens = _split_usage(
                        usage
                    )
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    if delta.get("content") or delta.get("reasoning_content"):
                        stream_tokens += 1
                        if first_content is None:
                            first_content = time.perf_counter()
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:200]
        sample.error = f"HTTP {exc.code}: {body}"
        return sample
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        sample.error = f"{type(exc).__name__}: {exc}"
        return sample

    if first_event is None:
        sample.error = "stream opened but emitted no data frames"
        return sample

    end = time.perf_counter()
    # usage.completion_tokens on this backend covers reasoning + visible text;
    # the delta count is only a fallback for servers that omit usage.
    completion_tokens = completion_tokens or max(stream_tokens, 1)

    # Prefill ends when the first generated token reaches the client. A stream
    # that never carries content (refusal, empty completion) degrades to the
    # first frame so the numbers stay reported rather than crash the run.
    t_first = first_content if first_content is not None else first_event
    sample.wall_s = end - started
    sample.ttft_s = max(t_first - started, 0.0)
    sample.prefill_s = sample.ttft_s
    sample.decode_s = max(end - t_first, 1e-6)
    sample.prompt_tokens = prompt_tokens
    sample.completion_tokens = completion_tokens
    sample.reasoning_tokens = reasoning_tokens
    if sample.prefill_s > 0 and prompt_tokens:
        sample.prefill_tok_s = prompt_tokens / sample.prefill_s
    # Decode rate excludes the prefill; one token is consumed by the first
    # event we timestamped, so the remainder is pure decode.
    decode_tokens = max(completion_tokens - 1, 0)
    sample.decode_tok_s = decode_tokens / sample.decode_s if decode_tokens else 0.0
    if sample.wall_s > 0:
        sample.total_tok_s = (prompt_tokens + completion_tokens) / sample.wall_s
    sample.stream_frames = frames
    return sample


def _mean(values: list[float]) -> float:
    return statistics.fmean(values) if values else 0.0


def aggregate(samples: list[Sample]) -> list[dict[str, object]]:
    """Average samples per (workload, prompt size) cell, ignoring failures."""
    keys = sorted({(s.workload, s.size) for s in samples})
    rows: list[dict[str, object]] = []
    for workload, size in keys:
        cell = [s for s in samples if s.workload == workload and s.size == size]
        ok = [s for s in cell if not s.error]
        row: dict[str, object] = {
            "workload": workload,
            "prompt_tokens_approx": size,
            "attempts": len(cell),
            "failures": len(cell) - len(ok),
        }
        if ok:
            row["prompt_tokens"] = int(_mean([s.prompt_tokens for s in ok]))
            row["ttft_s"] = _mean([s.ttft_s or 0.0 for s in ok])
            row["prefill_tok_s"] = _mean([s.prefill_tok_s for s in ok])
            row["decode_tok_s"] = _mean([s.decode_tok_s for s in ok])
            row["total_tok_s"] = _mean([s.total_tok_s for s in ok])
            row["completion_tokens"] = int(_mean([s.completion_tokens for s in ok]))
            row["reasoning_tokens"] = int(_mean([s.reasoning_tokens for s in ok]))
            # Frames < tokens: the backend coalesces multiple tokens per SSE
            # frame, so a frame is not usable as a token substitute. Kept as a
            # sanity check on that ratio across builds.
            row["stream_frames"] = int(_mean([s.stream_frames for s in ok]))
        rows.append(row)
    return rows


def render_table(rows: list[dict[str, object]]) -> str:
    """Render the summary as a fixed-width table."""
    header = (
        f"{'workload':<10} {'~prompt':>8} {'prompt':>7} {'TTFT s':>8} "
        f"{'prefill t/s':>12} {'decode t/s':>11} {'total t/s':>10} {'fail':>5}"
    )
    lines = [header, "-" * len(header)]
    for row in rows:
        if "ttft_s" in row:
            lines.append(
                f"{row['workload']:<10} {row['prompt_tokens_approx']:>8} "
                f"{row['prompt_tokens']:>7} {float(row['ttft_s']):>8.3f} "
                f"{float(row['prefill_tok_s']):>12.1f} "
                f"{float(row['decode_tok_s']):>11.1f} "
                f"{float(row['total_tok_s']):>10.1f} {row['failures']:>5}"
            )
        else:
            lines.append(
                f"{row['workload']:<10} {row['prompt_tokens_approx']:>8} "
                f"{'-':>7} {'-':>8} {'-':>12} {'-':>11} {'-':>10} "
                f"{row['failures']:>5}"
            )
    return "\n".join(lines)


def render_markdown(rows: list[dict[str, object]], meta: dict[str, object]) -> str:
    """Render results as a markdown table suitable for docs/PRs."""
    out = [
        "### Inference benchmark",
        "",
        f"- endpoint: `{meta['base_url']}` (model `{meta['model']}`)",
        f"- backend: `{meta['backend']}`",
        f"- date: {meta['date']}",
        f"- cache: {meta['cache']}",
        "",
        "| workload | ~prompt | prompt tok | TTFT (s) | prefill tok/s | decode tok/s | total tok/s |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in rows:
        if "ttft_s" in row:
            out.append(
                f"| {row['workload']} | {row['prompt_tokens_approx']} | "
                f"{row['prompt_tokens']} | {float(row['ttft_s']):.3f} | "
                f"{float(row['prefill_tok_s']):.1f} | "
                f"{float(row['decode_tok_s']):.1f} | "
                f"{float(row['total_tok_s']):.1f} |"
            )
        else:
            out.append(
                f"| {row['workload']} | {row['prompt_tokens_approx']} | "
                "| - | - | - | - |"
            )
    return "\n".join(out)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Benchmark a local Sunnyvale inference endpoint.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="OpenAI base URL")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="model id")
    parser.add_argument("--api-key", default=DEFAULT_API_KEY, help="API key")
    parser.add_argument(
        "--sizes",
        default=",".join(str(s) for s in DEFAULT_SIZES),
        help="comma-separated target prompt token sizes",
    )
    parser.add_argument(
        "--workloads",
        default="chat,coding,reasoning",
        help="comma-separated workloads to run",
    )
    parser.add_argument("--reps", type=int, default=DEFAULT_REPS, help="repetitions per cell")
    parser.add_argument("--max-tokens", type=int, default=256, help="completion cap")
    parser.add_argument(
        "--warmup",
        type=int,
        default=1,
        help="warmup requests before measuring (0 disables)",
    )
    parser.add_argument(
        "--defeat-cache",
        action="store_true",
        help="prepend a unique nonce so the prefix cache cannot absorb repeats",
    )
    parser.add_argument(
        "--request-timeout", type=float, default=300.0, help="per-request timeout (s)"
    )
    parser.add_argument("--health-timeout", type=float, default=10.0, help="probe timeout (s)")
    parser.add_argument("--json", metavar="PATH", help="write raw sample JSON to PATH")
    parser.add_argument("--markdown", metavar="PATH", help="write a markdown table to PATH")
    parser.add_argument(
        "--min-prefill-tok-s", type=float, help="fail if prefill throughput is lower"
    )
    parser.add_argument(
        "--min-decode-tok-s", type=float, help="fail if decode throughput is lower"
    )
    parser.add_argument(
        "--max-ttft-s", type=float, help="fail if TTFT is higher"
    )
    return parser.parse_args(argv)


def probe(args: argparse.Namespace) -> tuple[bool, str]:
    """Check the endpoint answers before spending time on measurements."""
    url = f"{args.base_url.rstrip('/')}/models"
    req = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {args.api_key}"}
    )
    try:
        with urllib.request.urlopen(req, timeout=args.health_timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
            known = [m.get("id") for m in json.loads(body).get("data", [])]
            if args.model not in known:
                return False, f"{url} returned models {known!r}, no {args.model!r}"
        return True, f"endpoint OK ({url})"
    except Exception as exc:  # noqa: BLE001 - operator-facing message
        return False, f"{url} unreachable: {type(exc).__name__}: {exc}"


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    bench = Bench(
        min_prefill_tok_s=args.min_prefill_tok_s,
        min_decode_tok_s=args.min_decode_tok_s,
        max_ttft_s=args.max_ttft_s,
    )

    ok, detail = probe(args)
    if not ok:
        print(f"ERROR: {detail}", file=sys.stderr)
        return 2
    print(detail)

    sizes = [int(x) for x in str(args.sizes).split(",") if x.strip()]
    workloads = [x.strip() for x in str(args.workloads).split(",") if x.strip()]

    # Warm up routing/allocator state before measuring. The warmup samples are
    # deliberately kept out of `bench.samples` so they cannot inflate the mean.
    warmups = max(int(args.warmup), 0)
    for index in range(warmups):
        workload = workloads[index % len(workloads)]
        size = max(sizes)
        warm = measure_streaming(args, workload, size, -1 - index, "")
        state = f"FAILED: {warm.error}" if warm.error else (
            f"ttft={warm.ttft_s:.3f}s decode={warm.decode_tok_s:.1f} t/s"
        )
        print(f"[warmup {index + 1}/{warmups}] {workload} ~{size}tok: {state}", flush=True)

    total = len(workloads) * len(sizes) * max(args.reps, 1)
    done = 0

    for workload in workloads:
        for size in sizes:
            for rep in range(max(args.reps, 1)):
                nonce = f"{int(time.time())}-{rep}" if args.defeat_cache else ""
                sample = measure_streaming(args, workload, size, rep, nonce)
                done += 1
                bench.samples.append(sample)
                state = "ERR" if sample.error else "ok"
                extra = f" -> {sample.error}" if sample.error else ""
                print(
                    f"[{done}/{total}] {workload} ~{size}tok rep{rep}: {state} "
                    f"ttft={sample.ttft_s if sample.ttft_s is not None else -1:.3f}s "
                    f"prefill={sample.prefill_tok_s:.1f} "
                    f"decode={sample.decode_tok_s:.1f} t/s{extra}",
                    flush=True,
                )

    rows = aggregate(bench.samples)
    print()
    print(render_table(rows))
    failed = bench.failures
    print()
    if failed:
        print("GATE FAILURES:")
        for item in failed:
            print(f"  - {item}")
    else:
        print("gates: PASS (no thresholds set or all satisfied)")

    meta = {
        "base_url": args.base_url,
        "model": args.model,
        "backend": os.environ.get("LLM_BACKEND", "seppia"),
        "date": time.strftime("%Y-%m-%d %H:%M:%S %Z"),
        "cache": "defeated (unique nonce per rep)" if args.defeat_cache else "shared prefix",
    }
    if args.markdown:
        with open(args.markdown, "w", encoding="utf-8") as fh:
            fh.write(render_markdown(rows, meta) + "\n")
        print(f"wrote {args.markdown}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(
                {"meta": meta, "rows": rows, "samples": [s.__dict__ for s in bench.samples]},
                fh,
                indent=2,
            )
        print(f"wrote {args.json}")

    errors = [s for s in bench.samples if s.error]
    if errors:
        print(f"warning: {len(errors)}/{len(bench.samples)} requests failed", file=sys.stderr)
        return 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())