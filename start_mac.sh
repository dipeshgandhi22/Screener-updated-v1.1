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
export UV_SYSTEM_CERTS=true
export UV_HTTP_TIMEOUT=180
export UV_HTTP_RETRIES=10

echo "================================================================="
echo "  INDIAN STOCK TERMINAL — macOS Universal Launcher"
echo "================================================================="

is_py310_plus() {
    local py="$1"
    [ -x "$py" ] || return 1
    "$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1
}

is_py39_plus() {
    local py="$1"
    [ -x "$py" ] || return 1
    "$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1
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

find_python39_fallback() {
    local candidates=(
        "$(command -v python3 2>/dev/null || true)"
        "/usr/bin/python3"
        "/Library/Developer/CommandLineTools/usr/bin/python3"
    )
    for c in "${candidates[@]}"; do
        if [ -n "$c" ] && is_py39_plus "$c"; then
            echo "$c"
            return 0
        fi
    done
    return 1
}

create_venv_with_uv_retry() {
    local target_dir="$1"
    local py_spec="$2"
    local attempt
    for attempt in 1 2 3; do
        rm -rf "$target_dir"
        if uv venv "$target_dir" --python "$py_spec" --seed; then
            return 0
        fi
        echo "-> Download interrupted (attempt $attempt/3). Retrying..."
        sleep 2
    done
    rm -rf "$target_dir"
    return 1
}

VENV_DIR=".venv"

if [ -d "$VENV_DIR" ] && [ -x "$VENV_DIR/bin/python" ]; then
    if ! is_py310_plus "$VENV_DIR/bin/python"; then
        if [ -f "$VENV_DIR/.allow_py39" ] && is_py39_plus "$VENV_DIR/bin/python"; then
            : # Keep working Python 3.9 fallback environment
        else
            OLD_VER=$("$VENV_DIR/bin/python" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null || echo "old")
            echo "-> Existing $VENV_DIR uses Python $OLD_VER (< 3.10). Upgrading to Python 3.11..."
            rm -rf "$VENV_DIR"
        fi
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
        UV_READY=0
        if command -v uv >/dev/null 2>&1; then
            UV_READY=1
        elif command -v curl >/dev/null 2>&1; then
            if curl --http1.1 --retry 5 --retry-delay 2 -LsSf https://astral.sh/uv/install.sh | sh; then
                export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
                command -v uv >/dev/null 2>&1 && UV_READY=1
            fi
        fi

        UV_CREATED=0
        if [ "$UV_READY" -eq 1 ]; then
            if create_venv_with_uv_retry "$VENV_DIR" "3.11"; then
                UV_CREATED=1
                USE_UV=1
            elif create_venv_with_uv_retry "$VENV_DIR" "3.12"; then
                UV_CREATED=1
                USE_UV=1
            fi
        fi

        if [ "$UV_CREATED" -eq 0 ]; then
            PY39_BIN="$(find_python39_fallback || true)"
            if [ -n "$PY39_BIN" ]; then
                PY39_VER=$("$PY39_BIN" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")')
                echo "-> Network interrupted standalone Python download (connection reset)."
                echo "-> Falling back automatically to macOS Python $PY39_VER ($PY39_BIN)..."
                echo "   (Full web terminal works normally; only optional MCP AI bridge requires Python 3.10+.)"
                "$PY39_BIN" -m venv "$VENV_DIR"
                touch "$VENV_DIR/.allow_py39"
            else
                echo "ERROR: Could not download Python 3.11 and no local Python 3.9+ was found."
                echo "Please install Python 3.11+ from https://www.python.org/downloads/macos/ and re-run ./install_mac.sh or ./start_mac.sh."
                exit 1
            fi
        fi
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

install_requirements() {
    if [ "$USE_UV" -eq 1 ] || command -v uv >/dev/null 2>&1; then
        if uv pip install --python "$VENV_DIR/bin/python" -r requirements.txt; then
            return 0
        fi
        echo "-> uv pip install interrupted; retrying with standard pip..."
    fi
    "$VENV_DIR/bin/python" -m pip install --upgrade pip --retries 10 --timeout 120 --quiet 2>/dev/null || true
    "$VENV_DIR/bin/python" -m pip install --retries 10 --timeout 120 --use-feature=truststore -r requirements.txt \
        || "$VENV_DIR/bin/python" -m pip install --retries 10 --timeout 120 -r requirements.txt
}

if [ "$CUR_HASH" != "$PREV_HASH" ] || [ ! -x "$VENV_DIR/bin/uvicorn" ]; then
    echo "-> Installing / updating Python dependencies (corporate Keychain TLS enabled)..."
    install_requirements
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
