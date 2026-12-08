# Indian Stock Terminal

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-slate.svg)](#download--install)
[![Architecture](https://img.shields.io/badge/Architecture-100%25%20On--Device%20%7C%20Zero%20Server-emerald.svg)](#privacy--security)
[![Python](https://img.shields.io/badge/Python-3.10%2B%20Auto--Provisioned-indigo.svg)](#run-from-source-no-admin-rights)

A free, open-source, **100% standalone on-device** Indian equity research terminal for **NSE & BSE**.  
Every watchlist, portfolio, and SQLite market database stays privately on your own laptop—**no hosted server, no subscription, no login, and no cloud tracking**.

---

## Download & Install

### Option 1: 1-Time Setup — Auto-Starts Silently Forever (Recommended, Zero Admin Rights)

Run the one-time setup script **once**. It installs Python 3.11 + all dependencies automatically, registers silent background auto-start on login (zero black CMD/Terminal window), and creates a clickable **Desktop / App shortcut**. After that, you **never need to run a `.bat` or `.sh` file again**—just click the icon or open `http://127.0.0.1:8000` (or your pinned Chrome/Edge app) anytime!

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

*(To remove auto-start later without touching your data, run `install_windows.bat --uninstall`, `./install_mac.sh --uninstall`, or `./install_linux.sh --uninstall`. If you prefer manual one-off launches instead of auto-start, use `start_windows.bat`, `./start_mac.sh`, or `./start_linux.sh`.)*

---

### Option 2: Pre-Built Standalone Installers & Portable ZIPs (`.exe` / `.dmg` — GitHub Releases)

> **Note:** Pre-built `.exe`, `.dmg`, and Portable `.zip` binaries are **not stored in the source file list**—they are compiled automatically by GitHub Actions and published under the [**Releases**](https://github.com/dipeshgandhi22/Free--Opensource-StockMarket--Screener/releases) tab on the right side of this repository.

| Platform | Release Download | How to Run |
|---|---|---|
| **Windows (Office Laptop / Portable)** | [`IndianStockTerminal-Windows-Portable.zip`](https://github.com/dipeshgandhi22/Free--Opensource-StockMarket--Screener/releases/latest/download/IndianStockTerminal-Windows-Portable.zip) | Unzip anywhere (e.g. `Documents`) and double-click **`IndianStockTerminal.exe`** (zero installer wizard, zero admin password) |
| **Windows (Standard Installer)** | [`IndianStockTerminal-Setup.exe`](https://github.com/dipeshgandhi22/Free--Opensource-StockMarket--Screener/releases/latest/download/IndianStockTerminal-Setup.exe) | Run installer (installs per-user in `%LOCALAPPDATA%` with no admin rights) |
| **macOS (Apple Silicon M1/M2/M3/M4)** | [`IndianStockTerminal-macOS-arm64.dmg`](https://github.com/dipeshgandhi22/Free--Opensource-StockMarket--Screener/releases/latest/download/IndianStockTerminal-macOS-arm64.dmg) · [`Portable.zip`](https://github.com/dipeshgandhi22/Free--Opensource-StockMarket--Screener/releases/latest/download/IndianStockTerminal-macOS-arm64-Portable.zip) | Open `.dmg` and drag into Applications (or unzip Portable ZIP and open app) |
| **macOS (Intel)** | [`IndianStockTerminal-macOS-x86_64.dmg`](https://github.com/dipeshgandhi22/Free--Opensource-StockMarket--Screener/releases/latest/download/IndianStockTerminal-macOS-x86_64.dmg) · [`Portable.zip`](https://github.com/dipeshgandhi22/Free--Opensource-StockMarket--Screener/releases/latest/download/IndianStockTerminal-macOS-x86_64-Portable.zip) | Open `.dmg` and drag into Applications (or unzip Portable ZIP and open app) |
| **Integrity Checksums (IT / Security)** | [`SHA256SUMS.txt`](https://github.com/dipeshgandhi22/Free--Opensource-StockMarket--Screener/releases/latest/download/SHA256SUMS.txt) | Verify SHA-256 hash of any downloaded release artifact |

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

- **Market Overview:** Multi-timeframe return leaderboards (equities only, ETFs/liquid funds filtered out), Sector Momentum, Market Outperformers (Watchlist + Portfolio combined), and Quarterly Result highlights.
- **Market Breadth & Moving Average Radar:** Advance/decline breadth, Sectoral Breadth Participation (% of stocks above 40W / 200D EMA), and historical moving-average breadth trends.
- **All Indices Tracker:** Unified NSE broad-market and sectoral indices tracker with consistent daily & multi-period performance.
- **RSI Strength & Relative Momentum Radar:** Full listed-universe stock search, Relative Rotation Graph (RRG), and 14D RSI momentum hierarchy.
- **Atlas Analytics:** Full-universe technical stage, trend, and matched signal screener with responsive layout.
- **Quarterly Results, PEAD & Growth Matrix:** Corporate quarterly earnings disclosures (All Market vs Watchlist), PDF earnings parsing, PEAD drift tracking, and compact Growth Matrix screening.
- **Corporate Deals & Filings:** Bulk/block deals, insider trading disclosures, and real-time exchange announcements.
- **Watchlists & Portfolios:** Local watchlists and portfolios with CSV and broker PDF statement import.
- **Idea Convergence:** Multi-factor confluence screener combining technicals, momentum, earnings, and institutional activity.
- **Optional Local AI Bridge (MCP):** Built-in stdio MCP server (`mcp_server.py`) for connecting local AI assistants (Claude Desktop, Cursor) to your local terminal data.

---

## Privacy, Security & Office Laptops

- **100% Local Data:** Databases, watchlists, and portfolios live strictly on your machine (`%LOCALAPPDATA%\IndianStockTerminal\data` on Windows, `~/Library/Application Support/IndianStockTerminal/data` on macOS, `~/.local/share/IndianStockTerminal/data` on Linux).
- **Zscaler / Netskope / Corporate Proxy Ready:** Automatically hooks Python into the **Windows Certificate Store** and **macOS Keychain** (`truststore` + merged OS CA bundle for `curl_cffi`) and detects OS system proxy settings while keeping `127.0.0.1` local.
- **Antivirus-Friendly Packaging:** Uses `onedir` PyInstaller bundles (no temp-folder self-extraction), disables UPX packing, embeds Windows PE version metadata, binds strictly to `127.0.0.1` (no Windows Firewall prompt), and publishes `SHA256SUMS.txt` on every release.
- **First-Time OS Prompts (Unsigned Open-Source Builds):** On Windows, click *More info → Run anyway* if SmartScreen prompts; on macOS, go to *System Settings → Privacy & Security → Open Anyway*.

For full details, see [`SECURITY.md`](./SECURITY.md).

---

## Publishing a New Release (Maintainers)

Pushing a version tag automatically triggers GitHub Actions (`.github/workflows/release.yml`) to build all Windows and macOS packages plus `SHA256SUMS.txt`:

```bash
git tag v1.0.0
git push origin v1.0.0
```

You can also run the workflow manually from the **Actions → Release Build → Run workflow** tab in GitHub. See [`docs/GITHUB_SETUP.md`](./docs/GITHUB_SETUP.md) for the complete repository & release checklist.

---

## Disclaimer

This software is provided for **educational, personal research, and informational purposes only**. It is not SEBI-registered investment advice, and market data fetched from public sources (NSE, BSE, Yahoo Finance) may occasionally be delayed or incomplete. Always verify critical data with official exchange filings before making financial decisions.

## License

Licensed under the [MIT License](./LICENSE).
