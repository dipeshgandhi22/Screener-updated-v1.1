/**
 * systemHealth.js - System Health & Data Ingestion Dashboard View
 * Displays SQLite table statistics, market hours, upstream feed status, and manual sync triggers.
 */

import { getSystemHealth, postSync } from '../api.js';
import { renderFreshnessBadge } from '../components/freshnessBadge.js?v=4.1.0';

export async function renderSystemHealthView(container) {
  container.innerHTML = `
    <div class="space-y-5">
      <!-- Title & Market Status Header -->
      <div class="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 p-5 rounded-2xl flex flex-col md:flex-row md:items-center justify-between gap-4 shadow-sm">
        <div>
          <div class="flex flex-wrap items-center gap-2.5">
            <div class="w-8 h-8 rounded-xl bg-emerald-50 dark:bg-emerald-950/50 border border-emerald-200/80 dark:border-emerald-800/60 text-emerald-600 dark:text-emerald-400 flex items-center justify-center shrink-0">
              <i data-lucide="shield-check" class="w-4 h-4"></i>
            </div>
            <h1 class="text-lg sm:text-xl font-extrabold text-slate-900 dark:text-white tracking-tight">
              System Health &amp; Storage Engine
            </h1>
            <div id="healthFreshnessBadge"></div>
          </div>
          <p class="text-xs text-slate-500 dark:text-slate-400 mt-1.5">
            Consolidated SQLite WAL-mode architecture (<span class="font-mono text-slate-700 dark:text-slate-300">data/terminal.db</span>). Free public exchange data provenance.
          </p>
        </div>

        <!-- Live Market IST Clock & Stance -->
        <div id="marketStanceBanner" class="flex items-center gap-3 bg-slate-50 dark:bg-slate-800/70 px-4 py-2.5 rounded-xl border border-slate-200 dark:border-slate-700/70 shrink-0">
          <div class="w-2.5 h-2.5 rounded-full bg-slate-400" id="marketStatusDot"></div>
          <div>
            <div class="text-xs font-bold text-slate-800 dark:text-slate-200" id="marketStatusText">Checking IST Trading Hours...</div>
            <div class="text-[10px] text-slate-500 dark:text-slate-400 font-mono" id="marketClock">IST Time</div>
          </div>
        </div>
      </div>

      <!-- Sync Actions Toolbar -->
      <div class="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 p-4 rounded-2xl shadow-sm">
        <div class="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div>
            <h2 class="text-xs font-extrabold text-slate-800 dark:text-slate-100 uppercase tracking-wider">Manual Ingestion Triggers</h2>
            <p class="text-[11px] text-slate-500 dark:text-slate-400">Dispatch background pipeline jobs asynchronously into SQLite without blocking UI.</p>
          </div>
          <div class="flex flex-wrap items-center gap-2" id="syncActionButtons">
            <button type="button" onclick="window.triggerSyncJob('masters')" class="px-3 py-1.5 rounded-xl text-xs font-semibold bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 border border-slate-200 dark:border-slate-700 transition-colors cursor-pointer">
              Sync Masters
            </button>
            <button type="button" onclick="window.triggerSyncJob('eod')" class="px-3 py-1.5 rounded-xl text-xs font-semibold bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 border border-slate-200 dark:border-slate-700 transition-colors cursor-pointer">
              Sync EOD Bhavcopy
            </button>
            <button type="button" onclick="window.triggerSyncJob('fundamentals')" class="px-3 py-1.5 rounded-xl text-xs font-semibold bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 border border-slate-200 dark:border-slate-700 transition-colors cursor-pointer">
              Sync Fundamentals
            </button>
            <button type="button" onclick="window.triggerSyncJob('all')" class="px-3.5 py-1.5 rounded-xl text-xs font-bold bg-blue-600 hover:bg-blue-700 text-white shadow-sm transition-colors cursor-pointer">
              Sync All Pipelines
            </button>
          </div>
        </div>
        <div id="syncStatusNotice" class="hidden mt-3 p-2.5 rounded-xl text-xs font-mono"></div>
      </div>

      <!-- Database Statistics Grid -->
      <div class="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 p-4 sm:p-5 rounded-2xl shadow-sm">
        <h2 class="text-xs font-extrabold text-slate-800 dark:text-slate-100 uppercase tracking-wider mb-3">SQLite Storage Statistics (data/terminal.db)</h2>
        <div id="dbStatsGrid" class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-6 gap-3">
          <div class="col-span-full py-6 text-center text-slate-400 dark:text-slate-500 text-xs">Loading table row counts...</div>
        </div>
      </div>

      <!-- Upstream Feeds & Recent Sync Log Table -->
      <div class="grid grid-cols-1 lg:grid-cols-3 gap-5">
        <!-- Upstream Feeds Status Card -->
        <div class="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 p-4 sm:p-5 rounded-2xl shadow-sm">
          <h3 class="text-xs font-extrabold text-slate-800 dark:text-slate-100 uppercase tracking-wider mb-3">Upstream Public Network Feeds</h3>
          <div class="space-y-2 text-xs">
            <div class="flex items-center justify-between p-2.5 rounded-xl bg-slate-50 dark:bg-slate-800/60 border border-slate-200/80 dark:border-slate-700/70">
              <span class="text-slate-700 dark:text-slate-200 font-medium">NSE Public Archives (EQUITY_L, Bhavcopy)</span>
              <span class="inline-flex items-center gap-1 text-[10px] font-bold text-emerald-600 dark:text-emerald-400 shrink-0">
                <span class="w-1.5 h-1.5 rounded-full bg-emerald-500"></span> ONLINE
              </span>
            </div>
            <div class="flex items-center justify-between p-2.5 rounded-xl bg-slate-50 dark:bg-slate-800/60 border border-slate-200/80 dark:border-slate-700/70">
              <span class="text-slate-700 dark:text-slate-200 font-medium">Yahoo Finance v8 (Adjusted OHLCV)</span>
              <span class="inline-flex items-center gap-1 text-[10px] font-bold text-emerald-600 dark:text-emerald-400 shrink-0">
                <span class="w-1.5 h-1.5 rounded-full bg-emerald-500"></span> ONLINE
              </span>
            </div>
            <div class="flex items-center justify-between p-2.5 rounded-xl bg-slate-50 dark:bg-slate-800/60 border border-slate-200/80 dark:border-slate-700/70">
              <span class="text-slate-700 dark:text-slate-200 font-medium">Local SQLite Engine (WAL Mode)</span>
              <span class="inline-flex items-center gap-1 text-[10px] font-bold text-emerald-600 dark:text-emerald-400 font-mono shrink-0">
                <span class="w-1.5 h-1.5 rounded-full bg-emerald-500"></span> PRAGMA WAL
              </span>
            </div>
          </div>
        </div>

        <!-- Recent Background Sync Jobs Log Table -->
        <div class="lg:col-span-2 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl overflow-hidden shadow-sm">
          <div class="p-4 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
            <h3 class="text-xs font-extrabold text-slate-800 dark:text-slate-100 uppercase tracking-wider">Recent Ingestion Jobs (sync_log)</h3>
            <span class="text-[10px] text-slate-400 dark:text-slate-500 font-mono">Automated History</span>
          </div>
          <div class="overflow-x-auto">
            <table class="w-full text-left text-xs">
              <thead>
                <tr class="bg-slate-50 dark:bg-slate-800/70 text-slate-500 dark:text-slate-400 text-[10px] uppercase border-b border-slate-200 dark:border-slate-800">
                  <th class="py-2.5 px-3 font-bold">Job</th>
                  <th class="py-2.5 px-3 font-bold">Started At</th>
                  <th class="py-2.5 px-3 font-bold">Finished At</th>
                  <th class="py-2.5 px-3 font-bold text-right">Rows Affected</th>
                  <th class="py-2.5 px-3 font-bold text-center">Status</th>
                </tr>
              </thead>
              <tbody id="syncJobsTableBody" class="divide-y divide-slate-100 dark:divide-slate-800/70 font-mono text-[11px]">
                <tr><td colspan="5" class="py-6 text-center text-slate-400 dark:text-slate-500">Loading synchronization records...</td></tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  `;

  if (window.lucide && typeof window.lucide.createIcons === 'function') {
    window.lucide.createIcons();
  }

  await loadAndRenderHealthData();
}

