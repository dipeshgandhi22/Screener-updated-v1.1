# Indian Stock Terminal — macOS Setup & Run Guide

An institutional-grade Indian Stock Terminal running locally on your Mac (Apple Silicon & Intel).

---

## Option 1: 1-Time Setup (Recommended — Auto-Starts Silently Forever)

Run this **once** to create `~/Applications/Indian Stock Terminal.app`, auto-install isolated Python 3.11 + all dependencies, and register a silent background LaunchAgent so you never have to open Terminal again:

1. Open **Terminal** (`Terminal.app` or `iTerm`).
2. Navigate into the project folder:
   ```bash
   cd /path/to/Free--Opensource-StockMarket--Screener
   ```
3. Run the one-time installer:
   ```bash
   chmod +x install_mac.sh
   ./install_mac.sh
   ```

*(To remove auto-start later without touching your data, run `./install_mac.sh --uninstall`.)*

---

## Option 2: Manual One-Off Launch

If you prefer starting the terminal manually instead of login auto-start:

```bash
chmod +x start_mac.sh
./start_mac.sh
```

**What the macOS scripts do automatically:**
- Detect any installed Python 3.10–3.13 (Homebrew, Python.org, pyenv).
- If your Mac only has Apple's built-in Python 3.9, they **automatically install a standalone Python 3.11 inside `.venv` via `uv`** (no Homebrew, no Xcode, and no admin password needed).
- Install all dependencies from `requirements.txt`, start the server on `http://127.0.0.1:8000`, and open your browser.

---

## Open on Your iPhone / Android Over Same Wi-Fi

```bash
./start_mac.sh --lan
```
The terminal prints a `Mobile/Wi-Fi: http://<your-mac-ip>:8000` link you can open on your phone browser.

---

## Manual Setup (Optional)

If you prefer setting up manually, make sure you use **Python 3.10 or newer**:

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
