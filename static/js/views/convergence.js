/**
 * convergence.js - Idea Convergence Screener View
 * Displays Ranked Sector Momentum Heatmap & Stock Convergence Matrix with transparent 4-pillar breakdown.
 */

import { getIdeaConvergence } from '../api.js';
import { renderFreshnessBadge, renderMetricWithFallback } from '../components/freshnessBadge.js?v=4.1.0';
import { state } from '../state.js';

function esc(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

export async function renderConvergenceView(container) {
  container.innerHTML = `
    <div class="space-y-5">
      <!-- Header & Freshness Banner -->
      <div class="flex flex-col md:flex-row md:items-center justify-between gap-4 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 p-4 sm:p-5 rounded-2xl shadow-sm">
        <div>
          <div class="flex flex-wrap items-center gap-2.5">
            <div class="w-8 h-8 rounded-xl bg-amber-50 dark:bg-amber-950/50 border border-amber-200/80 dark:border-amber-800/60 text-amber-600 dark:text-amber-400 flex items-center justify-center shrink-0">
              <i data-lucide="zap" class="w-4 h-4"></i>
            </div>
            <h1 class="text-lg sm:text-xl font-extrabold text-slate-900 dark:text-white tracking-tight">
              Idea Convergence Screener
            </h1>
            <button type="button" data-tool-guide="convergence" aria-label="How to read Idea Convergence Screener" title="How to read &amp; use this tool"
              class="tool-guide-btn inline-flex items-center justify-center w-6 h-6 rounded-full border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-slate-500 dark:text-slate-400 hover:text-blue-600 dark:hover:text-blue-400 hover:border-blue-300 dark:hover:border-blue-700 transition-colors cursor-pointer shrink-0">
              <i data-lucide="info" class="w-3.5 h-3.5"></i>
            </button>
            <div id="convergenceFreshnessBadge"></div>
          </div>
          <p class="text-xs text-slate-500 dark:text-slate-400 mt-1.5">
            Multi-factor synthesis uniting
            <span class="text-amber-600 dark:text-amber-400 font-semibold">Sector Momentum</span>,
            <span class="text-blue-600 dark:text-sky-400 font-semibold">Price &amp; Delivery</span>,
            <span class="text-purple-600 dark:text-purple-400 font-semibold">Smart Money Deals</span>, and
            <span class="text-emerald-600 dark:text-emerald-400 font-semibold">Valuation Guardrails</span> (25% each).
          </p>
        </div>

        <!-- Multi-Pillar Legend -->
        <div class="flex flex-wrap items-center gap-2.5 text-[11px] font-semibold bg-slate-50 dark:bg-slate-800/70 px-3.5 py-2 rounded-xl border border-slate-200 dark:border-slate-700/70 shrink-0">
          <span class="inline-flex items-center gap-1.5 text-amber-700 dark:text-amber-400"><span class="w-2 h-2 rounded-full bg-amber-500"></span>Sector 25%</span>
          <span class="inline-flex items-center gap-1.5 text-blue-700 dark:text-sky-400"><span class="w-2 h-2 rounded-full bg-blue-500 dark:bg-sky-500"></span>Price/Vol 25%</span>
          <span class="inline-flex items-center gap-1.5 text-purple-700 dark:text-purple-400"><span class="w-2 h-2 rounded-full bg-purple-500"></span>Smart Money 25%</span>
          <span class="inline-flex items-center gap-1.5 text-emerald-700 dark:text-emerald-400"><span class="w-2 h-2 rounded-full bg-emerald-500"></span>Valuation 25%</span>
        </div>
      </div>

      <!-- Filter Controls Toolbar -->
      <div class="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 p-4 rounded-2xl shadow-sm flex flex-wrap items-center justify-between gap-3">
        <div class="flex flex-wrap items-center gap-3 text-xs">
          <!-- Sector Dropdown (Custom Sectors) -->
          <div class="flex items-center gap-2">
            <span class="text-slate-500 dark:text-slate-400 font-bold text-[11px] uppercase tracking-wider">Custom Sector</span>
            <select id="convSectorSelect" class="bg-slate-50 dark:bg-slate-800 text-slate-800 dark:text-slate-100 border border-slate-200 dark:border-slate-700 rounded-xl px-3 py-1.5 text-xs font-semibold focus:outline-none focus:ring-2 focus:ring-blue-500/30 focus:border-blue-500 cursor-pointer">
              <option value="all">All Custom Sectors</option>
            </select>
          </div>

          <!-- Segment Toggle -->
          <div class="flex items-center gap-1 bg-slate-100 dark:bg-slate-800/80 p-1 rounded-xl border border-slate-200/80 dark:border-slate-700/70">
            <button type="button" class="conv-seg-btn px-2.5 py-1 rounded-lg text-xs font-bold bg-blue-600 text-white shadow-xs transition-colors cursor-pointer" data-seg="">All</button>
            <button type="button" class="conv-seg-btn px-2.5 py-1 rounded-lg text-xs font-semibold text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white transition-colors cursor-pointer" data-seg="MAINBOARD">Mainboard</button>
            <button type="button" class="conv-seg-btn px-2.5 py-1 rounded-lg text-xs font-semibold text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white transition-colors cursor-pointer" data-seg="SME">SME</button>
          </div>

          <!-- Market Cap Bucket Pills -->
          <div class="flex flex-wrap items-center gap-1 bg-slate-100 dark:bg-slate-800/80 p-1 rounded-xl border border-slate-200/80 dark:border-slate-700/70">
            <button type="button" class="conv-mcap-btn px-2.5 py-1 rounded-lg text-xs font-bold bg-blue-600 text-white shadow-xs transition-colors cursor-pointer" data-mcap="">All Caps</button>
            <button type="button" class="conv-mcap-btn px-2.5 py-1 rounded-lg text-xs font-semibold text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white transition-colors cursor-pointer" data-mcap="LARGE">Large</button>
            <button type="button" class="conv-mcap-btn px-2.5 py-1 rounded-lg text-xs font-semibold text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white transition-colors cursor-pointer" data-mcap="MID">Mid</button>
            <button type="button" class="conv-mcap-btn px-2.5 py-1 rounded-lg text-xs font-semibold text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white transition-colors cursor-pointer" data-mcap="SMALL">Small</button>
            <button type="button" class="conv-mcap-btn px-2.5 py-1 rounded-lg text-xs font-semibold text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white transition-colors cursor-pointer" data-mcap="MICRO">Micro</button>
          </div>
        </div>

        <!-- Min Score Slider -->
        <div class="flex items-center gap-2.5 text-xs bg-slate-50 dark:bg-slate-800/60 px-3 py-1.5 rounded-xl border border-slate-200 dark:border-slate-700/70">
          <span class="text-slate-500 dark:text-slate-400 font-bold text-[11px] uppercase tracking-wider">Min Score</span>
          <input type="range" id="convMinScoreSlider" min="0" max="80" step="5" value="${state.convergence.min_score}" class="w-28 accent-blue-600 cursor-pointer">
          <span id="convMinScoreVal" class="font-mono text-blue-600 dark:text-blue-400 font-bold text-xs w-6 text-right">${state.convergence.min_score}</span>
        </div>
      </div>

      <!-- Compact 4-Card Convergence Overview Strip -->
      <div id="convOverviewStrip" class="grid grid-cols-2 lg:grid-cols-4 gap-3">
        <div class="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 p-3.5 rounded-xl shadow-2xs">
          <div class="text-[11px] font-semibold text-slate-500 dark:text-slate-400">Converging Equities</div>
          <div id="convOvCount" class="text-xl font-bold font-mono tabular-nums text-slate-900 dark:text-white mt-0.5">—</div>
          <div class="text-[11px] text-slate-400 dark:text-slate-500 mt-0.5">Passing score threshold</div>
        </div>
        <div class="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 p-3.5 rounded-xl shadow-2xs">
          <div class="text-[11px] font-semibold text-slate-500 dark:text-slate-400">Leading Custom Sector</div>
          <div id="convOvTopSector" class="text-sm font-bold text-slate-900 dark:text-white mt-1 truncate">—</div>
          <div id="convOvTopSectorMeta" class="text-[11px] text-emerald-600 dark:text-emerald-400 font-mono tabular-nums mt-0.5">—</div>
        </div>
        <div class="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 p-3.5 rounded-xl shadow-2xs">
          <div class="text-[11px] font-semibold text-slate-500 dark:text-slate-400">Stage 2 Uptrend Share</div>
          <div id="convOvStage2" class="text-xl font-bold font-mono tabular-nums text-emerald-600 dark:text-emerald-400 mt-0.5">—</div>
          <div class="text-[11px] text-slate-400 dark:text-slate-500 mt-0.5">Weinstein Stage 2 aligned</div>
        </div>
        <div class="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 p-3.5 rounded-xl shadow-2xs">
          <div class="text-[11px] font-semibold text-slate-500 dark:text-slate-400">Scanner Confluence</div>
          <div id="convOvScans" class="text-xl font-bold font-mono tabular-nums text-blue-600 dark:text-blue-400 mt-0.5">—</div>
          <div class="text-[11px] text-slate-400 dark:text-slate-500 mt-0.5">Active Ready Scanners setups</div>
        </div>
      </div>

      <!-- Custom Sector Momentum Heatmap -->
      <div class="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 p-4 sm:p-5 rounded-2xl shadow-sm">
        <div class="flex flex-wrap items-center justify-between gap-2 mb-3.5">
          <h2 class="text-xs font-extrabold text-slate-800 dark:text-slate-100 uppercase tracking-wider flex items-center gap-2">
            <i data-lucide="flame" class="w-4 h-4 text-amber-500"></i>
            <span>Custom Sector Momentum Heatmap</span>
            <span class="text-[11px] font-medium normal-case text-slate-400 dark:text-slate-500">(Equal-Weighted Custom Sector Participation)</span>
          </h2>
          <div class="flex items-center gap-3">
            <button type="button" onclick="if(window.switchView)window.switchView('sectorTracker')" class="text-[11px] font-semibold text-blue-600 dark:text-blue-400 hover:underline cursor-pointer">Open Custom Sector Tracker &rarr;</button>
            <span class="text-[11px] text-slate-500 dark:text-slate-400" id="convHeatmapSubtitle">Click any sector card to filter constituent equities</span>
          </div>
        </div>
        <div id="convSectorHeatmap" class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-6 gap-2.5">
          <div class="col-span-full py-8 text-center text-slate-400 dark:text-slate-500 text-xs">Loading custom sector momentum matrix...</div>
        </div>
      </div>

      <!-- Stock Convergence Matrix Table -->
      <div class="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl overflow-hidden shadow-sm">
        <div class="p-4 sm:px-5 border-b border-slate-200 dark:border-slate-800 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 class="text-sm font-extrabold text-slate-900 dark:text-white flex items-center gap-2">
              <i data-lucide="crosshair" class="w-4 h-4 text-blue-600 dark:text-blue-400"></i>
              <span>Top Idea Convergence Equities</span>
            </h3>
            <span class="text-xs text-slate-500 dark:text-slate-400" id="convTableCount">Computing cross-factor intersections...</span>
          </div>
          <span class="text-[10px] text-slate-500 dark:text-slate-400 font-mono px-2.5 py-1 rounded-lg bg-slate-100 dark:bg-slate-800 border border-slate-200/80 dark:border-slate-700/70">
            100% Free Public Market Data
          </span>
        </div>

        <div class="overflow-x-auto">
          <table class="w-full text-left border-collapse" id="convStockTable">
            <thead>
              <tr class="bg-slate-50 dark:bg-slate-800/70 text-slate-500 dark:text-slate-400 text-[10px] uppercase tracking-wider border-b border-slate-200 dark:border-slate-800">
                <th class="py-3 px-4 font-bold">Symbol &amp; Company</th>
                <th class="py-3 px-3 font-bold">Sector / Segment</th>
                <th class="py-3 px-3 font-bold text-right">CMP (&#8377;)</th>
                <th class="py-3 px-3 font-bold text-right">Mcap (Cr)</th>
                <th class="py-3 px-4 font-bold text-center">Convergence Score</th>
                <th class="py-3 px-4 font-bold">Pillar Breakdown (25% each)</th>
                <th class="py-3 px-4 font-bold text-right">Underlying Metrics</th>
                <th class="py-3 px-3 font-bold text-center">Filing</th>
              </tr>
            </thead>
            <tbody id="convStockTableBody" class="divide-y divide-slate-100 dark:divide-slate-800/70 text-xs">
              <tr><td colspan="8" class="py-12 text-center text-slate-400 dark:text-slate-500 text-xs">Loading convergence data...</td></tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  `;

  if (window.lucide && typeof window.lucide.createIcons === 'function') {
    window.lucide.createIcons();
  }

  // Restore active filter styling if user navigated back to Convergence
  syncActivePillButtons(container);

  // Attach event handlers
  setupConvergenceEvents(container);

  // Initial load
  await loadAndRenderConvergenceData();
}

function syncActivePillButtons(container) {
  const activeCls = 'px-2.5 py-1 rounded-lg text-xs font-bold bg-blue-600 text-white shadow-xs transition-colors cursor-pointer';
  const inactiveCls = 'px-2.5 py-1 rounded-lg text-xs font-semibold text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white transition-colors cursor-pointer';

  container.querySelectorAll('.conv-seg-btn').forEach(btn => {
    const isAct = (btn.dataset.seg || '') === (state.convergence.segment || '');
    btn.className = `conv-seg-btn ${isAct ? activeCls : inactiveCls}`;
  });
  container.querySelectorAll('.conv-mcap-btn').forEach(btn => {
    const isAct = (btn.dataset.mcap || '') === (state.convergence.mcap_bucket || '');
    btn.className = `conv-mcap-btn ${isAct ? activeCls : inactiveCls}`;
  });
}

function setupConvergenceEvents(container) {
  const sectorSelect = container.querySelector('#convSectorSelect');
  const slider = container.querySelector('#convMinScoreSlider');
  const sliderVal = container.querySelector('#convMinScoreVal');

  sectorSelect.addEventListener('change', (e) => {
    state.convergence.sector = e.target.value;
    loadAndRenderConvergenceData();
  });

  slider.addEventListener('input', (e) => {
    sliderVal.textContent = e.target.value;
  });
  slider.addEventListener('change', (e) => {
    state.convergence.min_score = parseFloat(e.target.value);
    loadAndRenderConvergenceData();
  });

  container.querySelectorAll('.conv-seg-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      state.convergence.segment = btn.dataset.seg;
      syncActivePillButtons(container);
      loadAndRenderConvergenceData();
    });
  });

  container.querySelectorAll('.conv-mcap-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      state.convergence.mcap_bucket = btn.dataset.mcap;
      syncActivePillButtons(container);
      loadAndRenderConvergenceData();
    });
  });
}

