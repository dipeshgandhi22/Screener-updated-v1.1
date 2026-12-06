#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
export PATH="$HOME/.local/bin:$PATH"

if [ ! -x ".venv/bin/uvicorn" ]; then
  echo "[start_server] .venv/bin/uvicorn missing; bootstrapping Python environment..."
  if ! command -v uv >/dev/null 2>&1; then
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$PATH"
  fi
  uv venv .venv --python python3
  uv pip install --python .venv/bin/python -r requirements.txt
fi

exec .venv/bin/uvicorn main:app --host 0.0.0.0 --port 3000
