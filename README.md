# Indian Stock Terminal

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-slate.svg)](#download--install)
[![Architecture](https://img.shields.io/badge/Architecture-100%25%20On--Device%20%7C%20Zero%20Server-emerald.svg)](#privacy--security)
[![Python](https://img.shields.io/badge/Python-3.10%2B%20Auto--Provisioned-indigo.svg)](#download--install)

A free, open-source, **100% standalone on-device** Indian equity research terminal for **NSE & BSE**.  
Every watchlist, portfolio, and SQLite market database stays privately on your own laptop—**no hosted server, no subscription, no login, and no cloud tracking**.

---

## Download & Install

> **No `.exe` or `.dmg` needed:** This repository runs directly via lightweight one-time setup scripts (`install_windows.bat`, `install_mac.sh`, `install_linux.sh`) that automatically download an isolated Python 3.11 runtime and all required libraries with **zero admin rights**. You can also pull future updates in one click right inside **Terminal Settings → App Updates (GitHub)**.

### Option 1: 1-Time Setup — Auto-Starts Silently Forever (Recommended)

Run the setup script **once**. It installs Python 3.11 + all dependencies automatically, registers silent background auto-start on login (zero black CMD/Terminal window), and creates a clickable **Desktop / App shortcut**. After that, you **never need to run a `.bat` or `.sh` file again**—just click the icon or open `http://127.0.0.1:8000` (or your pinned Chrome/Edge app) anytime!

- **Windows 10 / 11:** Click green **Code → Download ZIP**, extract it, and double-click **`install_windows.bat`** *(one time only)*.
- **macOS (Apple Silicon & Intel):** Download/clone the repo, open Terminal in the folder, and run *(one time only)*:
  ```bash
  chmod +x install_mac.sh
  ./install_mac.sh
  ```
- **Linux:**
  ```bash
  chmod +x install_linux.sh
  ./install_linux.sh
  ```

*(To remove auto-start later without touching your data, run `install_windows.bat --uninstall`, `./install_mac.sh --uninstall`, or `./install_linux.sh --uninstall`.)*

### Option 2: Manual One-Off Launch (No Login Auto-Start)

If you prefer starting the local server manually only when you need it:

- **Windows:** Double-click **`start_windows.bat`**
- **macOS:** `chmod +x start_mac.sh && ./start_mac.sh`
- **Linux:** `chmod +x start_linux.sh && ./start_linux.sh`

> **Tip — View on your phone over local Wi-Fi:** Pass `--lan` to any launcher (e.g. `start_windows.bat --lan` or `./start_mac.sh --lan`) and open the printed `Mobile/Wi-Fi` link on your phone's browser.  
> **Tip — Pin as a frameless desktop app:** Once `http://127.0.0.1:8000` opens, click **Install App** in the top bar (or Edge `Apps → Install this site as an app` / Chrome address-bar install icon / Safari `File → Add to Dock`).

See [`INSTALL.md`](./INSTALL.md) and [`README_MAC.md`](./README_MAC.md) for detailed platform and office-laptop guidance.

---

## First-Run Data Sync Notice

Because this app runs **100% locally with no pre-hosted backend**, your first launch starts with a fresh local database and pulls live NSE, BSE, and Yahoo Finance history directly onto your device:

- Allow **15–20 minutes on the very first run** (depending on your internet connection) for full market breadth, historical moving averages, RSI radar, and quarterly earnings datasets to populate completely.
- All subsequent launches load near-instantly from your local SQLite cache and refresh silently in the background.

---

## Key Features

- **Market Overview:** Multi-timeframe return leaderboards (equities only, ETFs/liquid funds filtered out), Sector Momentum, Market Outperformers (Watchlist, Portfolio & Index filters), and Quarterly Result highlights.
- **Market Breadth & Moving Average Radar:** Advance/decline breadth, Sectoral Breadth Participation (% of stocks above 40W / 200D EMA), and historical moving-average breadth trends.
- **All Indices Tracker:** Unified NSE broad-market and sectoral indices tracker with consistent daily & multi-period performance.
- **RSI Strength & Relative Momentum Radar:** Full listed-universe stock search, Relative Rotation Graph (RRG), and 14D RSI momentum hierarchy.
- **Atlas Analytics:** Full-universe technical stage, trend, and matched signal screener with responsive layout.
- **Quarterly Results, PEAD, Growth Matrix & Idea Convergence:** Corporate quarterly earnings disclosures (All Market vs Watchlist), PDF earnings parsing, PEAD drift tracking, compact Growth Matrix screening, and multi-factor Idea Convergence scoring.
- **Corporate Deals & Filings:** Bulk/block deals, insider trading disclosures, and real-time exchange announcements.
- **Watchlists & Portfolios:** Local watchlists and portfolios with CSV and broker PDF statement import.
- **In-App GitHub Updates:** Check for new commits and update your local install safely from **Terminal Settings → App Updates (GitHub)** without losing watchlists, portfolios, or local data.
- **Optional Local AI Bridge (MCP):** Built-in stdio MCP server (`mcp_server.py`) for connecting local AI assistants (Claude Desktop, Cursor) to your local terminal data.

---

## Privacy, Security & Office Laptops

- **100% Local Data:** Databases, watchlists, and portfolios live strictly on your machine (`%LOCALAPPDATA%\IndianStockTerminal\data` on Windows, `~/Library/Application Support/IndianStockTerminal/data` on macOS, `~/.local/share/IndianStockTerminal/data` on Linux).
- **Zscaler / Netskope / Corporate Proxy Ready:** Automatically hooks Python into the **Windows Certificate Store** and **macOS Keychain** (`truststore` + merged OS CA bundle for `curl_cffi`) and detects OS system proxy settings while keeping `127.0.0.1` local.
- **Zero Admin Rights:** Everything installs strictly in your user folder (`.venv` / `%LOCALAPPDATA%` / `~/Applications`), with no registry or system-wide changes and strict `127.0.0.1` binding (no Windows Firewall prompt).

For full details, see [`SECURITY.md`](./SECURITY.md).

---

## Optional: Building `.dmg` / `.exe` Installers via GitHub Actions (Maintainers)

Pre-compiled `.dmg` and `.exe` binaries are **not committed to this repository**. If you want to generate and publish standalone Windows/macOS installers under GitHub Releases later, the repository includes an automated build workflow (`.github/workflows/release.yml`):

```bash
git tag v1.0.0
git push origin v1.0.0
```

Or run it manually in GitHub under **Actions → Release Build → Run workflow** (entering a tag like `v1.0.0`). See [`docs/GITHUB_SETUP.md`](./docs/GITHUB_SETUP.md) for details.

---

## Disclaimer

This software is provided for **educational, personal research, and informational purposes only**. It is not SEBI-registered investment advice, and market data fetched from public sources (NSE, BSE, Yahoo Finance) may occasionally be delayed or incomplete. Always verify critical data with official exchange filings before making financial decisions.

## License

Licensed under the [MIT License](./LICENSE).
