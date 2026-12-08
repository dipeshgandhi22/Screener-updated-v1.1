#!/usr/bin/env bash
# Indian Stock Terminal - Universal 1-Click Launcher for macOS (Apple Silicon & Intel)
# Office-laptop friendly: zero admin/sudo required, uses macOS Keychain TLS for corporate proxies.
# Usage:
#   ./start_mac.sh              # Desktop local launch (http://127.0.0.1:8000)
#   ./start_mac.sh --lan        # Also expose on Wi-Fi so your phone can open & install it

set -euo pipefail

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
cd "$DIR"

export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$HOME/miniconda3/bin:$HOME/anaconda3/bin:$PATH"
# Trust macOS Keychain corporate root certificates (Zscaler, Netskope, Palo Alto, etc.)
export UV_NATIVE_TLS=true

echo "================================================================="
echo "  INDIAN STOCK TERMINAL — macOS Universal Launcher"
echo "================================================================="

is_py310_plus() {
    local py="$1"
    [ -x "$py" ] || return 1
    "$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1
}

find_python310_plus() {
    local candidates=(
        "$(command -v python3.12 2>/dev/null || true)"
        "$(command -v python3.11 2>/dev/null || true)"
        "$(command -v python3.13 2>/dev/null || true)"
        "$(command -v python3.10 2>/dev/null || true)"
        "/opt/homebrew/bin/python3.12"
        "/opt/homebrew/bin/python3.11"
        "/opt/homebrew/bin/python3.13"
        "/opt/homebrew/bin/python3.10"
        "/opt/homebrew/bin/python3"
        "/usr/local/bin/python3.12"
        "/usr/local/bin/python3.11"
        "/usr/local/bin/python3.10"
        "/usr/local/bin/python3"
        "/Library/Frameworks/Python.framework/Versions/3.12/bin/python3"
        "/Library/Frameworks/Python.framework/Versions/3.11/bin/python3"
        "/Library/Frameworks/Python.framework/Versions/3.13/bin/python3"
        "/Library/Frameworks/Python.framework/Versions/3.10/bin/python3"
        "$HOME/miniconda3/bin/python3"
        "$HOME/anaconda3/bin/python3"
        "$HOME/.pyenv/shims/python3"
        "$(command -v python3 2>/dev/null || true)"
    )
    for c in "${candidates[@]}"; do
        if [ -n "$c" ] && is_py310_plus "$c"; then
            echo "$c"
            return 0
        fi
    done
    return 1
}

VENV_DIR=".venv"

if [ -d "$VENV_DIR" ] && [ -x "$VENV_DIR/bin/python" ]; then
    if ! is_py310_plus "$VENV_DIR/bin/python"; then
        OLD_VER=$("$VENV_DIR/bin/python" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null || echo "old")
        echo "-> Existing $VENV_DIR uses Python $OLD_VER (< 3.10). Upgrading to Python 3.11..."
        rm -rf "$VENV_DIR"
    fi
fi

if [ -d "venv" ] && [ ! -d "$VENV_DIR" ]; then
    if [ -x "venv/bin/python" ] && is_py310_plus "venv/bin/python"; then
        VENV_DIR="venv"
    else
        echo "-> Removing incompatible legacy Python < 3.10 'venv' folder..."
        rm -rf "venv"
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
        echo "-> macOS built-in Python is 3.9 (or Python 3.10+ not found)."
        echo "-> Auto-installing standalone Python 3.11 via uv (no Homebrew or admin password needed)..."
        if ! command -v uv >/dev/null 2>&1; then
            if command -v curl >/dev/null 2>&1; then
                curl -LsSf https://astral.sh/uv/install.sh | sh
                export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
            else
                echo "ERROR: curl not available. Download the pre-built macOS .dmg or Portable.zip from GitHub Releases (no Python or curl needed)."
                exit 1
            fi
        fi
        uv venv "$VENV_DIR" --python 3.11
        USE_UV=1
    fi
else
    PY_VER=$("$VENV_DIR/bin/python" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")')
    echo "-> Using existing environment ($VENV_DIR — Python $PY_VER)"
fi

REQ_HASH_FILE="$VENV_DIR/.requirements.sha256"
CUR_HASH=$(shasum -a 256 requirements.txt | awk '{print $1}')
PREV_HASH=""
if [ -f "$REQ_HASH_FILE" ]; then
    PREV_HASH=$(cat "$REQ_HASH_FILE" 2>/dev/null || true)
fi

if [ "$CUR_HASH" != "$PREV_HASH" ] || [ ! -x "$VENV_DIR/bin/uvicorn" ]; then
    echo "-> Installing / updating Python dependencies (corporate Keychain TLS enabled)..."
    if [ "$USE_UV" -eq 1 ] || command -v uv >/dev/null 2>&1; then
        uv pip install --native-tls --python "$VENV_DIR/bin/python" -r requirements.txt
    else
        "$VENV_DIR/bin/python" -m pip install --upgrade pip --quiet 2>/dev/null || true
        "$VENV_DIR/bin/python" -m pip install --use-feature=truststore -r requirements.txt \
            || "$VENV_DIR/bin/python" -m pip install -r requirements.txt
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
