#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UV_BIN="${UV_BIN:-$HOME/.local/bin/uv}"
if ! command -v "$UV_BIN" >/dev/null 2>&1; then
  UV_BIN="$(command -v uv || true)"
fi

DATA_DIR="$REPO_ROOT/data"
LOG_DIR="$DATA_DIR/logs"
PID_DIR="$DATA_DIR/pids"
mkdir -p "$LOG_DIR" "$PID_DIR"

SEARX_PID_FILE="$PID_DIR/searxng.pid"
SERVER_PID_FILE="$PID_DIR/sunnyvale.pid"
SEARX_LOG="$LOG_DIR/searxng.log"
SERVER_LOG="$LOG_DIR/sunnyvale.log"

has_docker() {
  command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1
}

is_running() {
  local pid_file="$1"
  if [ -f "$pid_file" ]; then
    local pid
    pid="$(cat "$pid_file")"
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
      return 0
    fi
  fi
  return 1
}

cmd_install() {
  echo "[sunnyvale] Installing Python dependencies..."
  "$UV_BIN" sync --directory "$REPO_ROOT" --python 3.12 --extra dev
  echo "[sunnyvale] Installing Playwright Chromium browser..."
  "$UV_BIN" run --directory "$REPO_ROOT" playwright install chromium
  if ! ldconfig -p 2>/dev/null | grep -q "libasound.so.2"; then
    echo "[sunnyvale] Fetching user-space libasound.so.2 into data/libs (no sudo required)..."
    mkdir -p "$DATA_DIR/libs"
    (cd "$DATA_DIR/libs" && apt-get download libasound2t64 && dpkg-deb -x libasound2t64*.deb . && rm -f libasound2t64*.deb) || true
  fi
  if ! has_docker; then
    echo "[sunnyvale] Docker not detected; installing local SearXNG runtime..."
    bash "$REPO_ROOT/scripts/install_searxng_local.sh"
  fi
  echo "[sunnyvale] Installation complete."
}

start_searxng() {
  if has_docker; then
    echo "[sunnyvale] Starting SearXNG via Docker Compose..."
    (cd "$REPO_ROOT" && docker compose up -d searxng)
    return
  fi

  if is_running "$SEARX_PID_FILE"; then
    echo "[sunnyvale] Local SearXNG already running (PID $(cat "$SEARX_PID_FILE"))."
    return
  fi

  local searx_py="$DATA_DIR/searxng-env/bin/python"
  if [ ! -x "$searx_py" ]; then
    bash "$REPO_ROOT/scripts/install_searxng_local.sh"
  fi

  echo "[sunnyvale] Starting local SearXNG on http://127.0.0.1:8888..."
  SEARXNG_SETTINGS_PATH="$REPO_ROOT/config/searxng/settings.yml" \
    nohup "$searx_py" -m searx.webapp >"$SEARX_LOG" 2>&1 &
  echo $! >"$SEARX_PID_FILE"
  sleep 2
}

start_server() {
  if is_running "$SERVER_PID_FILE"; then
    echo "[sunnyvale] Sunnyvale MCP server already running (PID $(cat "$SERVER_PID_FILE"))."
    return
  fi
  echo "[sunnyvale] Starting Sunnyvale MCP server on http://127.0.0.1:9000/mcp..."
  (
    cd "$REPO_ROOT"
    nohup "$REPO_ROOT/.venv/bin/sunnyvale" >"$SERVER_LOG" 2>&1 &
    echo $! >"$SERVER_PID_FILE"
  )
  sleep 2
}

cmd_start() {
  start_searxng
  start_server
  cmd_health || true
}

stop_pid() {
  local name="$1"
  local pid_file="$2"
  if is_running "$pid_file"; then
    local pid
    pid="$(cat "$pid_file")"
    echo "[sunnyvale] Stopping $name (PID $pid)..."
    kill "$pid" 2>/dev/null || true
    for _ in 1 2 3 4 5; do
      if ! kill -0 "$pid" 2>/dev/null; then
        break
      fi
      sleep 0.5
    done
    kill -9 "$pid" 2>/dev/null || true
    rm -f "$pid_file"
  else
    rm -f "$pid_file"
    echo "[sunnyvale] $name is not running."
  fi
}

cmd_stop() {
  stop_pid "Sunnyvale MCP server" "$SERVER_PID_FILE"
  if has_docker; then
    (cd "$REPO_ROOT" && docker compose stop searxng) || true
  else
    stop_pid "Local SearXNG" "$SEARX_PID_FILE"
  fi
}

cmd_restart() {
  cmd_stop
  cmd_start
}

cmd_health() {
  echo "=== Sunnyvale Health ==="
  curl -fsS http://127.0.0.1:9000/health && echo "" || echo "Sunnyvale server unreachable"
  echo "=== SearXNG Health ==="
  curl -fsS http://127.0.0.1:8888/healthz && echo "" || echo "SearXNG unreachable"
}

cmd_status() {
  if is_running "$SERVER_PID_FILE"; then
    echo "Sunnyvale MCP: RUNNING (PID $(cat "$SERVER_PID_FILE"))"
  else
    echo "Sunnyvale MCP: STOPPED"
  fi
  if has_docker; then
    (cd "$REPO_ROOT" && docker compose ps searxng) || true
  elif is_running "$SEARX_PID_FILE"; then
    echo "Local SearXNG: RUNNING (PID $(cat "$SEARX_PID_FILE"))"
  else
    echo "Local SearXNG: STOPPED"
  fi
}

cmd_logs() {
  local target="${1:-all}"
  case "$target" in
    server) tail -n 80 "$SERVER_LOG" ;;
    searxng) tail -n 80 "$SEARX_LOG" ;;
    *)
      echo "--- Sunnyvale Server Log ---"
      [ -f "$SERVER_LOG" ] && tail -n 40 "$SERVER_LOG" || echo "(no log)"
      echo "--- SearXNG Log ---"
      [ -f "$SEARX_LOG" ] && tail -n 40 "$SEARX_LOG" || echo "(no log)"
      ;;
  esac
}

cmd_test() {
  "$UV_BIN" run --directory "$REPO_ROOT" pytest "$@"
}

cmd_update() {
  "$UV_BIN" lock --directory "$REPO_ROOT" --upgrade
  "$UV_BIN" sync --directory "$REPO_ROOT" --python 3.12 --extra dev
}

cmd_backup() {
  local dest="${1:-$DATA_DIR/backups/knowledge-$(date +%Y%m%d-%H%M%S).json}"
  mkdir -p "$(dirname "$dest")"
  "$UV_BIN" run --directory "$REPO_ROOT" python -m sunnyvale.services.knowledge backup "$dest"
}

cmd_restore() {
  local src="${1:?Usage: sunnyvale.sh restore <backup.json>}"
  "$UV_BIN" run --directory "$REPO_ROOT" python -m sunnyvale.services.knowledge restore "$src"
}

case "${1:-help}" in
  install) cmd_install ;;
  start) cmd_start ;;
  stop) cmd_stop ;;
  restart) cmd_restart ;;
  status) cmd_status ;;
  health) cmd_health ;;
  logs) shift; cmd_logs "$@" ;;
  test) shift; cmd_test "$@" ;;
  update) cmd_update ;;
  backup) shift; cmd_backup "$@" ;;
  restore) shift; cmd_restore "$@" ;;
  *)
    echo "Usage: $0 {install|start|stop|restart|status|health|logs|test|update|backup|restore}"
    exit 1
    ;;
esac
