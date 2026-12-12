/**
 * system_ui.js - First-launch disclaimer overlay, bootstrap progress pill,
 * GitHub update banner, Connect AI (MCP) modal, Report Issue modal, and Quit handler.
 */
(function () {
  "use strict";

  const BOOTSTRAP_POLL_MS = 2500;
  const MCP_CLIENT_HINTS = {
    claude: "macOS: ~/Library/Application Support/Claude/claude_desktop_config.json | Windows: %APPDATA%\\Claude\\claude_desktop_config.json",
    cursor: "~/.cursor/mcp.json (or .cursor/mcp.json in your workspace)",
    antigravity: "~/.gemini/antigravity/mcp_config.json",
  };

  let currentPrefs = {
    disclaimer_accepted: false,
    auto_check_updates: true,
    skipped_version: "",
  };
  let currentUpdateInfo = null;
  let cachedSystemInfo = null;
  let activeMcpTab = "claude";
  let currentDiagnostics = null;
  let bootstrapTimer = null;

  function $(id) {
    return document.getElementById(id);
  }

  function refreshIcons() {
    if (window.lucide && typeof window.lucide.createIcons === "function") {
      window.lucide.createIcons();
    }
  }

  async function fetchJson(url, options) {
    const method = String((options && options.method) || "GET").toUpperCase();
    const maxAttempts = method === "GET" ? 3 : 1;
    for (let attempt = 1; attempt <= maxAttempts; attempt++) {
      const resp = await fetch(url, options);
      const ct = (resp.headers.get("content-type") || "").toLowerCase();
      const isHtml = ct.includes("text/html");
      if ((isHtml || resp.status === 502 || resp.status === 503 || resp.status === 504) && attempt < maxAttempts) {
        await new Promise((r) => setTimeout(r, attempt * 1200));
        continue;
      }
      const rawText = await resp.text();
      const trimmed = rawText.trimStart().toLowerCase();
      if (isHtml || trimmed.startsWith("<!doctype") || trimmed.startsWith("<html")) {
        throw new Error("Server is warming up or temporarily unreachable. Please retry in a few seconds.");
      }
      if (!resp.ok) {
        throw new Error(`HTTP ${resp.status} for ${url}`);
      }
      return rawText.trim() ? JSON.parse(rawText) : null;
    }
    throw new Error(`Unable to reach ${url}`);
  }

  async function savePrefs(updates) {
    const updated = await fetchJson("/api/system/prefs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(updates),
    });
    currentPrefs = Object.assign({}, currentPrefs, updated);
    return currentPrefs;
  }

  async function copyToClipboard(text, buttonEl, defaultLabel) {
    if (!text) return;
    let copied = false;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        copied = true;
      }
    } catch (_err) {
      copied = false;
    }

    if (!copied) {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      try {
        copied = document.execCommand("copy");
      } catch (_err) {
        copied = false;
      }
      document.body.removeChild(ta);
    }

    if (buttonEl && copied) {
      const labelSpan = buttonEl.querySelector("span");
      if (labelSpan) {
        labelSpan.textContent = "Copied!";
        setTimeout(() => {
          labelSpan.textContent = defaultLabel;
        }, 1800);
      }
    }
  }

  function showModal(id) {
    const el = $(id);
    if (!el) return;
    el.classList.remove("hidden");
    refreshIcons();
  }

  function hideModal(id) {
    const el = $(id);
    if (!el) return;
    el.classList.add("hidden");
  }

  // ==========================================
  // 1. Overview & Disclaimer Overlay
  // ==========================================
  const LOCAL_DISCLAIMER_KEY = "ist_disclaimer_accepted";

  function isLocallyAccepted() {
    try {
      return localStorage.getItem(LOCAL_DISCLAIMER_KEY) === "1";
    } catch (_err) {
      return false;
    }
  }

  function markLocallyAccepted() {
    try {
      localStorage.setItem(LOCAL_DISCLAIMER_KEY, "1");
    } catch (_err) {
      // Ignore storage quota / private mode errors
    }
  }

  function openDisclaimerModal(_allowClose) {
    const closeBtn = $("closeDisclaimerModalBtn");
    const autoCheckbox = $("disclaimerAutoUpdateCheckbox");
    // Always keep the close (X) button accessible so users are never trapped on small/PWA screens
    if (closeBtn) {
      closeBtn.classList.remove("hidden");
    }
    if (autoCheckbox) {
      autoCheckbox.checked = currentPrefs.auto_check_updates !== false;
    }
    showModal("systemDisclaimerModal");
  }

  async function initPrefsAndDisclaimer() {
    const acceptedLocally = isLocallyAccepted();
    try {
      currentPrefs = await fetchJson("/api/system/prefs");
    } catch (err) {
      console.warn("Failed to load system prefs:", err);
      if (!acceptedLocally) {
        openDisclaimerModal(true);
      }
      return;
    }

    if (currentPrefs.disclaimer_accepted) {
      markLocallyAccepted();
    } else if (!acceptedLocally) {
      openDisclaimerModal(true);
    }
  }

  async function handleAcceptDisclaimer() {
    const autoCheckbox = $("disclaimerAutoUpdateCheckbox");
    const autoCheck = autoCheckbox ? Boolean(autoCheckbox.checked) : true;
    // Close immediately & persist locally so offline/PWA or slow server responses never trap the user
    markLocallyAccepted();
    currentPrefs.disclaimer_accepted = true;
    currentPrefs.auto_check_updates = autoCheck;
    hideModal("systemDisclaimerModal");

    const updateAutoToggle = $("updateAutoCheckToggle");
    if (updateAutoToggle) {
      updateAutoToggle.checked = autoCheck;
    }

    try {
      await savePrefs({
        disclaimer_accepted: true,
        auto_check_updates: autoCheck,
      });
    } catch (err) {
      console.warn("Could not sync disclaimer acceptance to backend (saved locally):", err);
    }

    if (!autoCheck) {
      hideModal("systemUpdateBanner");
    } else if (!currentUpdateInfo) {
      checkForUpdates();
    }
  }

  // ==========================================
  // 2. First-Run Bootstrap Status Polling
  // ==========================================
  function renderBootstrapPill(status) {
    const pill = $("systemBootstrapPill");
    const textEl = $("systemBootstrapText");
    if (!pill || !textEl) return;

    if (status && status.state === "running") {
      const pct = Number.isFinite(Number(status.progress)) ? Number(status.progress) : 0;
      textEl.textContent = `Syncing ${pct}%`;
      pill.title = status.message || "Initializing local market database";
      pill.classList.remove("hidden");
      pill.classList.add("inline-flex");
      return true;
    }

    pill.classList.add("hidden");
    pill.classList.remove("inline-flex");
    return false;
  }

  async function pollBootstrapStatus() {
    try {
      const status = await fetchJson("/api/system/bootstrap-status");
      const stillRunning = renderBootstrapPill(status);
      if (stillRunning) {
        bootstrapTimer = setTimeout(pollBootstrapStatus, BOOTSTRAP_POLL_MS);
      } else if (bootstrapTimer) {
        clearTimeout(bootstrapTimer);
        bootstrapTimer = null;
      }
    } catch (_err) {
      // Non-fatal; stop polling on transient failure
    }
  }

  // ==========================================
  // 3. GitHub Releases Update Banner
  // ==========================================
  function renderUpdateBanner(info) {
    const banner = $("systemUpdateBanner");
    if (!banner || !info || !info.update_available) return;

    currentUpdateInfo = info;
    const versionEl = $("updateBannerVersionText");
    const notesEl = $("updateBannerNotes");
    const downloadEl = $("updateDownloadLink");
    const toggleEl = $("updateAutoCheckToggle");

    if (versionEl) {
      versionEl.textContent = `v${info.latest_version} (current v${info.current_version})`;
    }
    if (notesEl) {
      const firstLine = String(info.release_notes || "")
        .split("\n")
        .map((s) => s.trim())
        .find(Boolean);
      notesEl.textContent = firstLine ? `— ${firstLine.slice(0, 90)}` : "";
    }
    if (downloadEl && info.release_url) {
      downloadEl.href = info.release_url;
    }
    if (toggleEl) {
      toggleEl.checked = info.auto_check_enabled !== false;
    }

    banner.classList.remove("hidden");
    refreshIcons();
  }

  async function checkForUpdates() {
    if (currentPrefs.auto_check_updates === false) return;
    try {
      const info = await fetchJson("/api/system/update-check");
      if (info && info.auto_check_enabled !== false && info.update_available) {
        renderUpdateBanner(info);
      }
    } catch (err) {
      console.debug("Update check skipped:", err);
    }
  }

  // ==========================================
  // 4. Connect AI (MCP) Modal
  // ==========================================
  function buildMcpSnippet(info, clientKey) {
    const serverEntry = {
      command: info.mcp_command || "python3",
      args: Array.isArray(info.mcp_args) ? info.mcp_args : [],
    };
    const payload = {
      mcpServers: {
        "indian-stock-terminal": serverEntry,
      },
    };
    if (clientKey === "antigravity") {
      // Antigravity mcp_config.json uses the same mcpServers schema
      return JSON.stringify(payload, null, 2);
    }
    return JSON.stringify(payload, null, 2);
  }

  function renderMcpTab(tabKey) {
    activeMcpTab = tabKey;
    document.querySelectorAll(".mcp-tab-btn").forEach((btn) => {
      const isActive = btn.getAttribute("data-mcp-tab") === tabKey;
      btn.classList.toggle("bg-white", isActive);
      btn.classList.toggle("dark:bg-slate-900", isActive);
      btn.classList.toggle("text-slate-900", isActive);
      btn.classList.toggle("dark:text-white", isActive);
      btn.classList.toggle("shadow-2xs", isActive);
      btn.classList.toggle("text-slate-500", !isActive);
      btn.classList.toggle("dark:text-slate-400", !isActive);
    });

    const hintEl = $("mcpClientPathHint");
    const codeEl = $("mcpConfigCodeBlock");
    if (hintEl) {
      hintEl.textContent = MCP_CLIENT_HINTS[tabKey] || "";
    }
    if (codeEl && cachedSystemInfo) {
      codeEl.textContent = buildMcpSnippet(cachedSystemInfo, tabKey);
    }
  }

  async function openConnectAiModal() {
    showModal("connectAiModal");
    const metaEl = $("mcpSystemMeta");
    const codeEl = $("mcpConfigCodeBlock");
    try {
      cachedSystemInfo = await fetchJson("/api/system/info");
      if (metaEl) {
        metaEl.textContent = "";
        const lines = [
          `Version: v${cachedSystemInfo.version} (${cachedSystemInfo.os} ${cachedSystemInfo.arch})`,
          `Data Dir: ${cachedSystemInfo.data_dir}`,
          `MCP Command: ${cachedSystemInfo.mcp_command} ${(cachedSystemInfo.mcp_args || []).join(" ")}`.trim(),
        ];
        lines.forEach((line) => {
          const div = document.createElement("div");
          div.textContent = line;
          metaEl.appendChild(div);
        });
      }
      renderMcpTab(activeMcpTab);
    } catch (err) {
      if (metaEl) metaEl.textContent = `Unable to load MCP metadata: ${err.message}`;
      if (codeEl) codeEl.textContent = "";
    }
  }

  // ==========================================
  // 5. Report Issue & Sanitized Diagnostics
  // ==========================================
  function renderDiagnostics(bundle) {
    currentDiagnostics = bundle;
    const previewEl = $("diagnosticsPreview");
    const issueLink = $("openGithubIssueLink");
    const crashAlert = $("reportCrashAlert");
    const crashSummary = $("reportCrashSummary");
    const crashDot = $("reportIssueCrashDot");

    if (crashDot) {
      crashDot.classList.toggle("hidden", !bundle.has_recent_crash);
    }
    if (crashAlert && crashSummary) {
      if (bundle.has_recent_crash && bundle.crash_marker) {
        crashAlert.classList.remove("hidden");
        crashSummary.textContent = `${bundle.crash_marker.error_type || "Error"}: ${bundle.crash_marker.message || ""}`;
      } else {
        crashAlert.classList.add("hidden");
      }
    }
    if (previewEl) {
      previewEl.textContent = bundle.diagnostics_text || "No diagnostics available.";
    }
    if (issueLink && bundle.github_issue_url) {
      issueLink.href = bundle.github_issue_url;
    }
  }

  async function openReportIssueModal() {
    showModal("reportIssueModal");
    const previewEl = $("diagnosticsPreview");
    if (previewEl) previewEl.textContent = "Loading sanitized diagnostics...";
    try {
      const bundle = await fetchJson("/api/system/diagnostics");
      renderDiagnostics(bundle);
    } catch (err) {
      if (previewEl) previewEl.textContent = `Failed to load diagnostics: ${err.message}`;
    }
  }

  async function checkRecentCrashIndicator() {
    try {
      const bundle = await fetchJson("/api/system/diagnostics?tail_lines=10");
      const crashDot = $("reportIssueCrashDot");
      if (crashDot) {
        crashDot.classList.toggle("hidden", !bundle.has_recent_crash);
      }
    } catch (_err) {
      // Ignore on startup
    }
  }

  // ==========================================
  // 6. Quit Terminal
  // ==========================================
  async function handleQuitTerminal() {
    const quitBtn = $("quitTerminalBtn");
    if (quitBtn) quitBtn.disabled = true;
    try {
      await fetch("/api/system/shutdown", { method: "POST" });
    } catch (_err) {
      // Server may close connection immediately while shutting down
    }
    showModal("systemShutdownOverlay");
  }

  // ==========================================
  // 7. In-App GitHub Code Updater (Settings Modal + Left Drawer)
  // ==========================================
  function setSettingsUpdateStatusBanner(text, tone) {
    const targets = [
      { el: $("settingsUpdateStatusMsg"), base: "text-[11px] font-medium px-3 py-2 rounded-xl border" },
      { el: $("drawerUpdateStatusMsg"), base: "text-[10px] font-medium px-2 py-1.5 rounded-lg border" },
    ];
    targets.forEach(({ el, base }) => {
      if (!el) return;
      if (!text) {
        el.classList.add("hidden");
        el.textContent = "";
        return;
      }
      el.textContent = text;
      el.className = base;
      if (tone === "success") {
        el.classList.add("bg-emerald-50", "dark:bg-emerald-950/40", "text-emerald-800", "dark:text-emerald-200", "border-emerald-200", "dark:border-emerald-800/60");
      } else if (tone === "error") {
        el.classList.add("bg-rose-50", "dark:bg-rose-950/40", "text-rose-800", "dark:text-rose-200", "border-rose-200", "dark:border-rose-800/60");
      } else {
        el.classList.add("bg-blue-50", "dark:bg-blue-950/40", "text-blue-800", "dark:text-blue-200", "border-blue-200", "dark:border-blue-800/60");
      }
    });
  }

  function setGithubUpdateButtonsDisabled(checkDisabled, applyDisabled) {
    ["settingsCheckGithubBtn", "drawerCheckGithubBtn"].forEach((id) => {
      const el = $(id);
      if (el && checkDisabled !== undefined) el.disabled = checkDisabled;
    });
    ["settingsApplyGithubBtn", "drawerApplyGithubBtn"].forEach((id) => {
      const el = $(id);
      if (el && applyDisabled !== undefined) el.disabled = applyDisabled;
    });
  }

  async function refreshSettingsCodeUpdateStatus(showCheckingBanner) {
    const badges = [$("settingsUpdateModeBadge"), $("drawerUpdateModeBadge")].filter(Boolean);
    const headline = $("settingsUpdateHeadline");
    const meta = $("settingsUpdateMeta");
    const drawerText = $("drawerUpdateStatusText");
    const applyBtns = [$("settingsApplyGithubBtn"), $("drawerApplyGithubBtn")].filter(Boolean);
    const releaseLinks = [$("settingsGithubReleaseLink"), $("drawerGithubReleaseLink")].filter(Boolean);

    if (badges.length === 0 && !headline && !meta && !drawerText) return;
    setGithubUpdateButtonsDisabled(true, undefined);
    if (showCheckingBanner) {
      setSettingsUpdateStatusBanner("Checking GitHub repository for latest changes...", "info");
    }

    try {
      const info = await fetchJson("/api/system/code-update/status");
      const modeLabels = {
        git: "Git Sync",
        zip: "Source Sync",
        frozen: "Standalone App",
      };
      const badgeLabel = `${modeLabels[info.mode] || "Local"} • v${info.current_version || "1.0.0"}`;
      badges.forEach((b) => { b.textContent = badgeLabel; });

      if (info.mode === "frozen") {
        const headlineText = info.update_available
          ? `New installer v${info.latest_version} available on GitHub`
          : "Standalone desktop app is up to date";
        const metaText = info.note || "Download the latest installer from GitHub Releases to upgrade.";
        if (headline) headline.textContent = headlineText;
        if (meta) meta.textContent = metaText;
        if (drawerText) drawerText.textContent = headlineText;
        applyBtns.forEach((btn) => btn.classList.add("hidden"));
        if (info.release_url && info.release_url.startsWith("https://")) {
          releaseLinks.forEach((link) => {
            link.href = info.release_url;
            link.classList.remove("hidden");
          });
        }
        if (showCheckingBanner) setSettingsUpdateStatusBanner("", "info");
        return;
      }

      applyBtns.forEach((btn) => btn.classList.remove("hidden"));
      releaseLinks.forEach((link) => link.classList.add("hidden"));

      if (info.error) {
        if (headline) headline.textContent = "Unable to reach GitHub right now";
        if (meta) meta.textContent = info.error;
        if (drawerText) drawerText.textContent = info.error;
        setGithubUpdateButtonsDisabled(undefined, true);
        if (showCheckingBanner) setSettingsUpdateStatusBanner(info.error, "error");
        return;
      }

      const localSha = info.local_sha || "not tracked yet";
      const remoteSha = info.remote_sha || "latest";
      const commitSnippet = info.remote_message ? ` — "${info.remote_message}"` : "";

      if (info.update_available) {
        const headlineText = `Update available on branch "${info.branch}"`;
        const metaText = `Local: ${localSha} → GitHub: ${remoteSha}${commitSnippet}`;
        if (headline) headline.textContent = headlineText;
        if (meta) meta.textContent = metaText;
        if (drawerText) drawerText.textContent = `Update ready: ${localSha} → ${remoteSha}`;
        setGithubUpdateButtonsDisabled(undefined, false);
        if (showCheckingBanner) {
          setSettingsUpdateStatusBanner(`New commit ${remoteSha} is ready to install from GitHub.`, "info");
        }
      } else {
        const headlineText = `Up to date on branch "${info.branch}"`;
        const metaText = `Commit ${remoteSha}${commitSnippet}`;
        if (headline) headline.textContent = headlineText;
        if (meta) meta.textContent = metaText;
        if (drawerText) drawerText.textContent = `Up to date (${remoteSha})`;
        setGithubUpdateButtonsDisabled(undefined, false);
        if (showCheckingBanner) {
          setSettingsUpdateStatusBanner("You are already running the latest code from GitHub.", "success");
        }
      }
    } catch (err) {
      badges.forEach((b) => { b.textContent = "Offline"; });
      const errMsg = err.message || "Network error";
      if (headline) headline.textContent = "Could not check GitHub updates";
      if (meta) meta.textContent = errMsg;
      if (drawerText) drawerText.textContent = errMsg;
      if (showCheckingBanner) setSettingsUpdateStatusBanner(errMsg, "error");
    } finally {
      setGithubUpdateButtonsDisabled(false, undefined);
    }
  }

  function waitForServerReconnectAndReload() {
    let attempts = 0;
    const maxAttempts = 40;
    const poll = async () => {
      attempts += 1;
      try {
        const resp = await fetch(`/api/system/info?_t=${Date.now()}`, { cache: "no-store" });
        const ct = (resp.headers.get("content-type") || "").toLowerCase();
        if (resp.ok && ct.includes("application/json")) {
          setSettingsUpdateStatusBanner("Update complete! Reloading terminal...", "success");
          setTimeout(() => window.location.reload(), 450);
          return;
        }
      } catch (_err) {
        // Expected while server restarts
      }
      if (attempts < maxAttempts) {
        setTimeout(poll, 1000);
      } else {
        setSettingsUpdateStatusBanner("Update installed. Please reload this page once the local server starts.", "info");
      }
    };
    setTimeout(poll, 2200);
  }

  async function handleApplyGithubCodeUpdate() {
    setGithubUpdateButtonsDisabled(true, true);
    setSettingsUpdateStatusBanner("Downloading latest code from GitHub and checking dependencies...", "info");

    try {
      const resp = await fetch("/api/system/code-update/apply", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-IST-Action": "update",
        },
        body: JSON.stringify({ restart: true, auto_install_deps: true }),
      });
      const ct = (resp.headers.get("content-type") || "").toLowerCase();
      const rawText = await resp.text();
      let data = { ok: false, error: `HTTP ${resp.status}` };
      if (!ct.includes("text/html") && !rawText.trimStart().toLowerCase().startsWith("<!doctype")) {
        try { data = JSON.parse(rawText); } catch (_e) { /* keep default */ }
      } else {
        data = { ok: false, error: "Server is warming up or temporarily unreachable. Please retry in a few seconds." };
      }

      if (!resp.ok || !data.ok) {
        setSettingsUpdateStatusBanner(data.error || data.detail || `Update failed (HTTP ${resp.status}).`, "error");
        setGithubUpdateButtonsDisabled(false, false);
        return;
      }

      if (data.already_up_to_date || !data.updated) {
        setSettingsUpdateStatusBanner(data.message || "Already running the latest code from GitHub.", "success");
        await refreshSettingsCodeUpdateStatus(false);
        return;
      }

      const depsNote = data.deps_updated ? " (dependencies updated)" : "";
      if (data.restarting) {
        setSettingsUpdateStatusBanner(`${data.message || "Updated from GitHub"}${depsNote} Restarting local server...`, "success");
        waitForServerReconnectAndReload();
      } else {
        setSettingsUpdateStatusBanner(`${data.message || "Updated from GitHub"}${depsNote} Reloading...`, "success");
        setTimeout(() => window.location.reload(), 800);
      }
    } catch (err) {
      setSettingsUpdateStatusBanner(`Update request failed: ${err.message || err}`, "error");
      setGithubUpdateButtonsDisabled(false, false);
    }
  }

  // ==========================================
  // Event Wiring & Startup
  // ==========================================
  function bindEvents() {
    const acceptBtn = $("acceptDisclaimerBtn");
    if (acceptBtn) acceptBtn.addEventListener("click", handleAcceptDisclaimer);

    const openDisclaimerBtn = $("openDisclaimerBtn");
    if (openDisclaimerBtn) {
      openDisclaimerBtn.addEventListener("click", () => openDisclaimerModal(true));
    }

    const closeDisclaimerBtn = $("closeDisclaimerModalBtn");
    if (closeDisclaimerBtn) {
      closeDisclaimerBtn.addEventListener("click", handleAcceptDisclaimer);
    }

    const disclaimerModal = $("systemDisclaimerModal");
    if (disclaimerModal) {
      disclaimerModal.addEventListener("click", (e) => {
        if (e.target === disclaimerModal) {
          handleAcceptDisclaimer();
        }
      });
    }

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        const dm = $("systemDisclaimerModal");
        if (dm && !dm.classList.contains("hidden")) {
          handleAcceptDisclaimer();
        }
      }
    });

    const connectAiBtn = $("connectAiBtn");
    if (connectAiBtn) connectAiBtn.addEventListener("click", openConnectAiModal);

    const closeConnectAiBtn = $("closeConnectAiModalBtn");
    if (closeConnectAiBtn) {
      closeConnectAiBtn.addEventListener("click", () => hideModal("connectAiModal"));
    }

    const connectAiModal = $("connectAiModal");
    if (connectAiModal) {
      connectAiModal.addEventListener("click", () => hideModal("connectAiModal"));
    }

    document.querySelectorAll(".mcp-tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        renderMcpTab(btn.getAttribute("data-mcp-tab") || "claude");
      });
    });

    const copyMcpBtn = $("copyMcpConfigBtn");
    if (copyMcpBtn) {
      copyMcpBtn.addEventListener("click", () => {
        const codeEl = $("mcpConfigCodeBlock");
        copyToClipboard(codeEl ? codeEl.textContent : "", copyMcpBtn, "Copy JSON");
      });
    }

    const reportIssueBtn = $("reportIssueBtn");
    if (reportIssueBtn) reportIssueBtn.addEventListener("click", openReportIssueModal);

    const closeReportBtn = $("closeReportIssueModalBtn");
    if (closeReportBtn) {
      closeReportBtn.addEventListener("click", () => hideModal("reportIssueModal"));
    }

    const reportIssueModal = $("reportIssueModal");
    if (reportIssueModal) {
      reportIssueModal.addEventListener("click", () => hideModal("reportIssueModal"));
    }

    const copyDiagBtn = $("copyDiagnosticsBtn");
    if (copyDiagBtn) {
      copyDiagBtn.addEventListener("click", () => {
        const text = currentDiagnostics ? currentDiagnostics.diagnostics_text : "";
        copyToClipboard(text, copyDiagBtn, "Copy Diagnostics");
      });
    }

    const ackCrashBtn = $("ackCrashMarkerBtn");
    if (ackCrashBtn) {
      ackCrashBtn.addEventListener("click", async () => {
        try {
          await fetchJson("/api/system/diagnostics/ack", { method: "POST" });
          const crashAlert = $("reportCrashAlert");
          const crashDot = $("reportIssueCrashDot");
          if (crashAlert) crashAlert.classList.add("hidden");
          if (crashDot) crashDot.classList.add("hidden");
        } catch (err) {
          console.error("Failed to acknowledge crash marker:", err);
        }
      });
    }

    const updateSkipBtn = $("updateSkipBtn");
    if (updateSkipBtn) {
      updateSkipBtn.addEventListener("click", async () => {
        if (currentUpdateInfo && currentUpdateInfo.latest_version) {
          try {
            await savePrefs({ skipped_version: currentUpdateInfo.latest_version });
          } catch (err) {
            console.error("Failed to skip version:", err);
          }
        }
        hideModal("systemUpdateBanner");
      });
    }

    const updateLaterBtn = $("updateLaterBtn");
    if (updateLaterBtn) {
      updateLaterBtn.addEventListener("click", () => hideModal("systemUpdateBanner"));
    }

    const updateAutoToggle = $("updateAutoCheckToggle");
    if (updateAutoToggle) {
      updateAutoToggle.addEventListener("change", async (e) => {
        const enabled = Boolean(e.target.checked);
        try {
          await savePrefs({ auto_check_updates: enabled });
          if (!enabled) {
            hideModal("systemUpdateBanner");
          }
        } catch (err) {
          console.error("Failed to update auto_check_updates:", err);
        }
      });
    }

    const quitBtn = $("quitTerminalBtn");
    if (quitBtn) quitBtn.addEventListener("click", handleQuitTerminal);

    const terminalSettingsBtn = $("terminalSettingsBtn");
    if (terminalSettingsBtn) {
      terminalSettingsBtn.addEventListener("click", () => {
        refreshSettingsCodeUpdateStatus(false);
      });
    }

    const hamburgerBtn = $("hamburgerBtn");
    if (hamburgerBtn) {
      hamburgerBtn.addEventListener("click", () => {
        refreshSettingsCodeUpdateStatus(false);
      });
    }

    ["settingsCheckGithubBtn", "drawerCheckGithubBtn"].forEach((id) => {
      const btn = $(id);
      if (btn) {
        btn.addEventListener("click", () => refreshSettingsCodeUpdateStatus(true));
      }
    });

    ["settingsApplyGithubBtn", "drawerApplyGithubBtn"].forEach((id) => {
      const btn = $(id);
      if (btn) {
        btn.addEventListener("click", handleApplyGithubCodeUpdate);
      }
    });
  }

  async function initSystemUI() {
    bindEvents();
    refreshIcons();
    await initPrefsAndDisclaimer();
    pollBootstrapStatus();
    if (currentPrefs.disclaimer_accepted) {
      checkForUpdates();
    }
    checkRecentCrashIndicator();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initSystemUI);
  } else {
    initSystemUI();
  }
})();
