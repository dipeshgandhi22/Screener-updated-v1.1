# Indian Stock Terminal — Standalone On-Device Installation Guide

**100% Standalone & Private:** Indian Stock Terminal runs entirely on your own computer. There is no hosted server—all watchlists, portfolios, and SQLite market databases are stored locally on your device, and market data is pulled directly from NSE, BSE, and Yahoo Finance.

---

## 1. Pre-Built Standalone Downloads (Recommended — No Python Needed)

Download from the **GitHub Releases** page (all releases include `SHA256SUMS.txt` for IT/security verification):

### Windows (Personal & Office Laptops — No Admin Rights Needed)
- **Portable ZIP (Best for Office Laptops):** Download `IndianStockTerminal-Windows-Portable.zip`, right-click → **Extract All** into any folder (e.g. `Documents` or `Desktop`), and double-click **`IndianStockTerminal.exe`**. Zero installer wizard, zero admin password, zero registry changes.
- **Standard Installer:** Download and run `IndianStockTerminal-Setup.exe` (installs strictly into `%LOCALAPPDATA%\Programs\IndianStockTerminal` with no admin prompt).

### macOS (Apple Silicon & Intel)
- **Apple Silicon (M1 / M2 / M3 / M4):** Download `IndianStockTerminal-macOS-arm64.dmg` or `IndianStockTerminal-macOS-arm64-Portable.zip`.
- **Intel Macs:** Download `IndianStockTerminal-macOS-x86_64.dmg` or `IndianStockTerminal-macOS-x86_64-Portable.zip`.

---

## 2. Corporate Networks, Zscaler & Antivirus Readiness

Built-in protections included in every standalone build:
- **Zscaler / Netskope / Palo Alto SSL Inspection:** On startup, `network_trust.py` hooks Python into the **Windows Certificate Store** / **macOS Keychain** via `truststore` AND builds a merged OS + `certifi` CA bundle for `curl_cffi` (`CURL_CA_BUNDLE`), preventing corporate SSL certificate errors.
- **Corporate Proxy Auto-Detection:** Automatically reads Windows Internet Settings / macOS System Preferences proxy configuration while keeping `127.0.0.1` local.
- **Antivirus-Friendly Packaging:** Uses `onedir` layout (no temp-folder self-extraction), disables UPX packing, binds strictly to `127.0.0.1` (no Windows Firewall popup), embeds full Windows PE version metadata (`version_info.txt`), and publishes `SHA256SUMS.txt`.

*(Note for Maintainers: For zero Windows SmartScreen / macOS Gatekeeper prompts on strictly locked-down office laptops, add Windows Code Signing—such as SignPath.io free for open source or Azure Trusted Signing—and Apple Developer ID notarization secrets to GitHub Actions.)*

---

## 3. 1-Time Setup From Source (Auto-Starts Silently on Login — Zero Admin Rights)

Run the one-time setup script **once** so you never have to manually launch a `.bat` or `.sh` file again. It installs Python 3.11 + dependencies, enables silent login auto-start (no Terminal/CMD window), and creates a clickable Desktop/App icon:

- **Windows 10 / 11:** Double-click **`install_windows.bat`** *(to uninstall auto-start: `install_windows.bat --uninstall`)*
- **macOS:** `chmod +x install_mac.sh && ./install_mac.sh` *(creates `~/Applications/Indian Stock Terminal.app` + LaunchAgent; to uninstall: `./install_mac.sh --uninstall`)*
- **Linux:** `chmod +x install_linux.sh && ./install_linux.sh` *(creates `systemd --user` service + App Menu shortcut; to uninstall: `./install_linux.sh --uninstall`)*

*(For manual one-off runs without login auto-start, use `start_windows.bat`, `./start_mac.sh`, or `./start_linux.sh`. Add `--lan` to share over local Wi-Fi with your phone.)*
