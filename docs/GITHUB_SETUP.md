# GitHub Repository Details & First Release Guide

Use these ready-to-copy settings after pushing the repository directly from Google AI Studio to GitHub.

---

## 1. GitHub "About" Section (Copy & Paste)

- **Repository Name:** `Screener-updated-v1.1`
- **Short Description:**
  > 100% free, standalone on-device Indian Stock Terminal (NSE & BSE) — Market Breadth, RSI Radar, Atlas Analytics, Quarterly Results & PEAD, Bulk/Insider Deals, Watchlists & Portfolios. Zero server, zero login, office-laptop friendly.
- **Topics / Tags:**
  `indian-stock-market`, `nse`, `bse`, `stock-screener`, `trading-terminal`, `market-breadth`, `technical-analysis`, `yfinance`, `fastapi`, `python`, `open-source`, `local-first`, `desktop-app`, `mcp`

---

## 2. How to Push Live From AI Studio & Publish Your First Downloads

1. **Push to GitHub via AI Studio:**
   - Click the **GitHub** icon in AI Studio's top toolbar.
   - Connect/select your repository (`dipeshgandhi22/Screener-updated-v1.1`) and push the latest commit.
   - All repository files (`README.md`, `INSTALL.md`, `README_MAC.md`, `LICENSE`, `SECURITY.md`, `CONTRIBUTING.md`, `.github/ISSUE_TEMPLATE/*`, `.github/workflows/release.yml`, and launchers) are pushed automatically.

2. **Update Repository About & Topics:**
   - Open your repo on GitHub → click the gear icon next to **About** (top right) → paste the Description and Topics above → **Save changes**.

3. **Build & Publish Standalone Windows + macOS Downloads (Automatic on `VERSION` bump, or 1-Click):**
   - Whenever `VERSION` changes on `main`, GitHub Actions automatically builds and publishes the `.dmg` and `.exe` Release!
   - You can also trigger it anytime manually: go to **Actions** → **Release Build (macOS Apple Silicon + Intel & Windows x86_64)** → click **Run workflow** (leave tag blank to auto-use `v<VERSION>`).
   - Wait ~5–8 minutes while GitHub builds and automatically publishes your **Releases** page with:
     - `IndianStockTerminal-Windows-Portable.zip` (Office Laptop zero-install)
     - `IndianStockTerminal-Setup.exe` (Windows per-user installer)
     - `IndianStockTerminal-macOS-arm64.dmg` & `Portable.zip` (Apple Silicon)
     - `IndianStockTerminal-macOS-x86_64.dmg` & `Portable.zip` (Intel Mac)
     - `SHA256SUMS.txt` (SHA-256 checksums for IT/security verification)

Once that workflow finishes, every direct download link in `README.md` automatically goes live!
