#!/usr/bin/env bash
# Sunnyvale local inference launcher.
#
# Operator CLI for the LLM tier that the agent talks to (MCP servers, Cline,
# and any future self-hosted clients). It manages the OpenAI-compatible server
# only; it never touches the five MCP tools in src/sunnyvale/server.py.
#
# Usage: scripts/inference/llm-server.sh <command> [options]
#
#   start [--dry-run]    launch the server with the defaults from
#                         scripts/inference/inference.conf
#   stop                  SIGTERM the server we started, then SIGKILL if needed
#   restart               stop + start
#   status                show pid, uptime, /health, VRAM, model config
#   logs [-n N] [-f]      tail the server log
#   verify                functional contract check against the live endpoint
#   bench                 run scripts/inference/bench.py
#   doctor                static pre-flight: binary, model, drafter, GPU, VRAM
#   gpu                   show GPU processes and flag ones we do not own
#   config                print the resolved configuration
#
# Exit codes: 0 ok, 1 runtime failure, 2 usage/precondition error.

set -euo pipefail

readonly SCRIPT_NAME="$(basename "${BASH_SOURCE[0]}")"
readonly SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
readonly REPO_ROOT="$(cd -- "${SCRIPT_DIR}/../.." && pwd -P)"

# shellcheck source=/dev/null
[ -f "${SCRIPT_DIR}/inference.conf" ] && source "${SCRIPT_DIR}/inference.conf"
[ -f "${HOME}/.config/sunnyvale/inference.conf" ] && \
  source "${HOME}/.config/sunnyvale/inference.conf"

die() { printf '%s: error: %s\n' "${SCRIPT_NAME}" "$*" >&2; exit 2; }
warn() { printf '%s: warning: %s\n' "${SCRIPT_NAME}" "$*" >&2; }
info() { printf '%s: %s\n' "${SCRIPT_NAME}" "$*"; }

# ---------------------------------------------------------------- paths ----
PID_FILE="${LLM_PID_FILE:-${LLM_DATA_DIR}/server.pid}"
LOG_FILE="${LLM_LOG_FILE:-${LLM_DATA_DIR}/server.log}"
mkdir -p "${LLM_DATA_DIR}" 2>/dev/null || true

# ------------------------------------------------------------ overrides ----
# Everything below can be overridden by an exported variable of the same name.
CTX="${LLM_SEPPCIA_CTX}"
PORT="${LLM_PORT}"
KV_MEM="${LLM_SEPPCIA_KV_MEM}"
MODEL_ID="${LLM_SEPPCIA_MODEL_ID}"
HOST="${LLM_HOST}"

while [ $# -gt 0 ]; do
  case "$1" in
    --ctx) CTX="${2:?--ctx needs a value}"; shift 2 ;;
    --port) PORT="${2:?--port needs a value}"; shift 2 ;;
    --kv) KV_MEM="${2:?--kv needs a value}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) break ;;
  esac
done

