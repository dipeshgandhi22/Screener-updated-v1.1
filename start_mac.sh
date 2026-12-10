#!/usr/bin/env bash
# Indian Stock Terminal - Universal 1-Click Launcher for macOS (Apple Silicon & Intel)
# Office-laptop friendly: zero admin/sudo required, uses macOS Keychain TLS & resumable downloads.
# Usage:
#   ./start_mac.sh              # Desktop local launch (http://127.0.0.1:8000)
#   ./start_mac.sh --lan        # Also expose on Wi-Fi so your phone can open & install it

set -euo pipefail

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
cd "$DIR"

export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$HOME/miniconda3/bin:$HOME/anaconda3/bin:$PATH"
# Trust macOS Keychain corporate root certificates (Zscaler, Netskope, Palo Alto, etc.)
export UV_SYSTEM_CERTS=true
export UV_HTTP_TIMEOUT=45
export UV_HTTP_RETRIES=3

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
        "$DIR/.python311/python/bin/python3"
        "$(command -v python3.12 2>/dev/null || true)"
        "$(command -v python3.11 2>/dev/null || true)"
        "$(command -v python3.13 2>/dev/null || true)"
        "$(command -v python3.10 2>/dev/null || true)"
        "/opt/homebrew/opt/python@3.11/bin/python3.11"
        "/opt/homebrew/opt/python@3.12/bin/python3.12"
        "/opt/homebrew/opt/python@3.13/bin/python3.13"
        "/opt/homebrew/bin/python3.12"
        "/opt/homebrew/bin/python3.11"
        "/opt/homebrew/bin/python3.13"
        "/opt/homebrew/bin/python3.10"
        "/opt/homebrew/bin/python3"
        "/usr/local/opt/python@3.11/bin/python3.11"
        "/usr/local/opt/python@3.12/bin/python3.12"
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

download_standalone_python_resumable() {
    # Resumable HTTP/1.1 download via curl (-C -) — survives ISP/proxy TCP resets every 1-2 MB
    command -v curl >/dev/null 2>&1 || return 1

    local arch_raw
    arch_raw="$(uname -m)"
    local target_arch="aarch64"
    if [ "$arch_raw" = "x86_64" ]; then
        target_arch="x86_64"
    fi

    # Verified standalone Python 3.11 URL (exact same astral-sh/python-build-standalone archive uv uses)
    local py_url="https://github.com/astral-sh/python-build-standalone/releases/download/20261208/cpython-3.11.18%2B20261208-${target_arch}-apple-darwin-install_only_stripped.tar.gz"
    local archive="$DIR/.python311.tar.gz"
    local install_dir="$DIR/.python311"

    echo "-> Switching to resumable HTTP/1.1 download for Python 3.11 (${target_arch})..."
    echo "   (Automatically resumes from where the connection dropped instead of restarting.)"

    local step
    for step in $(seq 1 25); do
        if [ -f "$archive" ] && tar -tzf "$archive" >/dev/null 2>&1; then
            break
        fi
        set +e
        curl --http1.1 -fL -C - --connect-timeout 20 --speed-limit 1024 --speed-time 25 \
            --progress-bar -o "$archive" "$py_url"
        local rc=$?
        set -e
        if [ "$rc" -eq 0 ] && tar -tzf "$archive" >/dev/null 2>&1; then
            break
        fi
        if [ "$rc" -eq 33 ]; then
            rm -f "$archive"
        fi
        if [ -f "$archive" ]; then
            local cur_mb
            cur_mb=$(awk "BEGIN {printf \"%.1f\", $(wc -c < "$archive")/1048576}")
            echo "-> Connection reset at ${cur_mb} MB — resuming automatically (${step}/25)..."
        else
            echo "-> Connection interrupted — retrying (${step}/25)..."
        fi
        sleep 1
    done

    if [ ! -f "$archive" ] || ! tar -tzf "$archive" >/dev/null 2>&1; then
        rm -f "$archive"
        return 1
    fi

    echo "-> Extracting standalone Python 3.11..."
    rm -rf "$install_dir"
    mkdir -p "$install_dir"
    tar -xzf "$archive" -C "$install_dir"
    rm -f "$archive"

    if [ -x "$install_dir/python/bin/python3" ] && is_py310_plus "$install_dir/python/bin/python3"; then
        return 0
    fi
    rm -rf "$install_dir"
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
        echo "-> Auto-installing standalone Python 3.11 (no Homebrew or admin password needed)..."

        # Step 1: Fast attempt via uv (fails fast if network resets non-resumable streams)
        VENV_READY=0
        if command -v uv >/dev/null 2>&1; then
            if UV_HTTP_RETRIES=1 UV_HTTP_TIMEOUT=25 uv venv "$VENV_DIR" --python 3.11 --seed; then
                VENV_READY=1
                USE_UV=1
            else
                rm -rf "$VENV_DIR"
            fi
        fi

        # Step 2: Resumable HTTP/1.1 curl (-C -) download — handles ISP/proxy resets gracefully
        if [ "$VENV_READY" -eq 0 ]; then
            if download_standalone_python_resumable; then
                echo "-> Creating virtual environment ($VENV_DIR) with standalone Python 3.11..."
                "$DIR/.python311/python/bin/python3" -m venv "$VENV_DIR"
                VENV_READY=1
            fi
        fi

        # Step 3: Automatic fallback to macOS built-in Python 3.9+ if GitHub downloads are fully blocked
        if [ "$VENV_READY" -eq 0 ]; then
            PY39_BIN="$(find_python39_fallback || true)"
            if [ -n "$PY39_BIN" ]; then
                PY39_VER=$("$PY39_BIN" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")')
                echo "-> Could not download standalone Python 3.11 over this network."
                echo "-> Falling back automatically to macOS Python $PY39_VER ($PY39_BIN)..."
                "$PY39_BIN" -m venv "$VENV_DIR"
                touch "$VENV_DIR/.allow_py39"
                VENV_READY=1
            else
                echo "ERROR: Could not download Python 3.11 and no local Python 3.9+ was found."
                echo "Please install Python 3.11+ from https://www.python.org/downloads/macos/ and re-run ./install_mac.sh."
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
        if UV_HTTP_RETRIES=5 UV_HTTP_TIMEOUT=60 uv pip install --python "$VENV_DIR/bin/python" -r requirements.txt; then
            return 0
        fi
        echo "-> uv pip install interrupted; switching to standard pip..."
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
