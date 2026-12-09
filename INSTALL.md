# Indian Stock Terminal — On-Device Installation Guide

**100% Standalone & Private:** Indian Stock Terminal runs entirely on your own computer. There is no hosted server—all watchlists, portfolios, and SQLite market databases are stored locally on your device, and market data is pulled directly from NSE, BSE, and Yahoo Finance.

---

## 1. 1-Time Setup (Recommended — Auto-Starts Silently Forever, Zero Admin Rights)

Run the setup script **once** so you never have to manually launch a `.bat` or `.sh` file again. It automatically provisions an isolated Python 3.11 runtime + all dependencies, enables silent login auto-start (no CMD/Terminal window), and creates a clickable Desktop/App icon:

- **Windows 10 / 11:** Extract the repository ZIP and double-click **`install_windows.bat`** *(to uninstall auto-start later: `install_windows.bat --uninstall`)*
- **macOS (Apple Silicon & Intel):** Open Terminal in the repository folder and run:
  ```bash
  chmod +x install_mac.sh
  ./install_mac.sh
  ```
  *(Creates `~/Applications/Indian Stock Terminal.app` + silent LaunchAgent; to uninstall: `./install_mac.sh --uninstall`)*
- **Linux:**
  ```bash
  chmod +x install_linux.sh
  ./install_linux.sh
  ```
  *(Creates a `systemd --user` service + App Menu shortcut; to uninstall: `./install_linux.sh --uninstall`)*

Once installed, open `http://127.0.0.1:8000` (or click the created shortcut) anytime, and pull future code updates directly inside **Terminal Settings → App Updates (GitHub)**.

---

## 2. Manual One-Off Launch & Mobile Wi-Fi Access

If you prefer launching the server manually without auto-start on login:

- **Windows:** Double-click `start_windows.bat`
- **macOS:** `./start_mac.sh`
- **Linux:** `./start_linux.sh`

To view the terminal on your phone over the same Wi-Fi network, pass `--lan` (for example `start_windows.bat --lan` or `./start_mac.sh --lan`) and open the printed `Mobile/Wi-Fi` URL in your phone's browser.

To pin the web UI as a frameless desktop app window:
- **Edge:** `··· Menu → Apps → Install this site as an app`
- **Chrome:** Click the **Install** icon in the address bar
- **macOS Safari:** `File → Add to Dock`

---

## 3. Corporate Networks, Zscaler & Office Laptop Readiness

- **Zscaler / Netskope / Palo Alto SSL Inspection:** On startup, `network_trust.py` hooks Python into the **Windows Certificate Store** / **macOS Keychain** via `truststore` AND builds a merged OS + `certifi` CA bundle for `curl_cffi` (`CURL_CA_BUNDLE`), preventing corporate SSL certificate errors.
- **Corporate Proxy Auto-Detection:** Automatically reads Windows Internet Settings / macOS System Preferences proxy configuration while keeping `127.0.0.1` local.
- **Zero Admin Rights & No Firewall Prompt:** Installs strictly inside your user profile and binds to `127.0.0.1` by default.

---

## 4. Optional: Compiling `.dmg` / `.exe` Binaries (Maintainers Only)

Pre-built `.dmg` and `.exe` files are **not included in the repository**. Maintainers who wish to build and publish standalone desktop binaries under GitHub Releases can run `.github/workflows/release.yml` via GitHub **Actions → Release Build → Run workflow** with a version tag (e.g. `v1.0.0`) or push a `v*` git tag.
