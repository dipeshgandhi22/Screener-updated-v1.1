#!/usr/bin/env bash
# Indian Stock Terminal - 1-Time macOS Setup (Zero Admin / Zero sudo)
# Sets up Python 3.11 + dependencies ONCE, installs a silent login LaunchAgent,
# and creates a clickable "Indian Stock Terminal.app" in ~/Applications so you
# NEVER need to open Terminal or run a .sh file again.
# To uninstall auto-start later: ./install_mac.sh --uninstall

set -euo pipefail

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
cd "$DIR"

PLIST_LABEL="com.indianstock.terminal"
PLIST_PATH="$HOME/Library/LaunchAgents/${PLIST_LABEL}.plist"
APP_BUNDLE="$HOME/Applications/Indian Stock Terminal.app"

if [ "${1:-}" = "--uninstall" ]; then
    echo "Removing Indian Stock Terminal auto-start and launcher app..."
    launchctl unload "$PLIST_PATH" 2>/dev/null || true
    rm -f "$PLIST_PATH"
    rm -rf "$APP_BUNDLE"
    echo "Done. Auto-start and launcher removed (your local watchlists/data are untouched)."
    exit 0
fi

echo "================================================================="
echo "  INDIAN STOCK TERMINAL — 1-Time macOS Setup"
echo "  Zero sudo | Silent Auto-Start on Login | Clickable App Icon"
echo "================================================================="

# 1. Provision Python 3.11 + dependencies once
chmod +x "$DIR/start_mac.sh"
"$DIR/start_mac.sh" --setup-only

VENV_PY="$DIR/.venv/bin/python"
if [ ! -x "$VENV_PY" ] && [ -x "$DIR/venv/bin/python" ]; then
    VENV_PY="$DIR/venv/bin/python"
fi

# 2. Install user-space macOS LaunchAgent (auto-starts silently on Mac login)
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs/IndianStockTerminal"
cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>${PLIST_LABEL}</string>
    <key>ProgramArguments</key>
    <array>
        <string>${VENV_PY}</string>
        <string>${DIR}/run.py</string>
        <string>--no-browser</string>
        <string>--port</string>
        <string>8000</string>
    </array>
    <key>WorkingDirectory</key>
    <string>${DIR}</string>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <false/>
    <key>StandardOutPath</key>
    <string>${HOME}/Library/Logs/IndianStockTerminal/stdout.log</string>
    <key>StandardErrorPath</key>
    <string>${HOME}/Library/Logs/IndianStockTerminal/stderr.log</string>
</dict>
</plist>
EOF

launchctl unload "$PLIST_PATH" 2>/dev/null || true
launchctl load "$PLIST_PATH"

# 3. Create clickable native ~/Applications/Indian Stock Terminal.app (zero Terminal window)
mkdir -p "$APP_BUNDLE/Contents/MacOS" "$APP_BUNDLE/Contents/Resources"
cat > "$APP_BUNDLE/Contents/Info.plist" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleExecutable</key>
    <string>launch</string>
    <key>CFBundleIdentifier</key>
    <string>com.indianstock.terminal.launcher</string>
    <key>CFBundleName</key>
    <string>Indian Stock Terminal</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleVersion</key>
    <string>1.0.0</string>
    <key>LSUIElement</key>
    <true/>
</dict>
</plist>
EOF

cat > "$APP_BUNDLE/Contents/MacOS/launch" <<EOF
#!/usr/bin/env bash
cd "${DIR}"
nohup "${VENV_PY}" "${DIR}/run.py" --port 8000 >/dev/null 2>&1 &
EOF
chmod +x "$APP_BUNDLE/Contents/MacOS/launch"

echo ""
echo "================================================================="
echo "  SETUP COMPLETE!"
echo "================================================================="
echo "  * Background auto-start enabled on Mac login (no Terminal needed)"
echo "  * App launcher created: ~/Applications/Indian Stock Terminal.app"
echo "    (Drag it to your Dock or open http://127.0.0.1:8000 anytime)"
echo "  * Opening Indian Stock Terminal in your browser now..."
echo "================================================================="

sleep 2
open "http://127.0.0.1:8000" 2>/dev/null || true
