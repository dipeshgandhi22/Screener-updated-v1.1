#!/usr/bin/env bash
# Indian Stock Terminal - 1-Time Linux Setup (Zero sudo)
# Sets up Python 3.11 + dependencies ONCE, enables silent login auto-start via systemd --user
# (or XDG autostart), and adds an Application Menu launcher so you never need to run .sh again.
# To uninstall auto-start later: ./install_linux.sh --uninstall

set -euo pipefail

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
cd "$DIR"

SERVICE_NAME="indian-stock-terminal.service"
SYSTEMD_DIR="$HOME/.config/systemd/user"
AUTOSTART_DIR="$HOME/.config/autostart"
APPS_DIR="$HOME/.local/share/applications"

if [ "${1:-}" = "--uninstall" ]; then
    echo "Removing Indian Stock Terminal auto-start and desktop launcher..."
    systemctl --user disable --now "$SERVICE_NAME" 2>/dev/null || true
    rm -f "$SYSTEMD_DIR/$SERVICE_NAME" "$AUTOSTART_DIR/indian-stock-terminal.desktop" "$APPS_DIR/indian-stock-terminal.desktop"
    echo "Done. Auto-start removed (your local watchlists/data are untouched)."
    exit 0
fi

echo "================================================================="
echo "  INDIAN STOCK TERMINAL — 1-Time Linux Setup"
echo "  Zero sudo | Silent Auto-Start on Login | App Menu Shortcut"
echo "================================================================="

chmod +x "$DIR/start_linux.sh"
"$DIR/start_linux.sh" --setup-only

VENV_PY="$DIR/.venv/bin/python"

# 1. Enable user-space background auto-start
if command -v systemctl >/dev/null 2>&1 && systemctl --user status >/dev/null 2>&1; then
    mkdir -p "$SYSTEMD_DIR"
    cat > "$SYSTEMD_DIR/$SERVICE_NAME" <<EOF
[Unit]
Description=Indian Stock Terminal (Local Equity Analytics)
After=network-online.target

[Service]
Type=simple
WorkingDirectory=${DIR}
ExecStart=${VENV_PY} ${DIR}/run.py --no-browser --port 8000
Restart=no

[Install]
WantedBy=default.target
EOF
    systemctl --user daemon-reload
    systemctl --user enable --now "$SERVICE_NAME"
else
    mkdir -p "$AUTOSTART_DIR"
    cat > "$AUTOSTART_DIR/indian-stock-terminal.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Indian Stock Terminal Background Service
Exec=${VENV_PY} ${DIR}/run.py --no-browser --port 8000
Path=${DIR}
Terminal=false
X-GNOME-Autostart-enabled=true
EOF
    nohup "$VENV_PY" "$DIR/run.py" --no-browser --port 8000 >/dev/null 2>&1 &
fi

# 2. Add clickable Application Menu launcher
mkdir -p "$APPS_DIR"
cat > "$APPS_DIR/indian-stock-terminal.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Indian Stock Terminal
Comment=100% Local Indian Equities Terminal (NSE & BSE)
Exec=${VENV_PY} ${DIR}/run.py --port 8000
Path=${DIR}
Icon=${DIR}/static/icon-192.png
Terminal=false
Categories=Office;Finance;
EOF

echo ""
echo "================================================================="
echo "  SETUP COMPLETE!"
echo "================================================================="
echo "  * Background auto-start enabled on login"
echo "  * Application Menu shortcut created: Indian Stock Terminal"
echo "  * Opening http://127.0.0.1:8000 in your browser..."
echo "================================================================="

sleep 2
if command -v xdg-open >/dev/null 2>&1; then
    xdg-open "http://127.0.0.1:8000" >/dev/null 2>&1 &
fi