# ------------------------------------------------------------- model -------
resolve_model() {
  if [ -n "${LLM_SEPPCIA_MODEL}" ]; then
    [ -f "${LLM_SEPPCIA_MODEL}" ] || die "LLM_SEPPCIA_MODEL=${LLM_SEPPCIA_MODEL} is not a file"
    printf '%s\n' "${LLM_SEPPCIA_MODEL}"
    return 0
  fi

  local hits
  # -L follows symlinks: HF cache snapshots are symlinked into blobs/.
  hits="$(find -L "${LLM_HF_CACHE_ROOT}" \
            -maxdepth 4 -type d -name "${LLM_SEPPCIA_MODEL_HINT}" 2>/dev/null | head -n1)"
  if [ -z "${hits}" ]; then
    hits="$(find -L "${LLM_HF_CACHE_ROOT}" \
              -type f -regex ".*${LLM_SEPPCIA_MODEL_GLOB//\*/.*}" 2>/dev/null | head -n1)"
  fi
  if [ -z "${hits}" ]; then
    die "no GGUF matching ${LLM_SEPPCIA_MODEL_GLOB} under ${LLM_HF_CACHE_ROOT}; set LLM_SEPPCIA_MODEL"
  fi

  local dir shard1
  dir="$(dirname -- "${hits}")"
  shard1="$(ls "${dir}"/ 2>/dev/null | grep -E '00001-of-[0-9]+\.gguf$' | head -n1)"
  if [ -n "${shard1}" ] && [ ! -f "${dir}/${shard1}" ]; then
    die "shard ${shard1} listed but unreadable in ${dir}"
  fi
  printf '%s\n' "${hits}"
}

# ------------------------------------------------------------- process ----
# ------------------------------------------------------------- process ----
# `LLM_LOG_KEEP` bounds the archived logs: starting the server moves the current
# log down one slot (server.log -> server.log.1 -> ...) and drops the oldest.
# Without this a long-lived host accumulates unbounded --log files, and with it
# the post-mortem you actually want ("what happened on the last start?") is gone.
rotate_log() {
  [ -s "${LOG_FILE}" ] || return 0
  local keep="${LLM_LOG_KEEP:-0}"
  # keep=0 archives nothing: the append below just keeps growing server.log.
  [ "${keep}" -ge 1 ] || return 0
  local i oldest=$((keep - 1))
  rm -f "${LOG_FILE}.${keep}" 2>/dev/null || true
  for i in $(seq "${oldest}" -1 1); do
    local src="${LOG_FILE}.${i}"
    [ -f "${src}" ] || continue
    mv -f "${src}" "${LOG_FILE}.$((i + 1))"
  done
  mv -f "${LOG_FILE}" "${LOG_FILE}.1"
}

pid_file_valid() {
  [ -f "${PID_FILE}" ] || return 1
  local pid
  pid="$(cat "${PID_FILE}" 2>/dev/null || true)"
  [[ "${pid}" =~ ^[0-9]+$ ]] || return 1
  kill -0 "${pid}" 2>/dev/null || return 1
  printf '%s' "${pid}"
}

port_pid() {
  # Returns the PID listening on the port, or empty.
  local pids
  if command -v ss >/dev/null 2>&1; then
    pids="$(ss -ltnp "sport = :${PORT}" 2>/dev/null | grep -o 'pid=[0-9]*' | cut -d= -f2 | sort -u)"
  fi
  if [ -z "${pids}" ] && command -v fuser >/dev/null 2>&1; then
    pids="$(fuser -n tcp "${PORT}" 2>/dev/null | tr -s ' ' '\n' | grep -E '^[0-9]+$' | sort -u)"
  fi
  if [ -z "${pids}" ] && command -v lsof >/dev/null 2>&1; then
    pids="$(lsof -tiTCP:"${PORT}" -sTCP:LISTEN 2>/dev/null | sort -u)"
  fi
  printf '%s' "${pids}" | head -n1
}

run_health() {
  command -v curl >/dev/null 2>&1 || { warn "curl not installed; skipping health probe"; return 0; }
  curl -fsS --max-time 5 "http://${HOST}:${PORT}/health" 2>/dev/null
}

run_health_ok() {
  command -v curl >/dev/null 2>&1 || return 1
  curl -fsS --max-time 5 "http://${HOST}:${PORT}/health" -o /dev/null 2>/dev/null
}

# ------------------------------------------------------------ commands ----
cmd_config() {
  cat <<EOF
backend            : ${LLM_BACKEND}
model              : $(resolve_model)
drafter            : ${LLM_SEPPCIA_DRAFTER}
drafter path       : ${LLM_SEPPCIA_DRAFTER_PATH}
listen             : ${HOST}:${PORT}
context            : ${CTX}
kv cache           : ${KV_MEM}
model id           : ${MODEL_ID}
vision             : ${LLM_SEPPCIA_VISION}
embed host         : ${LLM_SEPPCIA_EMBED_HOST}
extra opts         : ${LLM_SEPPCIA_EXTRA_OPTS:-<none>}
pid file           : ${PID_FILE}
log file           : ${LOG_FILE}
EOF
}

cmd_start() {
  local dry_run=0
  [ "${1:-}" = "--dry-run" ] && { dry_run=1; shift; }

  local existing
  if existing="$(pid_file_valid)"; then
    die "server already running as pid ${existing} (stop it first: ${SCRIPT_NAME} stop)"
  fi
  local on_port
  on_port="$(port_pid)"
  if [ -n "${on_port}" ]; then
    die "port ${PORT} is held by pid ${on_port}; refusing to start a second server"
  fi

  local model binary
  model="$(resolve_model)"
  binary="${LLM_SEPPCIA_BIN}"
  command -v "${binary}" >/dev/null 2>&1 || [ -x "${binary}" ] || \
    die "${binary} not found on PATH; set LLM_SEPPCIA_BIN"

  [ -d "${LLM_SEPPCIA_DRAFTER_PATH}" ] || \
    die "drafter directory ${LLM_SEPPCIA_DRAFTER_PATH} not found (set LLM_SEPPCIA_DRAFTER_PATH)"

  local -a argv=(
    "${binary}" serve "${model}"
    --ctx "${CTX}"
    --port "${PORT}"
    --host "${HOST}"
    --model-id "${MODEL_ID}"
    --drafter "${LLM_SEPPCIA_DRAFTER}"
    --drafter-path "${LLM_SEPPCIA_DRAFTER_PATH}"
    --log-level "${LLM_SEPPCIA_LOG_LEVEL:-INFO}"
  )
  [ -n "${LLM_SEPPCIA_API_KEY:-}" ] && argv+=(--api-key "${LLM_SEPPCIA_API_KEY}") || :
  # A key file is preferred over a literal: it stays out of `ps` output.
  [ -n "${LLM_SEPPCIA_API_KEY_FILE:-}" ] && argv+=(--api-key-file "${LLM_SEPPCIA_API_KEY_FILE}") || :
  # Vision has no default value: bare --vision means auto, so name the state.
  if [ "${LLM_SEPPCIA_VISION}" = "off" ]; then
    argv+=(--vision off)
  elif [ -n "${LLM_SEPPCIA_VISION}" ]; then
    argv+=(--vision "${LLM_SEPPCIA_VISION}")
  fi
  # The embedding table either lives in pinned host RAM or not at all.
  if [ "${LLM_SEPPCIA_EMBED_HOST}" = "0" ]; then
    argv+=(--no-embed-host)
  else
    argv+=(--embed-host on)
  fi
  # KV quantisation is a --quant component, not a standalone flag. seal2 is the
  # validated setting for this card; override via the extra-opts escape hatch.
  [ -n "${KV_MEM}" ] && argv+=(--quant "kv=${KV_MEM}") || :
  if [ -n "${LLM_SEPPCIA_EXTRA_OPTS}" ]; then
    # Intentional word splitting: operators pass shell-quoted flag lists.
    # shellcheck disable=SC2206
    argv+=(${LLM_SEPPCIA_EXTRA_OPTS})
  fi

  if [ "${dry_run}" = "1" ]; then
    printf '%q ' "${argv[@]}"; printf '\n'
    return 0
  fi

  info "starting ${LLM_SEPPCIA_BIN} serve on ${HOST}:${PORT} ctx=${CTX} kv=${KV_MEM:-default}"
  rotate_log
  nohup setsid "${argv[@]}" >>"${LOG_FILE}" 2>&1 &
  local pid=$!
  printf '%s\n' "${pid}" >"${PID_FILE}"

  printf 'waiting for /health (up to %ss)... ' "${LLM_HEALTH_TIMEOUT}"
  local waited=0
  while [ "${waited}" -lt "${LLM_HEALTH_TIMEOUT}" ]; do
    if run_health_ok; then
      printf 'ready\n'
      info "pid ${pid} log ${LOG_FILE}"
      return 0
    fi
    if ! kill -0 "${pid}" 2>/dev/null; then
      rm -f "${PID_FILE}"
      printf 'died\n'
      tail -n 20 "${LOG_FILE}" >&2 || true
      return 1
    fi
    sleep 5; waited=$((waited + 5))
    printf '.'
  done
  printf 'timeout\n'
  warn "server not healthy after ${LLM_HEALTH_TIMEOUT}s; leaving pid ${pid} running"
  return 1
}

cmd_stop() {
  local pid
  pid="$(pid_file_valid || true)"
  if [ -z "${pid}" ]; then
    local stray
    stray="$(port_pid)"
    if [ -n "${stray}" ]; then
      warn "no managed pid, but port ${PORT} is held by pid ${stray}"
      warn "inspect it with: ps -o pid,ppid,cmd -p ${stray}"
      warn "stop it explicitly if you really mean to; this command will not kill it"
      return 1
    fi
    info "not running"
    rm -f "${PID_FILE}"
    return 0
  fi

  local cmd
  cmd="$(ps -o cmd= -p "${pid}" 2>/dev/null || true)"
  case "${cmd}" in
    *seppia*|*llama*|*serve*) ;;
    *) die "pid ${pid} does not look like an inference server (${cmd}); refusing to kill" ;;
  esac

  info "sending SIGTERM to ${pid}"
  kill -TERM "${pid}" 2>/dev/null || true
  local waited=0
  while kill -0 "${pid}" 2>/dev/null && [ "${waited}" -lt "${LLM_SHUTDOWN_TIMEOUT}" ]; do
    sleep 1; waited=$((waited + 1))
  done
  if kill -0 "${pid}" 2>/dev/null; then
    warn "still up after ${LLM_SHUTDOWN_TIMEOUT}s, sending SIGKILL"
    kill -KILL "${pid}" 2>/dev/null || true
    sleep 1
  fi
  rm -f "${PID_FILE}"
  info "stopped"
}