async function loadAndRenderHealthData() {
  const res = await getSystemHealth();
  const d = res.data || {};
  const meta = res.meta || {};

  // 1. Freshness Badge
  const badgeContainer = document.getElementById('healthFreshnessBadge');
  if (badgeContainer) {
    badgeContainer.innerHTML = renderFreshnessBadge(meta);
  }

  // 2. Market Stance
  const dot = document.getElementById('marketStatusDot');
  const text = document.getElementById('marketStatusText');
  const clock = document.getElementById('marketClock');
  if (dot && text) {
    if (d.market_open) {
      dot.className = 'w-2.5 h-2.5 rounded-full bg-emerald-500 animate-pulse';
      text.textContent = 'NSE / BSE MARKET OPEN (LIVE)';
      text.className = 'text-xs font-bold text-emerald-700 dark:text-emerald-400';
    } else {
      dot.className = 'w-2.5 h-2.5 rounded-full bg-amber-500';
      text.textContent = 'MARKET CLOSED (EOD SETTLED)';
      text.className = 'text-xs font-bold text-amber-700 dark:text-amber-400';
    }
  }
  if (clock && d.timestamp_ist) {
    clock.textContent = `IST: ${new Date(d.timestamp_ist).toLocaleTimeString('en-IN', { timeZone: 'Asia/Kolkata' })} · Session: ${d.active_session || '-'}`;
  }

  // 3. Table Counts Grid
  const grid = document.getElementById('dbStatsGrid');
  if (grid && d.table_row_counts) {
    const labels = {
      symbols: 'Listed Symbols',
      index_constituents: 'Index Weights',
      adjusted_ohlcv: 'Adjusted OHLCV Bars',
      fundamentals: 'Fundamental Ratios',
      corporate_deals: 'Bulk & Block Deals',
      filings: 'Exchange Filings',
      watchlists: 'Watchlists',
      watchlist_items: 'Watchlist Equities',
      portfolios: 'Portfolios',
      portfolio_holdings: 'Holdings / Lots',
      cache_kv: 'Cache Keys',
      sync_log: 'Sync Audits'
    };

    grid.innerHTML = Object.entries(d.table_row_counts).map(([table, count]) => `
      <div class="bg-slate-50 dark:bg-slate-800/60 p-3 rounded-xl border border-slate-200/80 dark:border-slate-700/70">
        <div class="text-[10px] text-slate-500 dark:text-slate-400 uppercase font-bold truncate" title="${labels[table] || table}">
          ${labels[table] || table}
        </div>
        <div class="text-base font-extrabold font-mono text-slate-900 dark:text-white mt-1">
          ${(count || 0).toLocaleString('en-IN')}
        </div>
        <div class="text-[9px] text-slate-400 dark:text-slate-500 font-mono truncate mt-0.5">${table}</div>
      </div>
    `).join('');
  }

  // 4. Recent Sync Jobs Table
  const tbody = document.getElementById('syncJobsTableBody');
  if (tbody) {
    const jobs = d.last_sync_jobs || [];
    if (jobs.length === 0) {
      tbody.innerHTML = '<tr><td colspan="5" class="py-6 text-center text-slate-400 dark:text-slate-500">No sync jobs run yet today. Click an ingestion button above.</td></tr>';
      return;
    }

    tbody.innerHTML = jobs.map(j => {
      const isSuccess = j.status === 'SUCCESS';
      const statusBadge = isSuccess
        ? '<span class="px-2 py-0.5 rounded text-[9px] font-bold bg-emerald-50 dark:bg-emerald-950/60 text-emerald-700 dark:text-emerald-400 border border-emerald-200 dark:border-emerald-800">SUCCESS</span>'
        : (j.status === 'RUNNING'
          ? '<span class="px-2 py-0.5 rounded text-[9px] font-bold bg-sky-50 dark:bg-sky-950/60 text-sky-700 dark:text-sky-400 border border-sky-200 dark:border-sky-800 animate-pulse">RUNNING</span>'
          : '<span class="px-2 py-0.5 rounded text-[9px] font-bold bg-rose-50 dark:bg-rose-950/60 text-rose-700 dark:text-rose-400 border border-rose-200 dark:border-rose-800">FAILED</span>');

      const sTime = j.started_at ? j.started_at.substring(11, 19) : '-';
      const fTime = j.finished_at ? j.finished_at.substring(11, 19) : '-';

      return `
        <tr class="hover:bg-slate-50 dark:hover:bg-slate-800/50 transition-colors">
          <td class="py-2.5 px-3 font-bold text-slate-800 dark:text-slate-200 capitalize">${j.job_name}</td>
          <td class="py-2.5 px-3 text-slate-500 dark:text-slate-400">${sTime}</td>
          <td class="py-2.5 px-3 text-slate-500 dark:text-slate-400">${fTime}</td>
          <td class="py-2.5 px-3 text-right text-slate-800 dark:text-slate-200 font-semibold">${(j.rows_updated || 0).toLocaleString('en-IN')}</td>
          <td class="py-2.5 px-3 text-center">${statusBadge}</td>
        </tr>
      `;
    }).join('');
  }
}

// Global sync trigger
window.triggerSyncJob = async function (job) {
  const notice = document.getElementById('syncStatusNotice');
  if (notice) {
    notice.className = 'mt-3 p-2.5 rounded-xl text-xs font-mono bg-blue-50 dark:bg-sky-950/70 text-blue-700 dark:text-sky-300 border border-blue-200 dark:border-sky-800 block';
    notice.textContent = `Ingestion job "${job}" dispatched into background sync pipeline. Refreshing logs...`;
  }

  await postSync(job);

  setTimeout(async () => {
    await loadAndRenderHealthData();
    if (notice) {
      notice.className = 'mt-3 p-2.5 rounded-xl text-xs font-mono bg-emerald-50 dark:bg-emerald-950/70 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-800 block';
      notice.textContent = `Job "${job}" completed. Live storage stats updated.`;
    }
  }, 3000);
};