async function loadAndRenderConvergenceData() {
  const badgeContainer = document.getElementById('convergenceFreshnessBadge');
  const heatmapContainer = document.getElementById('convSectorHeatmap');
  const tableBody = document.getElementById('convStockTableBody');
  const countLabel = document.getElementById('convTableCount');
  const sectorSelect = document.getElementById('convSectorSelect');

  const res = await getIdeaConvergence({
    sector: state.convergence.sector !== 'all' ? state.convergence.sector : '',
    segment: state.convergence.segment,
    mcap_bucket: state.convergence.mcap_bucket,
    min_score: state.convergence.min_score
  });

  const data = res.data || {};
  const meta = res.meta || {};

  // 1. Render Freshness Badge
  if (badgeContainer) {
    badgeContainer.innerHTML = renderFreshnessBadge(meta);
  }

  // 2. Populate Custom Sector Dropdown if empty
  if (sectorSelect && sectorSelect.options.length <= 1) {
    const heatMapCounts = new Map((data.sector_heatmap || []).map(sec => [sec.sector, sec.stock_count]));
    const customList = Array.isArray(data.custom_sectors) && data.custom_sectors.length > 0
      ? data.custom_sectors
      : (data.sector_heatmap || []).map(sec => sec.sector);
    customList.forEach(secName => {
      if (!secName) return;
      const opt = document.createElement('option');
      opt.value = secName;
      const cnt = heatMapCounts.get(secName);
      opt.textContent = cnt ? `${secName} (${cnt})` : secName;
      sectorSelect.appendChild(opt);
    });
    if (state.convergence.sector !== 'all') {
      sectorSelect.value = state.convergence.sector;
    }
  }

  // 3. Render Sector Heatmap Cards
  if (heatmapContainer && data.sector_heatmap) {
    heatmapContainer.innerHTML = data.sector_heatmap.map(sec => {
      const isSelected = state.convergence.sector === sec.sector;
      const hasScore = sec.score !== null && sec.score !== undefined;
      const scoreColor = !hasScore
        ? 'text-slate-400 dark:text-slate-500'
        : (sec.score >= 18
          ? 'text-emerald-600 dark:text-emerald-400'
          : (sec.score >= 12 ? 'text-blue-600 dark:text-sky-400' : 'text-amber-600 dark:text-amber-400'));

      const cardStyle = isSelected
        ? 'border-blue-500 dark:border-blue-400 bg-blue-50/70 dark:bg-blue-950/30 shadow-sm ring-1 ring-blue-500/40'
        : 'border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-800/50 hover:border-blue-300 dark:hover:border-slate-700 hover:bg-white dark:hover:bg-slate-800/80';

      const safeSector = esc(sec.sector);
      const jsSector = String(sec.sector || '').replace(/\\/g, '\\\\').replace(/'/g, "\\'");

      return `
        <div class="p-3 rounded-xl border ${cardStyle} cursor-pointer transition-all flex flex-col justify-between"
             onclick="window.selectConvergenceSector('${jsSector}')">
          <div>
            <div class="flex items-center justify-between gap-1.5 text-xs font-bold text-slate-900 dark:text-slate-100">
              <span class="truncate" title="${safeSector}">${safeSector}</span>
              <span class="${scoreColor} font-mono shrink-0">${hasScore ? sec.score : 'N/A'}</span>
            </div>
            <div class="mt-2 text-[10px] text-slate-500 dark:text-slate-400 space-y-0.5">
              <div class="flex justify-between">
                <span>Breadth (&gt;50D):</span>
                <span class="font-mono text-slate-800 dark:text-slate-200 font-semibold">${sec.breadth_pct !== null && sec.breadth_pct !== undefined ? `${sec.breadth_pct}%` : 'N/A'}</span>
              </div>
              <div class="flex justify-between">
                <span>Wilder RSI:</span>
                <span class="font-mono text-slate-800 dark:text-slate-200 font-semibold">${sec.avg_rsi !== null && sec.avg_rsi !== undefined ? sec.avg_rsi : 'N/A'}</span>
              </div>
            </div>
          </div>
          <div class="mt-2 pt-2 border-t border-slate-200/80 dark:border-slate-700/70 flex items-center justify-between text-[10px] text-slate-500 dark:text-slate-400">
            <span>${sec.stock_count} Stocks</span>
            <span class="text-blue-600 dark:text-blue-400 font-semibold">${isSelected ? 'Selected ✓' : 'Filter →'}</span>
          </div>
        </div>
      `;
    }).join('');
  }

  // 4. Populate 4-Card Overview Strip + Render Stocks Table
  const stocks = data.stocks || [];
  const ovCount = document.getElementById('convOvCount');
  const ovTopSec = document.getElementById('convOvTopSector');
  const ovTopMeta = document.getElementById('convOvTopSectorMeta');
  const ovStage2 = document.getElementById('convOvStage2');
  const ovScans = document.getElementById('convOvScans');
  if (ovCount) ovCount.textContent = `${stocks.length} / ${data.total_count || stocks.length}`;
  if (ovTopSec && data.sector_heatmap?.length) {
    const lead = data.sector_heatmap[0];
    ovTopSec.textContent = lead.sector || '—';
    ovTopSec.title = lead.sector || '';
    if (ovTopMeta) {
      ovTopMeta.textContent = `Score ${lead.score ?? 'N/A'} · Breadth ${lead.breadth_pct ?? 'N/A'}%`;
    }
  }
  if (ovStage2) {
    const s2Count = stocks.filter(st => Number(st.weinstein_stage) === 2).length;
    const s2Pct = stocks.length ? Math.round((s2Count / stocks.length) * 100) : 0;
    ovStage2.textContent = stocks.length ? `${s2Count} (${s2Pct}%)` : '—';
  }
  if (ovScans) {
    const scanHits = stocks.filter(st => Number(st.active_scans_count || 0) > 0).length;
    ovScans.textContent = stocks.length ? `${scanHits} Equities` : '—';
  }

  if (tableBody) {
    if (countLabel) {
      countLabel.textContent = `Showing ${stocks.length} of ${data.total_count || stocks.length} converging equities (Min Score: ${state.convergence.min_score})`;
    }

    if (stocks.length === 0) {
      tableBody.innerHTML = `
        <tr>
          <td colspan="8" class="py-12 text-center text-slate-500 dark:text-slate-400 text-xs">
            No stocks meet the convergence score threshold (&ge; ${state.convergence.min_score}). Try lowering the slider or choosing "All Custom Sectors".
          </td>
        </tr>
      `;
      return;
    }

    tableBody.innerHTML = stocks.map(stock => {
      const p = stock.pillar_scores || {};
      const u = stock.underlying_metrics || {};
      const cov = stock.coverage || {};
      const score = stock.total_score;
      const hasTotal = score !== null && score !== undefined;

      let scoreBadge = 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-400 border-slate-200 dark:border-slate-700';
      if (hasTotal) {
        scoreBadge = 'bg-emerald-50 dark:bg-emerald-950/60 text-emerald-700 dark:text-emerald-400 border-emerald-200 dark:border-emerald-800';
        if (score < 50) scoreBadge = 'bg-amber-50 dark:bg-amber-950/60 text-amber-700 dark:text-amber-400 border-amber-200 dark:border-amber-800';
        if (score < 40) scoreBadge = 'bg-rose-50 dark:bg-rose-950/60 text-rose-700 dark:text-rose-400 border-rose-200 dark:border-rose-800';
      }
      const fmtPillar = (val) => (val !== null && val !== undefined ? `${val.toFixed(1)}/25` : 'N/A');
      const pctPillar = (val) => (val !== null && val !== undefined ? Math.min(100, (val / 25) * 100) : 0);

      const safeSym = esc(stock.symbol);
      const jsSym = String(stock.symbol || '').replace(/\\/g, '\\\\').replace(/'/g, "\\'");
      const stageTxt = stock.weinstein_stage ? `Stage ${stock.weinstein_stage}` : '';
      const rsTxt = stock.rs_rank !== null && stock.rs_rank !== undefined ? `RS ${Math.round(Number(stock.rs_rank))}` : '';
      const subMeta = [stock.segment === 'SME' ? 'SME' : 'EQ', stageTxt, rsTxt].filter(Boolean).join(' · ');
      const activeScans = Array.isArray(stock.active_scans) ? stock.active_scans.slice(0, 3) : [];
      const scansLine = activeScans.length > 0
        ? `<div class="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[10px]">
            ${activeScans.map(sc => {
              const sid = String(sc.id || '').replace(/'/g, "\\'");
              return `<button type="button" onclick="event.stopPropagation(); if(window.switchView){window.switchView('scanners');} if(window.selectReadyScan){setTimeout(()=>window.selectReadyScan('${sid}'),80);}" class="text-blue-600 dark:text-blue-400 hover:underline font-medium cursor-pointer">${esc(sc.name || sc.id)}</button>`;
            }).join('<span class="text-slate-300 dark:text-slate-700">·</span>')}
            ${Number(stock.active_scans_count || 0) > activeScans.length ? `<span class="text-slate-400 font-mono">+${Number(stock.active_scans_count) - activeScans.length}</span>` : ''}
          </div>`
        : '';

      return `
        <tr class="hover:bg-slate-50 dark:hover:bg-slate-800/50 transition-colors">
          <!-- Symbol & Name -->
          <td class="py-3 px-4">
            <div class="flex items-center gap-2">
              <button type="button"
                class="font-mono font-bold text-slate-900 dark:text-white text-xs sm:text-sm hover:text-blue-600 dark:hover:text-blue-400 cursor-pointer text-left transition-colors"
                onclick="if(window.openStockDrawer){window.openStockDrawer('${jsSym}');}else if(window.switchView){window.switchView('stock','${jsSym}');}">
                ${safeSym}
              </button>
              <span class="text-[10px] font-mono text-slate-500 dark:text-slate-400">${esc(subMeta)}</span>
            </div>
            <div class="text-[11px] text-slate-500 dark:text-slate-400 truncate max-w-[210px]">${esc(stock.name)}</div>
            ${scansLine}
          </td>

          <!-- Custom Sector / Sub-Sector -->
          <td class="py-3 px-3">
            <div class="text-xs text-slate-800 dark:text-slate-200 font-semibold">${esc(stock.sector || stock.custom_sector || 'Unclassified')}</div>
            <div class="text-[10px] text-slate-500 dark:text-slate-400">${esc(stock.custom_subsector || stock.industry || '-')}</div>
          </td>

          <!-- CMP -->
          <td class="py-3 px-3 text-right font-mono font-semibold text-slate-900 dark:text-slate-100">
            ${renderMetricWithFallback(stock.cmp, '', u.filing_url)}
          </td>

          <!-- Mcap -->
          <td class="py-3 px-3 text-right font-mono text-slate-700 dark:text-slate-300">
            ${renderMetricWithFallback(stock.mcap_cr ? Math.round(stock.mcap_cr).toLocaleString('en-IN') : null, ' Cr', u.filing_url)}
          </td>

          <!-- Total Convergence Score -->
          <td class="py-3 px-4 text-center">
            <span class="inline-flex items-center px-2.5 py-1 rounded-lg text-xs font-mono font-bold border ${scoreBadge}">
              ${hasTotal ? `${score.toFixed(1)} / 100` : 'Insufficient Data'}
            </span>
            ${cov.pillars_total ? `<div class="text-[9px] text-slate-400 dark:text-slate-500 mt-1 font-mono">Cov: ${cov.pillars_available}/${cov.pillars_total} pillars</div>` : ''}
          </td>

          <!-- Pillar Breakdown (4 bars) -->
          <td class="py-3 px-4 min-w-[205px]">
            <div class="space-y-1 text-[10px]">
              <div class="flex items-center justify-between text-slate-500 dark:text-slate-400">
                <span class="flex items-center gap-1"><span class="w-1.5 h-1.5 rounded-full bg-amber-500"></span>Sector:</span>
                <span class="font-mono font-semibold text-slate-800 dark:text-slate-200">${fmtPillar(p.sector_momentum)}</span>
              </div>
              <div class="w-full bg-slate-200/80 dark:bg-slate-800 rounded-full h-1.5 overflow-hidden">
                <div class="bg-amber-500 h-1.5 rounded-full" style="width: ${pctPillar(p.sector_momentum)}%"></div>
              </div>

              <div class="flex items-center justify-between text-slate-500 dark:text-slate-400">
                <span class="flex items-center gap-1"><span class="w-1.5 h-1.5 rounded-full bg-blue-500 dark:bg-sky-400"></span>Price/Vol:</span>
                <span class="font-mono font-semibold text-slate-800 dark:text-slate-200">${fmtPillar(p.price_delivery)}</span>
              </div>
              <div class="w-full bg-slate-200/80 dark:bg-slate-800 rounded-full h-1.5 overflow-hidden">
                <div class="bg-blue-500 dark:bg-sky-400 h-1.5 rounded-full" style="width: ${pctPillar(p.price_delivery)}%"></div>
              </div>

              <div class="flex items-center justify-between text-slate-500 dark:text-slate-400">
                <span class="flex items-center gap-1"><span class="w-1.5 h-1.5 rounded-full bg-purple-500"></span>Smart Money:</span>
                <span class="font-mono font-semibold text-slate-800 dark:text-slate-200">${fmtPillar(p.smart_money)}</span>
              </div>
              <div class="w-full bg-slate-200/80 dark:bg-slate-800 rounded-full h-1.5 overflow-hidden">
                <div class="bg-purple-500 h-1.5 rounded-full" style="width: ${pctPillar(p.smart_money)}%"></div>
              </div>

              <div class="flex items-center justify-between text-slate-500 dark:text-slate-400">
                <span class="flex items-center gap-1"><span class="w-1.5 h-1.5 rounded-full bg-emerald-500"></span>Valuation:</span>
                <span class="font-mono font-semibold text-slate-800 dark:text-slate-200">${fmtPillar(p.valuation)}</span>
              </div>
              <div class="w-full bg-slate-200/80 dark:bg-slate-800 rounded-full h-1.5 overflow-hidden">
                <div class="bg-emerald-500 h-1.5 rounded-full" style="width: ${pctPillar(p.valuation)}%"></div>
              </div>
            </div>
          </td>

          <!-- Underlying Metrics -->
          <td class="py-3 px-4 text-right text-[11px] font-mono text-slate-700 dark:text-slate-300 space-y-0.5">
            <div>RSI: <span class="font-bold ${u.rsi_14 >= 55 && u.rsi_14 <= 70 ? 'text-emerald-600 dark:text-emerald-400' : 'text-slate-800 dark:text-slate-200'}">${u.rsi_14 || '-'}</span></div>
            <div>Deals (30D): <span class="font-semibold ${u.net_deal_cr_30d > 0 ? 'text-emerald-600 dark:text-emerald-400' : (u.net_deal_cr_30d < 0 ? 'text-rose-600 dark:text-rose-400' : 'text-slate-400 dark:text-slate-500')}">${u.net_deal_cr_30d > 0 ? '+' : ''}${u.net_deal_cr_30d || 0} Cr</span></div>
            <div>P/E: <span>${renderMetricWithFallback(u.pe, '', u.filing_url)}</span> <span class="text-[9px] text-slate-400 dark:text-slate-500">(Med: ${u.industry_pe_median ?? '-'})</span></div>
          </td>

          <!-- Exchange Filing Link -->
          <td class="py-3 px-3 text-center">
            <a href="${esc(u.filing_url || '#')}" target="_blank" rel="noopener noreferrer"
               class="inline-flex items-center justify-center p-1.5 rounded-lg bg-slate-100 dark:bg-slate-800 hover:bg-blue-50 dark:hover:bg-slate-700 text-slate-600 dark:text-slate-300 hover:text-blue-600 dark:hover:text-blue-400 border border-slate-200/80 dark:border-slate-700 transition-colors"
               title="Open official exchange filing & quote page">
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M10 6H6a2 2 0 00-2 2v10a2 2 0 002 2h10a2 2 0 002-2v-4M14 4h6m0 0v6m0-6L10 14" />
              </svg>
            </a>
          </td>
        </tr>
      `;
    }).join('');
  }
}

// Global click helper for sector heatmap cards
window.selectConvergenceSector = function (sectorName) {
  state.convergence.sector = (state.convergence.sector === sectorName) ? 'all' : sectorName;
  const select = document.getElementById('convSectorSelect');
  if (select) select.value = state.convergence.sector;
  loadAndRenderConvergenceData();
};