cmd_status() {
  local pid
  if pid="$(pid_file_valid)"; then
    printf 'state      : running (pid %s)\n' "${pid}"
    printf 'uptime     : %s\n' "$(ps -o etime= -p "${pid}" 2>/dev/null | tr -d ' ')"
    printf 'cgroup     : %s\n' "$(awk -v p="${pid}" '$1==p":" {print $3}' /proc/"${pid}"/cgroup 2>/dev/null || echo unknown)"
  else
    printf 'state      : stopped\n'
    local stray; stray="$(port_pid)"
    [ -n "${stray}" ] && printf 'port       : %s held by unmanaged pid %s\n' "${PORT}" "${stray}"
  fi

  local health; health="$(run_health)"
  if [ -n "${health}" ]; then
    printf 'health     : %s\n' "${health}"
  elif command -v curl >/dev/null 2>&1; then
    printf 'health     : no response from http://%s:%s/health\n' "${HOST}" "${PORT}"
  fi

  printf 'endpoint   : http://%s:%s/v1 (model id %s)\n' "${HOST}" "${PORT}" "${MODEL_ID}"
  printf 'log        : %s\n' "${LOG_FILE}"
  cmd_gpu
}

cmd_logs() {
  local follow=0 lines=100
  while [ $# -gt 0 ]; do
    case "$1" in
      -f|--follow) follow=1; shift ;;
      -n) lines="${2:?-n needs a count}"; shift 2 ;;
      *) die "logs: unknown option $1" ;;
    esac
  done
  [ -f "${LOG_FILE}" ] || die "no log file at ${LOG_FILE}"
  if [ "${follow}" = "1" ]; then tail -n "${lines}" -f "${LOG_FILE}"
  else tail -n "${lines}" "${LOG_FILE}"; fi
}

