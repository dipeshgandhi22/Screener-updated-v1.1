# Contributing to Indian Stock Terminal

Contributions, bug reports, and improvements are welcome!

## Local Development Setup

1. Clone your fork and start the terminal locally:
   - **macOS:** `./start_mac.sh`
   - **Windows:** `start_windows.bat`
   - **Linux:** `./start_linux.sh`
2. Or create a manual Python 3.11 virtual environment:
   ```bash
   python3.11 -m venv .venv
   source .venv/bin/activate   # Windows: .venv\Scripts\activate
   pip install -r requirements.txt
   python run.py
   ```
3. To keep databases in the repo directory during local development (ignored by `.gitignore`), set `IST_DEV_LOCAL=1`.

## Code & Packaging Guidelines

- **Keep it 100% standalone:** Never require external hosted servers, user logins, or paid API keys for core features.
- **No personal data in commits:** `.gitignore` excludes `*.db`, `data/`, `watchlists.json`, and `portfolios.json`. Verify `git status` before opening a PR.
- **PyInstaller parity:** If you add a new Python module or pip dependency, add it to `requirements.txt` and `hiddenimports` in both `IndianStockTerminal.win.spec` and `IndianStockTerminal.mac.spec`.
- **Corporate network safety:** Avoid disabling TLS verification (`verify=False`). Let `network_trust.py` handle OS certificate stores and proxies cleanly.

## Cutting a Release

1. Update the version string in `VERSION` (and `version_info.txt` if changing major/minor numbers).
2. Commit and push a matching Git tag (e.g. `git tag v1.0.0 && git push origin v1.0.0`).
3. GitHub Actions automatically builds Windows (`Setup.exe` + `Portable.zip`), macOS (`arm64` + `x86_64` `.dmg` & `Portable.zip`), and `SHA256SUMS.txt` and publishes the GitHub Release.
