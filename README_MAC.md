# Indian Stock Terminal — macOS Setup & Run Guide

An institutional-grade Indian Stock Terminal running locally on your Mac (Apple Silicon & Intel).

---

## Quick Start (1-Click Run)

1. Open **Terminal** (`Terminal.app` or `iTerm`).
2. Navigate into the project folder:
   ```bash
   cd /path/to/indian_stock_terminal_app
   ```
3. Run the universal launcher:
   ```bash
   chmod +x start_mac.sh
   ./start_mac.sh
   ```

**What `start_mac.sh` does automatically:**
- Detects any installed Python 3.10–3.13 (Homebrew, Python.org, pyenv).
- If your Mac only has Apple's built-in Python 3.9, it **automatically installs a standalone Python 3.11 inside `.venv` via `uv`** (no Homebrew, no Xcode, and no admin password needed).
- Automatically replaces any old Python 3.9 `venv` left over from a previous failed install.
- Installs dependencies from `requirements.txt`, starts the server on `http://127.0.0.1:8000`, and opens your browser.

---

## Open on Your iPhone / Android Over Same Wi-Fi

```bash
./start_mac.sh --lan
```
The terminal prints a `Mobile/Wi-Fi: http://<your-mac-ip>:8000` link you can open on your phone browser.

---

## Manual Setup (Optional)

If you prefer setting up manually, make sure you use **Python 3.10 or newer** (or note that `mcp` AI assistant integration is automatically skipped on Python 3.9 while the core terminal still installs cleanly):

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
python run.py
```

For Windows, Linux, Mobile PWA, and Office Laptop installation instructions, see [`INSTALL.md`](./INSTALL.md).

---

## Stopping the Server

Press `Ctrl + C` in the Terminal window (or click **Quit** in the top bar of the web app).