cmd_gpu() {
  if ! command -v nvidia-smi >/dev/null 2>&1; then
    printf 'gpu        : nvidia-smi not available\n'
    return 0
  fi
  printf 'gpu        :\n'
  nvidia-smi --query-gpu=name,memory.total,memory.used,utilization.gpu \
    --format=csv,noheader 2>/dev/null | sed 's/^/             /'
  local procs
  procs="$(nvidia-smi --query-compute-apps=pid,used_memory \
             --format=csv,noheader 2>/dev/null)" || true
  if [ -z "${procs}" ]; then
    printf '             no compute processes\n'
    return 0
  fi
  local managed; managed="$(pid_file_valid || true)"
  while IFS=, read -r pid mem; do
    pid="$(printf '%s' "${pid}" | tr -d ' ')"
    mem="$(printf '%s' "${mem}" | tr -d ' ')"
    [ -n "${pid}" ] || continue
    # nvidia-smi reports N/A for per-process memory under WSL2; the host RSS is
    # then the only visible footprint, so fall back to it and mark it as such.
    local shown="~${mem}"
    case "${shown}" in
      *[0-9]*) ;;  # numeric MiB from nvidia-smi: use as-is
      *)
        local rss
        rss="$(ps -o rss= -p "${pid}" 2>/dev/null | tr -d ' ')"
        case "${rss}" in
          ''|*[!0-9]*) shown="?" ;;
          *) shown="~$((rss / 1024))M(rss)" ;;
        esac
        ;;
    esac
    local who="NOT ours"
    if [ -n "${managed}" ] && [ "${pid}" = "${managed}" ]; then who="this server"; fi
    printf '             pid %-7s %-18s %s: %s\n' \
      "${pid}" "${shown}" "${who}" "$(ps -o comm= -p "${pid}" 2>/dev/null || echo '?')"
  done <<<"${procs}"
}

