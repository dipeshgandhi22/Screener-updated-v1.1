#!/usr/bin/env bash
# Indian Stock Terminal - Universal 1-Click Launcher for Linux (Zero Sudo, Corporate TLS Ready)
# Usage:
#   ./start_linux.sh              # Desktop local launch (http://127.0.0.1:8000)
#   ./start_linux.sh --lan        # Also expose on Wi-Fi so your phone can open & install it

set -euo pipefail

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
cd "$DIR"

export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/usr/local/bin:$HOME/miniconda3/bin:$HOME/anaconda3/bin:$PATH"
# Trust system CA store for corporate SSL inspection proxies
export UV_SYSTEM_CERTS=true
export UV_HTTP_TIMEOUT=180
export UV_HTTP_RETRIES=10

echo "================================================================="
echo "  INDIAN STOCK TERMINAL — Linux Universal Launcher"
echo "================================================================="

is_py310_plus() {
    local py="$1"
    [ -x "$py" ] || return 1
    "$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1
}

has_venv_module() {
    local py="$1"
    "$py" -c 'import venv, ensurepip' >/dev/null 2>&1
}

find_python310_plus() {
    local candidates=(
        "$(command -v python3.12 2>/dev/null || true)"
        "$(command -v python3.11 2>/dev/null || true)"
        "$(command -v python3.13 2>/dev/null || true)"
        "$(command -v python3.10 2>/dev/null || true)"
        "$HOME/miniconda3/bin/python3"
        "$HOME/anaconda3/bin/python3"
        "$HOME/.pyenv/shims/python3"
        "$(command -v python3 2>/dev/null || true)"
    )
    for c in "${candidates[@]}"; do
        if [ -n "$c" ] && is_py310_plus "$c" && has_venv_module "$c"; then
            echo "$c"
            return 0
        fi
    done
    return 1
}

VENV_DIR=".venv"

if [ -d "$VENV_DIR" ] && [ -x "$VENV_DIR/bin/python" ]; then
    if ! is_py310_plus "$VENV_DIR/bin/python"; then
        echo "-> Existing $VENV_DIR uses Python < 3.10. Upgrading to Python 3.11..."
        rm -rf "$VENV_DIR"
    fi
fi

USE_UV=0
if [ ! -x "$VENV_DIR/bin/python" ]; then
    PY_BIN="$(find_python310_plus || true)"
    if [ -n "$PY_BIN" ]; then
        PY_VER=$("$PY_BIN" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")')
        echo "-> Found compatible Python $PY_VER ($PY_BIN)"
        echo "-> Creating virtual environment ($VENV_DIR)..."
        "$PY_BIN" -m venv "$VENV_DIR"
    else
        echo "-> Python 3.10+ (with venv/ensurepip) not found on PATH."
        echo "-> Auto-installing standalone Python 3.11 via uv (no sudo required)..."
        if ! command -v uv >/dev/null 2>&1; then
            if command -v curl >/dev/null 2>&1; then
                curl --http1.1 --retry 5 --retry-delay 2 -LsSf https://astral.sh/uv/install.sh | sh
                export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
            elif command -v wget >/dev/null 2>&1; then
                wget -qO- https://astral.sh/uv/install.sh | sh
                export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
            else
                echo "ERROR: Neither curl nor wget is available. Please install Python 3.11 (e.g. sudo apt install python3.11 python3.11-venv) and re-run ./start_linux.sh."
                exit 1
            fi
        fi
        UV_CREATED=0
        for attempt in 1 2 3; do
            rm -rf "$VENV_DIR"
            if uv venv "$VENV_DIR" --python 3.11 --seed; then
                UV_CREATED=1
                break
            fi
            echo "-> Download interrupted (attempt $attempt/3). Retrying..."
            sleep 2
        done
        if [ "$UV_CREATED" -eq 0 ]; then
            echo "ERROR: Could not download Python 3.11 after 3 attempts. Please install python3.11 + python3.11-venv and re-run."
            exit 1
        fi
        USE_UV=1
    fi
else
    PY_VER=$("$VENV_DIR/bin/python" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")')
    echo "-> Using existing environment ($VENV_DIR — Python $PY_VER)"
fi

REQ_HASH_FILE="$VENV_DIR/.requirements.sha256"
CUR_HASH=$(sha256sum requirements.txt 2>/dev/null | awk '{print $1}' || cksum requirements.txt | awk '{print $1}')
PREV_HASH=""
if [ -f "$REQ_HASH_FILE" ]; then
    PREV_HASH=$(cat "$REQ_HASH_FILE" 2>/dev/null || true)
fi

if [ "$CUR_HASH" != "$PREV_HASH" ] || [ ! -x "$VENV_DIR/bin/uvicorn" ]; then
    echo "-> Installing / updating Python dependencies (system TLS store enabled)..."
    if [ "$USE_UV" -eq 1 ] || command -v uv >/dev/null 2>&1; then
        if ! uv pip install --python "$VENV_DIR/bin/python" -r requirements.txt; then
            echo "-> uv pip install interrupted; retrying with standard pip..."
            "$VENV_DIR/bin/python" -m pip install --retries 10 --timeout 120 -r requirements.txt
        fi
    else
        "$VENV_DIR/bin/python" -m pip install --upgrade pip --retries 10 --timeout 120 --quiet 2>/dev/null || true
        "$VENV_DIR/bin/python" -m pip install --retries 10 --timeout 120 --use-feature=truststore -r requirements.txt \
            || "$VENV_DIR/bin/python" -m pip install --retries 10 --timeout 120 -r requirements.txt
    fi
    echo "$CUR_HASH" > "$REQ_HASH_FILE"
else
    echo "-> Dependencies already up to date."
fi

if [ "${1:-}" = "--setup-only" ]; then
    echo "-> Setup complete."
    exit 0
fi

echo "-> Launching Indian Stock Terminal..."
exec "$VENV_DIR/bin/python" run.py "$@"
