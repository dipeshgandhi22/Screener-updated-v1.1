#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
export PATH="$HOME/.local/bin:/root/.local/bin:$HOME/.cargo/bin:$PATH"

export IST_DATA_DIR="$(pwd)/data"
mkdir -p "$IST_DATA_DIR"

# One-time migration if prior ephemeral OS user-data directory has already-synced DBs
LEGACY_DATA_DIR="$HOME/.local/share/IndianStockTerminal/data"
if [ ! -f "$IST_DATA_DIR/market_cache.db" ] && [ -f "$LEGACY_DATA_DIR/market_cache.db" ]; then
  echo "[start_server] Migrating existing market databases into persistent $IST_DATA_DIR..."
  cp -a "$LEGACY_DATA_DIR/." "$IST_DATA_DIR/" 2>/dev/null || true
fi

if [ ! -x ".venv/bin/uvicorn" ]; then
  echo "[start_server] .venv/bin/uvicorn missing; bootstrapping Python environment..."
  if ! command -v uv >/dev/null 2>&1; then
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:/root/.local/bin:$HOME/.cargo/bin:$PATH"
  fi
  uv venv .venv --python 3.11 || uv venv .venv --python python3
  uv pip install --python .venv/bin/python -r requirements.txt
fi

if [ "${1:-}" = "--bootstrap-only" ]; then
  echo "[start_server] Python environment ready."
  exit 0
fi

exec .venv/bin/uvicorn main:app --host 0.0.0.0 --port 3000