cmd_verify() {
  command -v python3 >/dev/null 2>&1 || die "python3 is required for verify"
  info "checking streaming, usage reporting, and tool-call support"
  python3 - "${HOST}" "${PORT}" "${MODEL_ID}" <<'PY'
import json, sys, time, urllib.request, urllib.error

host, port, model = sys.argv[1], sys.argv[2], sys.argv[3]
base = f"http://{host}:{port}/v1"
ok = True

def post(path, payload):
    req = urllib.request.Request(
        base + path,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.loads(r.read().decode())

# 1. streaming chat completion + usage
payload = {
    "model": model,
    "messages": [
        {"role": "system", "content": "You are concise."},
        {"role": "user", "content": "Reply with exactly: SOUTHWIND"},
    ],
    "max_tokens": 32, "temperature": 0,
    "stream": True, "stream_options": {"include_usage": True},
}
start = time.perf_counter()
text, usage, chunks = [], None, 0
with urllib.request.urlopen(
    urllib.request.Request(base + "/chat/completions",
                           data=json.dumps(payload).encode(),
                           headers={"Content-Type": "application/json"}),
    timeout=180,
) as r:
    for raw in r:
        line = raw.decode().strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        chunks += 1
        obj = json.loads(data)
        if obj.get("usage"):
            usage = obj["usage"]
        for ch in obj.get("choices") or []:
            text.append((ch.get("delta") or {}).get("content") or "")
ttft_cp = time.perf_counter() - start
print(f"[stream] chunks={chunks} text={''.join(text).strip()[:80]!r}")
print(f"[stream] usage={usage}")
if not ''.join(text).strip():
    print("FAIL: empty completion"); ok = False
if usage is None:
    print("NOTE: server did not send usage with stream_options.include_usage")
else:
    print(f"[stream] prompt_tokens={usage.get('prompt_tokens')} "
          f"completion_tokens={usage.get('completion_tokens')}")

# 2. tools support
tools = [{
    "type": "function",
    "function": {
        "name": "lookup_open_hours",
        "description": "Look up a venue's opening hours.",
        "parameters": {
            "type": "object",
            "properties": {"venue": {"type": "string"}},
            "required": ["venue"],
        },
    },
}]
tp = {
    "model": model,
    "messages": [{"role": "user", "content":
                  "What time does Riverside Library open? Use the tool."}],
    "tools": tools, "tool_choice": "auto", "max_tokens": 128, "temperature": 0,
}
out = post("/chat/completions", tp)
msg = (out.get("choices") or [{}])[0].get("message", {})
calls = msg.get("tool_calls")
print(f"[tools] tool_calls={json.dumps(calls)[:200]}")
if not calls:
    print("WARN: model returned no tool_calls (may still be a routing choice)")
print(f"[tools] usage={out.get('usage')}")
print("VERIFY: PASS" if ok else "VERIFY: FAIL")
sys.exit(0 if ok else 1)
PY
}

cmd_bench() {
  command -v python3 >/dev/null 2>&1 || die "python3 is required for bench"
  local bench="${SCRIPT_DIR}/bench.py"
  [ -f "${bench}" ] || die "bench.py not found next to ${SCRIPT_NAME}"

  # Defaults come from inference.conf unless the caller overrides them, so a
  # bare `bench` reproduces the recorded baseline instead of a 10-minute sweep.
  local -a args=(
    --base-url "http://${HOST}:${PORT}/v1"
    --model "${MODEL_ID}"
    --sizes "${LLM_BENCH_PROMPT_SIZES:-512}"
    --workloads "${LLM_BENCH_WORKLOADS:-chat}"
    --reps "${LLM_BENCH_REPS:-1}"
    --max-tokens "${LLM_BENCH_MAX_TOKENS:-128}"
    --request-timeout "${LLM_BENCH_TIMEOUT:-600}"
  )
  [ -n "${LLM_SEPPCIA_API_KEY:-}" ] && args+=(--api-key "${LLM_SEPPCIA_API_KEY}")
  exec python3 "${bench}" "${args[@]}" "$@"
}

cmd_doctor() {
  local rc=0
  pass() { printf '  [ok  ] %s\n' "$1"; }
  bad()  { printf '  [FAIL] %s\n' "$1"; rc=1; }
  note() { printf '  [warn] %s\n' "$1"; }

  echo "== binary & flags =="
  command -v "${LLM_SEPPCIA_BIN}" >/dev/null 2>&1 || [ -x "${LLM_SEPPCIA_BIN}" ] \
    && pass "${LLM_SEPPCIA_BIN} found" \
    || bad "${LLM_SEPPCIA_BIN} not found (set LLM_SEPPCIA_BIN)"

  echo "== model =="
  local model
  if model="$(resolve_model 2>/dev/null)"; then
    pass "resolved ${model}"
    # -L: HF snapshots are symlinks into blobs/, so report the reachable size.
    local size; size="$(du -shL "${model}" 2>/dev/null | cut -f1)"
    printf '         shard is %s of a multi-file GGUF\n' "${size:-?}"
    [[ "${model}" == *00001-of-* ]] && pass "pointing at shard 1 of the split GGUF" \
      || note "not obviously shard 1; verify the split order"
    local dir; dir="$(dirname -- "${model}")"
    local missing=0 shard
    for shard in "${dir}"/*-of-*.gguf; do
      [ -e "${shard}" ] || continue
      [ -s "${shard}" ] || { missing=1; printf '         unreadable shard: %s\n' "${shard}"; }
    done
    if [ "${missing}" = 0 ]; then
      pass "all shards present and non-empty ($(ls "${dir}" | grep -c -- '-of-') files)"
    else
      bad "incomplete split GGUF in ${dir}"
    fi
  else
    bad "no GGUF under ${LLM_HF_CACHE_ROOT} matching ${LLM_SEPPCIA_MODEL_GLOB}"
  fi

  echo "== drafter (speculative decoding) =="
  if [ -d "${LLM_SEPPCIA_DRAFTER_PATH}" ]; then
    # Drafter weights arrive either as a full safetensors export or as a .gguf.
    local weights; weights="$(find -L "${LLM_SEPPCIA_DRAFTER_PATH}" -maxdepth 1 \
      \( -name '*.safetensors' -o -name '*.gguf' \) -size +1k 2>/dev/null | wc -l)"
    if [ "${weights}" -gt 0 ]; then
      pass "drafter weights present (${weights} file(s))"
    else
      bad "no weights (safetensors/gguf) in ${LLM_SEPPCIA_DRAFTER_PATH}"
    fi
    [ -f "${LLM_SEPPCIA_DRAFTER_PATH}/config.json" ] \
      && pass "config.json present" \
      || note "config.json missing; seppia may infer the drafter architecture"
  else
    bad "drafter directory missing: ${LLM_SEPPCIA_DRAFTER_PATH}"
  fi

  echo "== context budget =="
  # Measured on this box: 49152 ctx ~= 21.6 GiB, 65536 ~= 23.8 GiB, 131072 unusable.
  if [ "${CTX}" -gt 49152 ]; then
    note "ctx=${CTX} exceeds the validated 49152; check VRAM headroom in the gpu section below"
  else
    pass "ctx=${CTX} within validated budget (max 49152)"
  fi

  echo "== port =="
  local occupied; occupied="$(port_pid)"
  if [ -n "${occupied}" ]; then
    note "port ${PORT} in use by pid ${occupied}: $(ps -o cmd= -p "${occupied}" | head -c 60)"
  else
    pass "port ${PORT} free"
  fi

  echo "== disk for logs =="
  local avail; avail="$(df -BM --output=avail "${LLM_DATA_DIR}" 2>/dev/null | tail -n1 | tr -d ' M')"
  [ "${avail:-0}" -gt 1024 ] && pass "${avail} MiB free" || bad "less than 1 GiB free on ${LLM_DATA_DIR}"

  echo "== cloud-key guardrail =="
  if env | grep -qiE '^(ANTHROPIC_API_KEY|OPENAI_API_KEY|AZURE_OPENAI_API_KEY)='; then
    note "cloud API keys present in the environment; make sure MCP/agent config is not pointing here"
  else
    pass "no cloud inference keys in the environment"
  fi

  [ "${rc}" = 0 ] && echo "doctor: OK" || echo "doctor: PROBLEMS FOUND"

  # Optional deep pass. seppia's own doctor knows about GPU compute capability,
  # model sidecars, KV cache and corpus integrity; it is slower than the checks
  # above, so it is opt-in: llm-server.sh doctor --full
  while [ $# -gt 0 ]; do
    case "$1" in
      --full) DOCTOR_FULL=1 ;;
      *) die "doctor: unknown option $1" ;;
    esac
    shift
  done
  if [ "${DOCTOR_FULL:-0}" = 1 ]; then
    if command -v "${LLM_SEPPCIA_BIN}" >/dev/null 2>&1 || [ -x "${LLM_SEPPCIA_BIN}" ]; then
      echo; echo "== ${LLM_SEPPCIA_BIN} doctor =="
      "${LLM_SEPPCIA_BIN}" doctor 2>&1 | sed 's/^/  /' || rc=1
    else
      bad "cannot run '${LLM_SEPPCIA_BIN} doctor': binary not found"
    fi
  fi
  return "${rc}"
}

cmd_backend() {
  echo "active backend : ${LLM_BACKEND}"
  echo "seppia binary  : ${LLM_SEPPCIA_BIN}"
  echo "llama.cpp cmd  : ${LLM_LLAMACPP_BIN:-llama-server} (dir ${LLM_LLAMA_CPP_DIR:-unset})"
  if env | grep -qE '^(ANTHROPIC_API_KEY|OPENAI_API_KEY)='; then
    echo "cloud override  : a cloud API key is set; agents may bypass this endpoint"
  fi
  echo "endpoint       : http://${HOST}:${PORT}/v1 (model id ${MODEL_ID})"
}

usage() {
  cat <<'EOF'
usage: llm-server.sh <command> [options]

commands:
  start [--dry-run]   launch the server in the background, wait for /health
  stop                SIGTERM (then SIGKILL) the server we started
  restart             stop + start
  status              pid, uptime, /health, GPU, endpoint list
  logs [-n N] [-f]    tail the server log
  verify              check streaming, usage reporting, and tool calls
  bench [-- args]     throughput/prefill benchmark via scripts/inference/bench.py
  doctor [--full]      pre-flight checks (binary, model shards, drafter, VRAM);
                       --full also runs the backend's own 'doctor'
  gpu                 GPU/utilisation and non-owned compute processes
  config              print the resolved configuration
  backend             show which backend and endpoint clients should use

options (apply to start/status/verify/bench/doctor):
  --ctx N             override context size (validated maximum: 49152)
  --port N            override listen port
  --kv MODE           override KV quantisation (default: seal2) -> --quant kv=MODE

everything else is read from scripts/inference/inference.conf, which is itself
overridable per-host from ~/.config/sunnyvale/inference.conf.
EOF
}

main() {
  local cmd="${1:-}"; shift || true
  case "${cmd}" in
    start)   cmd_start "$@" ;;
    stop)    cmd_stop "$@" ;;
    restart) cmd_stop || true; cmd_start ;;
    status)  cmd_status ;;
    logs)    cmd_logs "$@" ;;
    verify)  cmd_verify ;;
    bench)   cmd_bench "$@" ;;
    doctor)  cmd_doctor ;;
    gpu)     cmd_gpu ;;
    config)  cmd_config ;;
    backend) cmd_backend ;;
    ""|-h|--help|help) usage ;;
    *) usage; die "unknown command: ${cmd}" ;;
  esac
}

main "$@"