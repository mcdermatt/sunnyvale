#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UV_BIN="${UV_BIN:-$HOME/.local/bin/uv}"
if ! command -v "$UV_BIN" >/dev/null 2>&1; then
  UV_BIN="$(command -v uv)"
fi

SEARX_DIR="$REPO_ROOT/data/searxng-src"
SEARX_VENV="$REPO_ROOT/data/searxng-env"

mkdir -p "$REPO_ROOT/data"

if [ ! -d "$SEARX_DIR/.git" ]; then
  echo "[sunnyvale] Cloning SearXNG into $SEARX_DIR..."
  git clone --depth 1 https://github.com/searxng/searxng.git "$SEARX_DIR"
else
  echo "[sunnyvale] SearXNG source already present at $SEARX_DIR"
fi

if [ ! -d "$SEARX_VENV" ]; then
  echo "[sunnyvale] Creating isolated Python 3.12 virtualenv for SearXNG..."
  "$UV_BIN" venv --python 3.12 "$SEARX_VENV"
fi

echo "[sunnyvale] Installing SearXNG dependencies into $SEARX_VENV..."
"$UV_BIN" pip install --python "$SEARX_VENV/bin/python" --upgrade pip setuptools wheel pyyaml msgspec babel typing-extensions
if [ -f "$SEARX_DIR/requirements.txt" ]; then
  "$UV_BIN" pip install --python "$SEARX_VENV/bin/python" -r "$SEARX_DIR/requirements.txt"
fi
"$UV_BIN" pip install --python "$SEARX_VENV/bin/python" --no-build-isolation --no-deps -e "$SEARX_DIR"

echo "[sunnyvale] Local SearXNG installation complete."
