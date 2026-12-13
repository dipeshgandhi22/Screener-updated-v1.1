/* ============================================================================
 * custom_analytics.js
 * Unified Cross-Filter Engine, Custom Sector Taxonomy (PDF zero-overlap),
 * Growth Matrix Index/Custom Sector Toggle, Result Analysis (Sector -> Sub-Sector
 * -> Company YoY/QoQ + Score/Disclosure Table), and Equal-Weighted Sector Tracker
 * with 3M Trend Sparklines, Guarded P/E & D/E, Constituents Overlay & Fresh Sync.
 * ============================================================================ */

(function () {
  'use strict';

  const M_CAP_BUCKETS = [
    { id: 'UNDER_100', label: '< 100 Cr', min: null, max: 100 },
    { id: '100_300', label: '100-300 Cr', min: 100, max: 300 },
    { id: '300_1000', label: '300-1K Cr', min: 300, max: 1000 },
    { id: '1000_10000', label: '1K-10K Cr', min: 1000, max: 10000 },
    { id: '10000_100000', label: '10K-1L Cr', min: 10000, max: 100000 },
    { id: 'ABOVE_100000', label: '1 Lac Cr+', min: 100000, max: null },
  ];

  function esc(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function cleanSym(s) {
    return String(s || '').replace(/\.NS$/i, '').replace(/\.BO$/i, '').trim().toUpperCase();
  }

  function fmtPct(v, decimals = 1) {
    if (v === null || v === undefined || !Number.isFinite(Number(v))) return '—';
    const n = Number(v);
    return `${n > 0 ? '+' : ''}${n.toFixed(decimals)}%`;
  }

  function pctClass(v) {
    if (v === null || v === undefined || !Number.isFinite(Number(v))) return 'text-slate-400 dark:text-slate-500';
    const n = Number(v);
    if (n > 0.05) return 'text-emerald-600 dark:text-emerald-400';
    if (n < -0.05) return 'text-rose-600 dark:text-rose-400';
    return 'text-slate-600 dark:text-slate-300';
  }

  function fmtMcapCr(v) {
    if (v === null || v === undefined || !Number.isFinite(Number(v)) || Number(v) <= 0) return '—';
    const n = Number(v);
    if (n >= 100000) return `₹${(n / 100000).toFixed(2)}L Cr`;
    return `₹${Math.round(n).toLocaleString('en-IN')} Cr`;
  }

  function medianOf(arr) {
    const clean = arr.filter(v => v !== null && v !== undefined && Number.isFinite(Number(v))).map(Number).sort((a, b) => a - b);
    if (!clean.length) return null;
    const mid = Math.floor(clean.length / 2);
    return clean.length % 2 ? clean[mid] : (clean[mid - 1] + clean[mid]) / 2;
  }

  function buildSparklineSvg(points, width = 92, height = 26) {
    if (!Array.isArray(points) || points.length < 2) {
      return '<span class="text-[11px] text-slate-400">—</span>';
    }
    const nums = points.map(Number).filter(Number.isFinite);
    if (nums.length < 2) return '<span class="text-[11px] text-slate-400">—</span>';
    const min = Math.min(...nums);
    const max = Math.max(...nums);
    const span = max - min || 1;
    const padY = 2.5;
    const innerH = height - padY * 2;
    const stepX = width / (nums.length - 1);
    const coords = nums.map((v, i) => {
      const x = (i * stepX).toFixed(1);
      const y = (height - padY - ((v - min) / span) * innerH).toFixed(1);
      return `${x},${y}`;
    });
    const delta = nums[nums.length - 1] - nums[0];
    const stroke = delta > 0.15 ? '#16a34a' : delta < -0.15 ? '#dc2626' : '#64748b';
    return `
      <svg width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" class="inline-block overflow-visible" aria-hidden="true">
        <polyline fill="none" stroke="${stroke}" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" points="${coords.join(' ')}" />
      </svg>`;
  }

  // ==========================================================================
  // 1. TAXONOMY & UNIFIED CROSS-FILTER ENGINE
  // ==========================================================================
  const taxonomyStore = {
    loaded: false,
    loadingPromise: null,
    data: null,
  };

  function _defaultCrossFilterState() {
    return {
      sector: 'ALL',
      subsector: 'ALL',
      index: 'ALL',
      company: '',
      watchlist: 'ALL',
      portfolio: 'ALL',
      mcapBucket: 'ALL',
      mcapMin: null,
      mcapMax: null,
    };
  }

  const crossFilters = {
    gm: _defaultCrossFilterState(),
    ra: _defaultCrossFilterState(),
    st: _defaultCrossFilterState(),
    rs: _defaultCrossFilterState(),
    pead: _defaultCrossFilterState(),
  };

  const crossFilterCallbacks = {};
  const crossFilterConfigs = {};

  async function _fetchJson(url, options = {}) {
    const fetchFn = typeof window.legacyApiFetch === 'function' ? window.legacyApiFetch : fetch;
    const maxAttempts = (!options.method || String(options.method).toUpperCase() === 'GET') ? 3 : 1;
    let lastErr = null;
    for (let attempt = 1; attempt <= maxAttempts; attempt++) {
      try {
        const res = await fetchFn(url, options);
        if (!res || !res.ok) {
          const status = res?.status || 0;
          if ((status === 502 || status === 503 || status === 504) && attempt < maxAttempts) {
            await new Promise(r => setTimeout(r, attempt * 900));
            continue;
          }
          throw new Error(`HTTP ${status || 'Error'} for ${url}`);
        }
        const json = await res.json();
        if (json && typeof json === 'object' && !Array.isArray(json) && json.data !== undefined && json.meta !== undefined && Object.keys(json).length === 2) {
          return json.data;
        }
        return json;
      } catch (err) {
        lastErr = err;
        if (attempt < maxAttempts) {
          await new Promise(r => setTimeout(r, attempt * 900));
          continue;
        }
      }
    }
    throw lastErr || new Error(`Failed to fetch ${url}`);
  }

  let _userListsPromise = null;
  async function _ensureUserListsHydrated() {
    const st = window.state;
    if (!st) return;
    const needWl = !Array.isArray(st.watchlists) || st.watchlists.length === 0;
    const needPf = !Array.isArray(st.portfolios) || st.portfolios.length === 0;
    if (!needWl && !needPf) return;
    if (_userListsPromise) return _userListsPromise;

    _userListsPromise = Promise.allSettled([
      needWl ? _fetchJson(`/api/watchlists?_t=${Date.now()}`, { cache: 'no-store' }) : Promise.resolve(st.watchlists),
      needPf ? _fetchJson(`/api/portfolios?_t=${Date.now()}`, { cache: 'no-store' }) : Promise.resolve(st.portfolios),
    ]).then(([wlRes, pfRes]) => {
      let updated = false;
      if (wlRes.status === 'fulfilled' && Array.isArray(wlRes.value) && wlRes.value.length > 0) {
        st.watchlists = wlRes.value;
        updated = true;
      }
      if (pfRes.status === 'fulfilled' && Array.isArray(pfRes.value) && pfRes.value.length > 0) {
        st.portfolios = pfRes.value;
        updated = true;
      }
      if (updated) {
        Object.keys(crossFilterConfigs).forEach(scope => {
          const cfg = crossFilterConfigs[scope];
          if (cfg) renderCrossFilterBar(scope, cfg.mountId, cfg.options, cfg.onChange);
        });
      }
    }).finally(() => {
      _userListsPromise = null;
    });
    return _userListsPromise;
  }

  async function ensureTaxonomyLoaded(forceRefresh = false) {
    if (taxonomyStore.loaded && taxonomyStore.data && !forceRefresh) {
      return taxonomyStore.data;
    }
    if (taxonomyStore.loadingPromise && !forceRefresh) {
      return taxonomyStore.loadingPromise;
    }
    taxonomyStore.loadingPromise = _fetchJson(`/api/custom-sectors/taxonomy${forceRefresh ? '?force_refresh=true' : ''}`)
      .then(payload => {
        if (!payload || !Array.isArray(payload.sectors)) {
          throw new Error('Invalid custom sector taxonomy payload');
        }
        taxonomyStore.data = payload;
        taxonomyStore.loaded = true;
        taxonomyStore.loadingPromise = null;
        // Refresh all mounted cross-filter dropdowns & Growth Matrix custom sector dropdown
        Object.keys(crossFilterConfigs).forEach(scope => {
          const cfg = crossFilterConfigs[scope];
          if (cfg) renderCrossFilterBar(scope, cfg.mountId, cfg.options, cfg.onChange);
        });
        populateGrowthMatrixCustomSectors();
        return payload;
      })
      .catch(err => {
        console.error('Custom taxonomy load error:', err);
        taxonomyStore.loadingPromise = null;
        return null;
      });
    return taxonomyStore.loadingPromise;
  }

  function getSymbolMeta(symbol) {
    const sym = cleanSym(symbol);
    return taxonomyStore.data?.symbol_meta?.[sym] || null;
  }

  function _getWatchlistSymbolSet(wlId) {
    const wls = window.state?.watchlists || [];
    const target = wls.find(w => String(w.id) === String(wlId));
    if (!target) return null;
    const raw = target.symbols || (target.stocks ? target.stocks.map(s => (typeof s === 'string' ? s : s.symbol)) : []);
    return new Set(raw.map(cleanSym).filter(Boolean));
  }

  function _getPortfolioSymbolSet(portId) {
    const ports = window.state?.portfolios || [];
    const target = ports.find(p => String(p.id) === String(portId));
    if (!target) return null;
    const raw = target.symbols
      || (target.holdings ? target.holdings.map(h => h.symbol) : null)
      || (target.stocks ? target.stocks.map(s => (typeof s === 'string' ? s : s.symbol)) : []);
    return new Set(raw.map(cleanSym).filter(Boolean));
  }

  function matchesCrossFilter(scope, symbol, fallbackItem = null, opts = {}) {
    const cf = crossFilters[scope];
    if (!cf) return true;
    const sym = cleanSym(symbol);
    const meta = getSymbolMeta(sym) || {};

    const sec = meta.cs || fallbackItem?.custom_sector || 'Unclassified';
    const sub = meta.css || fallbackItem?.custom_subsector || sec;
    const mcap = meta.mcap ?? fallbackItem?.mcap_cr ?? fallbackItem?.valuation?.mcap_cr ?? (fallbackItem?.valuation?.market_cap ? fallbackItem.valuation.market_cap / 1e7 : null);
    const indices = meta.idx || fallbackItem?.indices || [];

    if (!opts.ignoreTaxonomy) {
      if (cf.sector && cf.sector !== 'ALL' && sec !== cf.sector) return false;
      if (cf.subsector && cf.subsector !== 'ALL' && sub !== cf.subsector) return false;
    }
    if (cf.index && cf.index !== 'ALL') {
      if (!indices.includes(cf.index)) return false;
    }
    if (cf.company) {
      const q = cf.company.toLowerCase();
      const cname = String(fallbackItem?.company || fallbackItem?.company_name || '').toLowerCase();
      if (!sym.toLowerCase().includes(q) && !cname.includes(q) && !sec.toLowerCase().includes(q) && !sub.toLowerCase().includes(q)) {
        return false;
      }
    }
    if (cf.watchlist && cf.watchlist !== 'ALL') {
      const wlSet = _getWatchlistSymbolSet(cf.watchlist);
      if (wlSet && !wlSet.has(sym)) return false;
    }
    if (cf.portfolio && cf.portfolio !== 'ALL') {
      const pSet = _getPortfolioSymbolSet(cf.portfolio);
      if (pSet && !pSet.has(sym)) return false;
    }
    if (cf.mcapMin !== null && cf.mcapMin !== '' && Number.isFinite(Number(cf.mcapMin))) {
      if (mcap === null || mcap === undefined || Number(mcap) < Number(cf.mcapMin)) return false;
    }
    if (cf.mcapMax !== null && cf.mcapMax !== '' && Number.isFinite(Number(cf.mcapMax))) {
      if (mcap === null || mcap === undefined || Number(mcap) >= Number(cf.mcapMax)) return false;
    }
    return true;
  }

  function hasActiveCrossFilter(scope) {
    const cf = crossFilters[scope];
    if (!cf) return false;
    return (
      cf.sector !== 'ALL' ||
      cf.subsector !== 'ALL' ||
      cf.index !== 'ALL' ||
      Boolean(cf.company) ||
      cf.watchlist !== 'ALL' ||
      cf.portfolio !== 'ALL' ||
      cf.mcapBucket !== 'ALL' ||
      (cf.mcapMin !== null && cf.mcapMin !== '') ||
      (cf.mcapMax !== null && cf.mcapMax !== '')
    );
  }

  function renderCrossFilterBar(scope, mountId, options = {}, onChange = null) {
    const el = document.getElementById(mountId);
    if (!el) return;
    crossFilterConfigs[scope] = { mountId, options, onChange };
    if (onChange) crossFilterCallbacks[scope] = onChange;

    const cf = crossFilters[scope];
    const tax = taxonomyStore.data;
    const sectors = (tax?.sectors && tax.sectors.length)
      ? tax.sectors
      : ((stState?.data?.sectors || []).map(s => ({
          name: s.name,
          count: s.stock_count || 0,
          subsectors: (s.subsectors || []).map(sub => ({ name: sub.name, count: sub.stock_count || 0 })),
        })));
    const indices = tax?.indices || [];
    const wls = window.state?.watchlists || [];
    const ports = window.state?.portfolios || [];

    const showSector = options.showSector !== false;
    const showCompany = options.showCompany !== false;
    const showWatchlist = options.showWatchlist !== false;
    const showPortfolio = options.showPortfolio !== false;

    const selectedSecObj = sectors.find(s => s.name === cf.sector);
    const subsectors = selectedSecObj
      ? selectedSecObj.subsectors
      : sectors.flatMap(s => s.subsectors || []);

    const sectorHtml = showSector
      ? `
        <select onchange="window.CustomAnalytics.updateFilter('${scope}','sector',this.value)"
          class="px-2.5 py-1.5 text-xs bg-white dark:bg-slate-950 rounded-lg border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-200 font-medium cursor-pointer max-w-[195px]">
          <option value="ALL">Sector: All (${sectors.length || 37})</option>
          ${sectors.map(s => `<option value="${esc(s.name)}" ${cf.sector === s.name ? 'selected' : ''}>${esc(s.name)} (${s.count})</option>`).join('')}
        </select>
        <select onchange="window.CustomAnalytics.updateFilter('${scope}','subsector',this.value)"
          class="px-2.5 py-1.5 text-xs bg-white dark:bg-slate-950 rounded-lg border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-200 font-medium cursor-pointer max-w-[205px]">
          <option value="ALL">Sub-Sector: All (${subsectors.length})</option>
          ${subsectors.map(sub => `<option value="${esc(sub.name)}" ${cf.subsector === sub.name ? 'selected' : ''}>${esc(sub.name)} (${sub.count})</option>`).join('')}
        </select>`
      : '';

    const indexHtml = `
      <select onchange="window.CustomAnalytics.updateFilter('${scope}','index',this.value)"
        class="px-2.5 py-1.5 text-xs bg-white dark:bg-slate-950 rounded-lg border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-200 font-medium cursor-pointer">
        <option value="ALL">Index: All</option>
        ${indices.map(idx => `<option value="${esc(idx.name)}" ${cf.index === idx.name ? 'selected' : ''}>${esc(idx.name)} (${idx.count})</option>`).join('')}
      </select>`;

    const companyHtml = showCompany
      ? `<input type="text" value="${esc(cf.company)}" placeholder="Company / ticker..."
          oninput="window.CustomAnalytics.updateFilter('${scope}','company',this.value)"
          class="px-2.5 py-1.5 text-xs bg-slate-50 dark:bg-slate-950 rounded-lg border border-slate-200 dark:border-slate-700 text-slate-900 dark:text-white placeholder:text-slate-400 w-40 focus:outline-none focus:border-slate-400">`
      : '';

    const wlHtml = showWatchlist
      ? `<select onchange="window.CustomAnalytics.updateFilter('${scope}','watchlist',this.value)"
          class="px-2.5 py-1.5 text-xs bg-white dark:bg-slate-950 rounded-lg border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-200 font-medium cursor-pointer max-w-[160px]">
          <option value="ALL">Watchlist: All</option>
          ${wls.map(w => `<option value="${esc(w.id)}" ${String(cf.watchlist) === String(w.id) ? 'selected' : ''}>${esc(w.name)}</option>`).join('')}
        </select>`
      : '';

    const portHtml = showPortfolio
      ? `<select onchange="window.CustomAnalytics.updateFilter('${scope}','portfolio',this.value)"
          class="px-2.5 py-1.5 text-xs bg-white dark:bg-slate-950 rounded-lg border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-200 font-medium cursor-pointer max-w-[160px]">
          <option value="ALL">Portfolio: All</option>
          ${ports.map(p => `<option value="${esc(p.id)}" ${String(cf.portfolio) === String(p.id) ? 'selected' : ''}>${esc(p.name)}</option>`).join('')}
        </select>`
      : '';

    const bucketsHtml = M_CAP_BUCKETS.map(b => {
      const act = cf.mcapBucket === b.id;
      const cls = act
        ? 'bg-slate-900 dark:bg-white text-white dark:text-slate-950 font-semibold border-slate-900 dark:border-white'
        : 'bg-white dark:bg-slate-950 text-slate-600 dark:text-slate-300 border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 font-medium';
      return `<button type="button" onclick="window.CustomAnalytics.toggleMcapBucket('${scope}','${b.id}')"
        class="px-2 py-1 rounded-md text-[11px] border transition-colors cursor-pointer whitespace-nowrap shrink-0 ${cls}">${b.label}</button>`;
    }).join('');

    const active = hasActiveCrossFilter(scope);

    el.innerHTML = `
      <div class="space-y-2">
        <div class="flex flex-wrap items-center gap-2">
          ${sectorHtml}
          ${indexHtml}
          ${companyHtml}
          ${wlHtml}
          ${portHtml}
          <div class="inline-flex items-center gap-1 ml-auto sm:ml-0">
            <span class="text-[11px] font-medium text-slate-500 dark:text-slate-400 whitespace-nowrap">MCap (Cr):</span>
            <input type="number" min="0" placeholder="Min" value="${cf.mcapMin ?? ''}"
              onchange="window.CustomAnalytics.updateMcapRange('${scope}','min',this.value)"
              class="w-20 px-2 py-1 text-xs font-mono tabular-nums bg-slate-50 dark:bg-slate-950 rounded-lg border border-slate-200 dark:border-slate-700 text-slate-900 dark:text-white focus:outline-none">
            <span class="text-slate-400 text-xs">–</span>
            <input type="number" min="0" placeholder="Max" value="${cf.mcapMax ?? ''}"
              onchange="window.CustomAnalytics.updateMcapRange('${scope}','max',this.value)"
              class="w-24 px-2 py-1 text-xs font-mono tabular-nums bg-slate-50 dark:bg-slate-950 rounded-lg border border-slate-200 dark:border-slate-700 text-slate-900 dark:text-white focus:outline-none">
          </div>
          ${active ? `<button type="button" onclick="window.CustomAnalytics.resetCrossFilter('${scope}')"
            class="px-2 py-1 rounded-md text-[11px] font-medium text-rose-600 dark:text-rose-400 hover:bg-rose-50 dark:hover:bg-rose-950/40 cursor-pointer whitespace-nowrap">Clear Cross-Filters</button>` : ''}
        </div>
        <div class="flex items-center gap-1.5 overflow-x-auto no-scrollbar">
          <span class="text-[11px] font-medium text-slate-500 dark:text-slate-400 whitespace-nowrap shrink-0">MCap Buckets:</span>
          ${bucketsHtml}
        </div>
      </div>`;
  }

  function updateFilter(scope, key, val) {
    const cf = crossFilters[scope];
    if (!cf) return;
    cf[key] = key === 'company' ? String(val || '').trim() : (val || 'ALL');
    if (key === 'sector') {
      cf.subsector = 'ALL';
      if (scope === 'st' && cf.sector !== 'ALL') {
        stState.expandedSectors.add(cf.sector);
        _ensureSectorConstituentsCached(cf.sector);
      }
      const cfg = crossFilterConfigs[scope];
      if (cfg) renderCrossFilterBar(scope, cfg.mountId, cfg.options, cfg.onChange);
    } else if (key === 'subsector') {
      if (scope === 'st' && cf.subsector !== 'ALL') {
        const matchedSec = (stState.data?.sectors || []).find(s => (s.subsectors || []).some(sub => sub.name === cf.subsector));
        if (matchedSec) {
          stState.expandedSectors.add(matchedSec.name);
          const subKey = `${matchedSec.name}:::${cf.subsector}`;
          stState.expandedSubsectors.add(subKey);
          _ensureSectorConstituentsCached(matchedSec.name);
        }
      }
      const cfg = crossFilterConfigs[scope];
      if (cfg) renderCrossFilterBar(scope, cfg.mountId, cfg.options, cfg.onChange);
    } else if (key !== 'company') {
      const cfg = crossFilterConfigs[scope];
      if (cfg) renderCrossFilterBar(scope, cfg.mountId, cfg.options, cfg.onChange);
    }
    if (typeof crossFilterCallbacks[scope] === 'function') crossFilterCallbacks[scope]();
  }

  function toggleMcapBucket(scope, bucketId) {
    const cf = crossFilters[scope];
    if (!cf) return;
    if (cf.mcapBucket === bucketId) {
      cf.mcapBucket = 'ALL';
      cf.mcapMin = null;
      cf.mcapMax = null;
    } else {
      const b = M_CAP_BUCKETS.find(x => x.id === bucketId);
      if (b) {
        cf.mcapBucket = b.id;
        cf.mcapMin = b.min;
        cf.mcapMax = b.max;
      }
    }
    const cfg = crossFilterConfigs[scope];
    if (cfg) renderCrossFilterBar(scope, cfg.mountId, cfg.options, cfg.onChange);
    if (typeof crossFilterCallbacks[scope] === 'function') crossFilterCallbacks[scope]();
  }

  function updateMcapRange(scope, bound, rawVal) {
    const cf = crossFilters[scope];
    if (!cf) return;
    const v = rawVal === '' || rawVal === null ? null : Number(rawVal);
    cf.mcapBucket = 'ALL';
    if (bound === 'min') cf.mcapMin = Number.isFinite(v) ? v : null;
    if (bound === 'max') cf.mcapMax = Number.isFinite(v) ? v : null;
    const cfg = crossFilterConfigs[scope];
    if (cfg) renderCrossFilterBar(scope, cfg.mountId, cfg.options, cfg.onChange);
    if (typeof crossFilterCallbacks[scope] === 'function') crossFilterCallbacks[scope]();
  }

  function resetCrossFilter(scope) {
    crossFilters[scope] = _defaultCrossFilterState();
    const cfg = crossFilterConfigs[scope];
    if (cfg) renderCrossFilterBar(scope, cfg.mountId, cfg.options, cfg.onChange);
    if (typeof crossFilterCallbacks[scope] === 'function') crossFilterCallbacks[scope]();
  }

  // ==========================================================================
  // 2. GROWTH MATRIX: MUTUALLY EXCLUSIVE INDEX vs CUSTOM SECTORS TOGGLE
  // ==========================================================================
  window.growthMatrixTaxonomyMode = 'index';

  function populateGrowthMatrixCustomSectors() {
    const secSel = document.getElementById('resultsMatrixCustomSectorFilter');
    const subSel = document.getElementById('resultsMatrixCustomSubSectorFilter');
    if (!secSel || !subSel) return;
    const tax = taxonomyStore.data;
    const sectors = tax?.sectors || [];
    const curSec = secSel.value || 'ALL';
    const curSub = subSel.value || 'ALL';

    secSel.innerHTML = `<option value="ALL">All Custom Sectors (${sectors.length || 37})</option>` +
      sectors.map(s => `<option value="${esc(s.name)}">${esc(s.name)} (${s.count})</option>`).join('');
    if (curSec && sectors.some(s => s.name === curSec)) secSel.value = curSec;

    _populateGrowthMatrixCustomSubSectors(secSel.value, curSub);
  }

  function _populateGrowthMatrixCustomSubSectors(sectorName, preserveVal = 'ALL') {
    const subSel = document.getElementById('resultsMatrixCustomSubSectorFilter');
    if (!subSel) return;
    const sectors = taxonomyStore.data?.sectors || [];
    const secObj = sectors.find(s => s.name === sectorName);
    const subs = secObj ? (secObj.subsectors || []) : sectors.flatMap(s => s.subsectors || []);
    subSel.innerHTML = `<option value="ALL">All Sub-Sectors (${subs.length})</option>` +
      subs.map(sub => `<option value="${esc(sub.name)}">${esc(sub.name)} (${sub.count})</option>`).join('');
    if (preserveVal && subs.some(x => x.name === preserveVal)) subSel.value = preserveVal;
    else subSel.value = 'ALL';
  }

  window.setGrowthMatrixTaxonomyMode = function (mode) {
    const target = mode === 'custom' ? 'custom' : 'index';
    window.growthMatrixTaxonomyMode = target;

    const btnIdx = document.getElementById('gmTaxModeIndex');
    const btnCus = document.getElementById('gmTaxModeCustom');
    const idxWrap = document.getElementById('gmIndexTaxonomyControls');
    const cusWrap = document.getElementById('gmCustomTaxonomyControls');

    const activeCls = 'px-2.5 py-1 rounded-md text-[11px] font-semibold bg-white dark:bg-slate-700 text-slate-900 dark:text-white shadow-2xs transition-colors cursor-pointer whitespace-nowrap';
    const inactiveCls = 'px-2.5 py-1 rounded-md text-[11px] font-medium text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white transition-colors cursor-pointer whitespace-nowrap';

    if (target === 'custom') {
      if (btnIdx) btnIdx.className = inactiveCls;
      if (btnCus) btnCus.className = activeCls;
      idxWrap?.classList.add('hidden');
      cusWrap?.classList.remove('hidden');
      // Enforce zero overlap: clear Index-led taxonomy selections when switching to Custom
      const capEl = document.getElementById('resultsMatrixCapFilter');
      const secEl = document.getElementById('resultsMatrixSectorFilter');
      if (capEl) capEl.value = 'ALL';
      if (secEl) secEl.value = 'ALL';
      ensureTaxonomyLoaded().then(() => {
        populateGrowthMatrixCustomSectors();
        if (typeof window.handleResultsMatrixFilters === 'function') window.handleResultsMatrixFilters();
      });
    } else {
      if (btnIdx) btnIdx.className = activeCls;
      if (btnCus) btnCus.className = inactiveCls;
      cusWrap?.classList.add('hidden');
      idxWrap?.classList.remove('hidden');
      // Enforce zero overlap: clear Custom taxonomy selections when switching to Index
      const cSec = document.getElementById('resultsMatrixCustomSectorFilter');
      const cSub = document.getElementById('resultsMatrixCustomSubSectorFilter');
      if (cSec) cSec.value = 'ALL';
      if (cSub) cSub.value = 'ALL';
      if (typeof window.handleResultsMatrixFilters === 'function') window.handleResultsMatrixFilters();
    }
  };

  window.handleGrowthMatrixCustomSectorChange = function () {
    const secVal = document.getElementById('resultsMatrixCustomSectorFilter')?.value || 'ALL';
    _populateGrowthMatrixCustomSubSectors(secVal, 'ALL');
    if (typeof window.handleResultsMatrixFilters === 'function') window.handleResultsMatrixFilters();
  };

  function mountGrowthMatrixCrossFilters() {
    ensureTaxonomyLoaded().then(() => {
      renderCrossFilterBar(
        'gm',
        'gmCrossFilterMount',
        { showSector: false, showWatchlist: false, showPortfolio: false, showCompany: true },
        () => {
          if (typeof window.handleResultsMatrixFilters === 'function') window.handleResultsMatrixFilters();
        }
      );
      populateGrowthMatrixCustomSectors();
    });
  }

  function mountPeadCrossFilters() {
    ensureTaxonomyLoaded().then(() => {
      _ensureUserListsHydrated().then(() => {
        renderCrossFilterBar(
          'pead',
          'peadCrossFilterMount',
          { showSector: true, showWatchlist: true, showPortfolio: true, showCompany: false },
          () => {
            if (typeof window.renderResultsPeadSection === 'function') window.renderResultsPeadSection();
          }
        );
      });
    });
  }

  window.openResultAnalysisForList = function (listType, listId) {
    crossFilters.ra = _defaultCrossFilterState();
    if (listType === 'watchlist' && listId !== undefined && listId !== null) {
      crossFilters.ra.watchlist = String(listId);
    } else if (listType === 'portfolio' && listId !== undefined && listId !== null) {
      crossFilters.ra.portfolio = String(listId);
    }
    if (typeof window.switchView === 'function') {
      window.switchView('resultAnalysis');
    }
    setTimeout(() => {
      const cfg = crossFilterConfigs.ra;
      if (cfg) renderCrossFilterBar('ra', cfg.mountId, cfg.options, cfg.onChange);
      if (typeof window.loadResultAnalysisView === 'function') {
        window.loadResultAnalysisView(false);
      }
    }, 30);
  };

  // ==========================================================================
  // 3. RESULT ANALYSIS VIEW (CUSTOM SECTOR -> SUB-SECTOR -> COMPANY)
  // ==========================================================================
  const raState = {
    quarter: 'all',
    strategy: 'all',
    scoreTier: 'all',
    sortKey: 'score',
    sortDir: 'desc',
    expandedSectors: new Set(),
    expandedSubsectors: new Set(),
    initializedExpand: false,
    lastRows: [],
    loadingPromise: null,
    resultsError: null,
  };

  function _extractResultMetric(w, group, field) {
    const h = w?.highlights?.[group];
    if (!h) return null;
    if (field === 'yoy') {
      if (h.yoy_pct !== undefined && h.yoy_pct !== null && h.yoy_pct !== '-') {
        const parsed = parseFloat(String(h.yoy_pct).replace(/[+%,bps\s]/gi, ''));
        if (Number.isFinite(parsed)) return parsed;
      }
      if (h.raw_curr != null && h.raw_yoy != null && Number(h.raw_yoy) > 0) {
        return ((Number(h.raw_curr) - Number(h.raw_yoy)) / Math.abs(Number(h.raw_yoy))) * 100;
      }
    }
    if (field === 'qoq') {
      if (h.qoq_pct !== undefined && h.qoq_pct !== null && h.qoq_pct !== '-') {
        const parsed = parseFloat(String(h.qoq_pct).replace(/[+%,bps\s]/gi, ''));
        if (Number.isFinite(parsed)) return parsed;
      }
      if (h.raw_curr != null && h.raw_prior != null && Number(h.raw_prior) > 0) {
        return ((Number(h.raw_curr) - Number(h.raw_prior)) / Math.abs(Number(h.raw_prior))) * 100;
      }
    }
    if (field === 'curr' && h.raw_curr != null && Number.isFinite(Number(h.raw_curr))) {
      return Number(h.raw_curr);
    }
    return null;
  }

  function _matchesRaStrategy(w, strat) {
    if (!strat || strat === 'all') return true;
    const st = w?.study || {};
    if (strat === 'study') return Boolean(st.is_study);
    if (strat === 'turnaround') return Boolean(st.is_turnaround);
    if (strat === 'margin_exp') return Boolean(st.is_margin_exp);
    if (strat === 'leverage') return Boolean(st.is_op_leverage) || (Number(st.leverage_ratio || 0) >= 1.8);
    if (strat === 'growth') return Boolean(st.is_high_growth);
    if (strat === 'qoq_growth') return Boolean(st.is_qoq_growth);
    if (strat === 'pe_contract') return Boolean(st.is_pe_contracted) || Boolean(w?.valuation?.is_pe_contracted);
    if (strat === 'max_intersection') return Boolean(st.is_max_intersection) || (Boolean(st.is_study) && Boolean(st.is_high_growth) && Boolean(st.is_margin_exp));
    return true;
  }

  function _matchesRaScoreTier(w, tier) {
    if (!tier || tier === 'all') return true;
    const sc = Number(w?.study?.score ?? w?.score ?? 0);
    if (tier === 'elite') return sc >= 80;
    if (tier === 'high') return sc >= 65 && sc < 80;
    if (tier === 'neutral') return sc >= 45 && sc < 65;
    if (tier === 'low') return sc < 45;
    return true;
  }

  async function _ensureQuarterlyResultsLoaded(forceRefresh = false) {
    const existing = window.state?.results?.data;
    if (!forceRefresh && Array.isArray(existing) && existing.length > 0) {
      return existing;
    }

    let items = null;
    const url = forceRefresh
      ? `/api/results/recent?limit=5000&force_refresh=true&_t=${Date.now()}`
      : '/api/results/recent?limit=5000';

    if (window.TerminalCache && typeof window.TerminalCache.fetchCachedJson === 'function') {
      try {
        items = await window.TerminalCache.fetchCachedJson('results:recent:5000', url, {
          forceRefresh,
          isValid: (d) => Array.isArray(d) && d.length > 0,
          onCached: (cached) => {
            if (Array.isArray(cached) && cached.length > 0) {
              if (window.state?.results) window.state.results.data = cached;
              if (window.state?.activeView === 'resultAnalysis') {
                renderResultAnalysisView();
              }
            }
          },
        });
      } catch (cacheErr) {
        console.warn('TerminalCache results fallback:', cacheErr);
      }
    }

    if (!Array.isArray(items) || items.length === 0) {
      items = await _fetchJson(url);
    }
    if (!Array.isArray(items)) {
      throw new Error('Unexpected response format from /api/results/recent');
    }
    if (window.state?.results) {
      window.state.results.data = items;
    }
    return items;
  }

  window.loadResultAnalysisView = async function (forceRefresh = false) {
    if (raState.loadingPromise && !forceRefresh) {
      return raState.loadingPromise;
    }

    const metaEl = document.getElementById('raHeaderMeta');
    const tbody = document.getElementById('raTableBody');
    const emptyEl = document.getElementById('raEmptyState');
    const countEl = document.getElementById('raTableCountText');

    raState.resultsError = null;
    if (metaEl) metaEl.textContent = 'Loading custom sector taxonomy and quarterly disclosures...';
    if (countEl) countEl.textContent = 'Loading...';
    emptyEl?.classList.add('hidden');
    if (tbody && (!window.state?.results?.data || window.state.results.data.length === 0 || forceRefresh)) {
      tbody.innerHTML = '<tr><td colspan="11" class="py-12 text-center text-xs text-slate-400">Loading quarterly disclosures across custom sectors...</td></tr>';
    }

    renderCrossFilterBar('ra', 'raCrossFilterMount', {}, () => renderResultAnalysisView());

    const run = async () => {
      try {
        const [, resOutcome] = await Promise.allSettled([
          ensureTaxonomyLoaded(forceRefresh),
          _ensureQuarterlyResultsLoaded(forceRefresh),
          _ensureUserListsHydrated(),
        ]);

        if (resOutcome.status === 'rejected') {
          throw resOutcome.reason || new Error('Failed to fetch quarterly disclosures');
        }
        renderCrossFilterBar('ra', 'raCrossFilterMount', {}, () => renderResultAnalysisView());
        renderResultAnalysisView();
      } catch (err) {
        console.error('Result Analysis load error:', err);
        raState.resultsError = err?.message || 'Could not load quarterly disclosures.';
        if (metaEl) metaEl.textContent = `Could not load Result Analysis: ${raState.resultsError}`;
        if (countEl) countEl.textContent = 'Load failed';
        if (tbody && (!window.state?.results?.data || window.state.results.data.length === 0)) {
          tbody.innerHTML = `
            <tr>
              <td colspan="11" class="py-12 text-center space-y-2">
                <div class="text-xs text-rose-500 font-medium">Failed to load quarterly disclosures (${esc(raState.resultsError)})</div>
                <button type="button" onclick="window.loadResultAnalysisView(true)"
                  class="px-3 py-1.5 rounded-lg text-xs font-semibold bg-slate-900 dark:bg-white text-white dark:text-slate-950 cursor-pointer">
                  Retry
                </button>
              </td>
            </tr>`;
        }
      } finally {
        raState.loadingPromise = null;
      }
    };

    raState.loadingPromise = run();
    return raState.loadingPromise;
  };

  window.setResultAnalysisQuarter = function (qtr) {
    raState.quarter = qtr || 'all';
    document.querySelectorAll('.ra-qtr-btn').forEach(btn => {
      const act = btn.getAttribute('data-qtr') === raState.quarter;
      btn.className = act
        ? 'ra-qtr-btn px-2.5 py-1 rounded-lg text-xs font-semibold bg-slate-900 dark:bg-white text-white dark:text-slate-950 cursor-pointer whitespace-nowrap'
        : 'ra-qtr-btn px-2.5 py-1 rounded-lg text-xs font-medium text-slate-600 dark:text-slate-300 bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 cursor-pointer whitespace-nowrap';
    });
    renderResultAnalysisView();
  };

  window.setResultAnalysisStrategy = function (strat) {
    raState.strategy = (strat !== 'all' && raState.strategy === strat) ? 'all' : (strat || 'all');
    document.querySelectorAll('.ra-strat-btn').forEach(btn => {
      const act = btn.getAttribute('data-strat') === raState.strategy;
      btn.className = act
        ? 'ra-strat-btn px-2.5 py-1 rounded-lg text-xs font-semibold bg-slate-900 dark:bg-white text-white dark:text-slate-950 cursor-pointer whitespace-nowrap shrink-0'
        : 'ra-strat-btn px-2.5 py-1 rounded-lg text-xs font-medium text-slate-600 dark:text-slate-300 bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 cursor-pointer whitespace-nowrap shrink-0';
    });
    renderResultAnalysisView();
  };

  window.setResultAnalysisScoreTier = function (tier) {
    raState.scoreTier = tier || 'all';
    renderResultAnalysisView();
  };

  window.resetResultAnalysisFilters = function () {
    raState.quarter = 'all';
    raState.strategy = 'all';
    raState.scoreTier = 'all';
    const sel = document.getElementById('raScoreTierSelect');
    if (sel) sel.value = 'all';
    window.setResultAnalysisQuarter('all');
    window.setResultAnalysisStrategy('all');
    resetCrossFilter('ra');
  };

  window.sortResultAnalysisBy = function (key) {
    if (raState.sortKey === key) {
      raState.sortDir = raState.sortDir === 'desc' ? 'asc' : 'desc';
    } else {
      raState.sortKey = key;
      raState.sortDir = key === 'name' ? 'asc' : 'desc';
    }
    renderResultAnalysisView();
  };

  window.toggleResultAnalysisSector = function (secName) {
    if (raState.expandedSectors.has(secName)) raState.expandedSectors.delete(secName);
    else raState.expandedSectors.add(secName);
    renderResultAnalysisView();
  };

  window.toggleResultAnalysisSubsector = function (subKey) {
    if (raState.expandedSubsectors.has(subKey)) raState.expandedSubsectors.delete(subKey);
    else raState.expandedSubsectors.add(subKey);
    renderResultAnalysisView();
  };

  window.toggleAllResultAnalysisNodes = function (expand) {
    raState.initializedExpand = true;
    raState.expandedSectors.clear();
    raState.expandedSubsectors.clear();
    if (expand) {
      (raState.lastRows || []).forEach(r => {
        raState.expandedSectors.add(r.custom_sector);
        raState.expandedSubsectors.add(`${r.custom_sector}:::${r.custom_subsector}`);
      });
    }
    renderResultAnalysisView();
  };

  function _compareNodes(a, b, key, dir) {
    const mult = dir === 'asc' ? 1 : -1;
    if (key === 'name') {
      return String(a.name || '').localeCompare(String(b.name || '')) * mult;
    }
    const va = a[key];
    const vb = b[key];
    const aNull = va === null || va === undefined || !Number.isFinite(Number(va));
    const bNull = vb === null || vb === undefined || !Number.isFinite(Number(vb));
    if (aNull && bNull) return 0;
    if (aNull) return 1;
    if (bNull) return -1;
    return (Number(va) - Number(vb)) * mult;
  }

  function renderResultAnalysisView() {
    const rawList = (window.state?.results?.data || []).filter(Boolean);
    const tbody = document.getElementById('raTableBody');
    const emptyEl = document.getElementById('raEmptyState');
    const countEl = document.getElementById('raTableCountText');
    const metaEl = document.getElementById('raHeaderMeta');
    const kpiEl = document.getElementById('raSummaryStrip');
    if (!tbody) return;

    // Update sort arrows
    document.querySelectorAll('[data-rasort]').forEach(el => {
      const k = el.getAttribute('data-rasort');
      el.textContent = k === raState.sortKey ? (raState.sortDir === 'asc' ? '↑' : '↓') : '';
    });

    // Normalize + filter results
    const normalized = [];
    for (const w of rawList) {
      if (raState.quarter !== 'all') {
        const q = raState.quarter;
        const wq = w.quarter || w.quarter_label || '';
        if (q === 'H1 FY27') {
          if (!w.is_half_yearly && wq !== 'H1 FY27') continue;
        } else if (q === 'Q2 FY27') {
          if (w.is_half_yearly || wq !== 'Q2 FY27') continue;
        } else if (wq !== q) {
          continue;
        }
      }
      if (!_matchesRaStrategy(w, raState.strategy)) continue;
      if (!_matchesRaScoreTier(w, raState.scoreTier)) continue;

      const sym = cleanSym(w.symbol || w.raw_symbol);
      if (!sym) continue;
      const meta = getSymbolMeta(sym) || {};
      const customSector = meta.cs || 'Unclassified';
      const customSubsector = meta.css || customSector;
      const mcap = meta.mcap ?? w.valuation?.mcap_cr ?? (w.valuation?.market_cap ? w.valuation.market_cap / 1e7 : null);

      const enriched = {
        symbol: sym,
        name: w.company || sym,
        company: w.company || sym,
        custom_sector: customSector,
        custom_subsector: customSubsector,
        quarter: w.quarter || w.quarter_label || '',
        filing_date: w.filing_date || w.date || '',
        rev_yoy: _extractResultMetric(w, 'revenue', 'yoy'),
        rev_qoq: _extractResultMetric(w, 'revenue', 'qoq'),
        ebitda_yoy: _extractResultMetric(w, 'ebitda', 'yoy'),
        ebitda_qoq: _extractResultMetric(w, 'ebitda', 'qoq'),
        pat_yoy: _extractResultMetric(w, 'pat', 'yoy'),
        pat_qoq: _extractResultMetric(w, 'pat', 'qoq'),
        opm: _extractResultMetric(w, 'opm', 'curr'),
        opm_bps: w.study?.opm_bps_yoy ?? null,
        score: Number(w.study?.score ?? w.score ?? 0),
        tier: w.study?.tier || '',
        mcap: mcap !== null && Number.isFinite(Number(mcap)) ? Number(mcap) : null,
        mcap_cr: mcap !== null && Number.isFinite(Number(mcap)) ? Number(mcap) : null,
        signals: [
          w.study?.is_study ? 'Study' : null,
          w.study?.is_turnaround ? 'Turnaround' : null,
          w.study?.is_margin_exp ? 'Margin Exp' : null,
          w.study?.is_op_leverage ? 'Op Lev' : null,
          w.study?.is_high_growth ? 'High Growth' : null,
          w.study?.is_qoq_growth ? 'QoQ+' : null,
          w.study?.is_pe_contracted ? 'P/E↓' : null,
        ].filter(Boolean),
      };

      if (!matchesCrossFilter('ra', sym, enriched)) continue;
      normalized.push(enriched);
    }

    raState.lastRows = normalized;

    // Group into Sector -> Sub-Sector -> Companies
    const secMap = new Map();
    for (const row of normalized) {
      if (!secMap.has(row.custom_sector)) secMap.set(row.custom_sector, new Map());
      const subMap = secMap.get(row.custom_sector);
      if (!subMap.has(row.custom_subsector)) subMap.set(row.custom_subsector, []);
      subMap.get(row.custom_subsector).push(row);
    }

    const sectorNodes = [];
    for (const [secName, subMap] of secMap.entries()) {
      const secCompanies = [];
      const subNodes = [];
      for (const [subName, comps] of subMap.entries()) {
        secCompanies.push(...comps);
        comps.sort((a, b) => _compareNodes(a, b, raState.sortKey, raState.sortDir));
        const posPat = comps.filter(c => c.pat_yoy !== null && c.pat_yoy > 0).length;
        subNodes.push({
          name: subName,
          sector: secName,
          key: `${secName}:::${subName}`,
          count: comps.length,
          rev_yoy: medianOf(comps.map(c => c.rev_yoy)),
          rev_qoq: medianOf(comps.map(c => c.rev_qoq)),
          ebitda_yoy: medianOf(comps.map(c => c.ebitda_yoy)),
          ebitda_qoq: medianOf(comps.map(c => c.ebitda_qoq)),
          pat_yoy: medianOf(comps.map(c => c.pat_yoy)),
          pat_qoq: medianOf(comps.map(c => c.pat_qoq)),
          opm: medianOf(comps.map(c => c.opm)),
          score: comps.length ? Math.round(comps.reduce((s, c) => s + (c.score || 0), 0) / comps.length) : null,
          mcap: comps.reduce((s, c) => s + (c.mcap || 0), 0),
          pos_pct: comps.length ? Math.round((posPat / comps.length) * 100) : 0,
          companies: comps,
        });
      }
      subNodes.sort((a, b) => _compareNodes(a, b, raState.sortKey, raState.sortDir));
      const posPatSec = secCompanies.filter(c => c.pat_yoy !== null && c.pat_yoy > 0).length;
      sectorNodes.push({
        name: secName,
        count: secCompanies.length,
        subCount: subNodes.length,
        rev_yoy: medianOf(secCompanies.map(c => c.rev_yoy)),
        rev_qoq: medianOf(secCompanies.map(c => c.rev_qoq)),
        ebitda_yoy: medianOf(secCompanies.map(c => c.ebitda_yoy)),
        ebitda_qoq: medianOf(secCompanies.map(c => c.ebitda_qoq)),
        pat_yoy: medianOf(secCompanies.map(c => c.pat_yoy)),
        pat_qoq: medianOf(secCompanies.map(c => c.pat_qoq)),
        opm: medianOf(secCompanies.map(c => c.opm)),
        score: secCompanies.length ? Math.round(secCompanies.reduce((s, c) => s + (c.score || 0), 0) / secCompanies.length) : null,
        mcap: secCompanies.reduce((s, c) => s + (c.mcap || 0), 0),
        pos_pct: secCompanies.length ? Math.round((posPatSec / secCompanies.length) * 100) : 0,
        subsectors: subNodes,
      });
    }

    sectorNodes.sort((a, b) => _compareNodes(a, b, raState.sortKey, raState.sortDir));

    // Auto-expand top 2 sectors on first visit (or all when filtered narrowly)
    if (!raState.initializedExpand && sectorNodes.length > 0) {
      raState.initializedExpand = true;
      sectorNodes.slice(0, 2).forEach(sn => {
        raState.expandedSectors.add(sn.name);
        if (sn.subsectors[0]) raState.expandedSubsectors.add(sn.subsectors[0].key);
      });
    }
    const autoExpandAll = normalized.length <= 25 && (hasActiveCrossFilter('ra') || raState.strategy !== 'all' || raState.scoreTier !== 'all');

    if (metaEl) {
      metaEl.textContent = `${normalized.length.toLocaleString('en-IN')} company results across ${sectorNodes.length} custom sectors · Zero-overlap hierarchy`;
    }
    if (countEl) {
      countEl.textContent = `${sectorNodes.length} sectors · ${normalized.length.toLocaleString('en-IN')} companies`;
    }

    // KPI Summary Strip
    if (kpiEl) {
      const medRevY = medianOf(normalized.map(r => r.rev_yoy));
      const medPatY = medianOf(normalized.map(r => r.pat_yoy));
      const medPatQ = medianOf(normalized.map(r => r.pat_qoq));
      const eliteCnt = normalized.filter(r => r.score >= 80).length;
      kpiEl.innerHTML = `
        <div class="bg-white dark:bg-slate-900 rounded-xl border border-slate-200 dark:border-slate-800 px-4 py-3">
          <div class="text-[11px] text-slate-500 dark:text-slate-400">Matched Results</div>
          <div class="text-lg font-bold font-mono tabular-nums text-slate-900 dark:text-white mt-0.5">${normalized.length.toLocaleString('en-IN')}</div>
          <div class="text-[11px] text-slate-400 font-mono tabular-nums">${sectorNodes.length} custom sectors</div>
        </div>
        <div class="bg-white dark:bg-slate-900 rounded-xl border border-slate-200 dark:border-slate-800 px-4 py-3">
          <div class="text-[11px] text-slate-500 dark:text-slate-400">Median Sales YoY</div>
          <div class="text-lg font-bold font-mono tabular-nums mt-0.5 ${pctClass(medRevY)}">${fmtPct(medRevY)}</div>
          <div class="text-[11px] text-slate-400">Top-line growth</div>
        </div>
        <div class="bg-white dark:bg-slate-900 rounded-xl border border-slate-200 dark:border-slate-800 px-4 py-3">
          <div class="text-[11px] text-slate-500 dark:text-slate-400">Median PAT YoY / QoQ</div>
          <div class="text-lg font-bold font-mono tabular-nums mt-0.5 ${pctClass(medPatY)}">${fmtPct(medPatY)} <span class="text-xs font-normal text-slate-400">/</span> <span class="text-sm ${pctClass(medPatQ)}">${fmtPct(medPatQ)}</span></div>
          <div class="text-[11px] text-slate-400">Bottom-line momentum</div>
        </div>
        <div class="bg-white dark:bg-slate-900 rounded-xl border border-slate-200 dark:border-slate-800 px-4 py-3">
          <div class="text-[11px] text-slate-500 dark:text-slate-400">Elite Disclosed (&ge;80)</div>
          <div class="text-lg font-bold font-mono tabular-nums text-emerald-600 dark:text-emerald-400 mt-0.5">${eliteCnt.toLocaleString('en-IN')}</div>
          <div class="text-[11px] text-slate-400 font-mono tabular-nums">${normalized.length ? Math.round((eliteCnt / normalized.length) * 100) : 0}% of cohort</div>
        </div>`;
    }

    if (!sectorNodes.length) {
      tbody.innerHTML = '';
      emptyEl?.classList.remove('hidden');
      return;
    }
    emptyEl?.classList.add('hidden');

    const htmlParts = [];
    for (const sec of sectorNodes) {
      const secOpen = autoExpandAll || raState.expandedSectors.has(sec.name);
      const secEsc = esc(sec.name).replace(/'/g, "\\'");
      const scoreCls = sec.score >= 70 ? 'text-emerald-600 dark:text-emerald-400' : sec.score >= 50 ? 'text-blue-600 dark:text-blue-400' : 'text-slate-600 dark:text-slate-300';
      htmlParts.push(`
        <tr onclick="toggleResultAnalysisSector('${secEsc}')"
          class="bg-slate-50/90 dark:bg-slate-800/60 hover:bg-slate-100/90 dark:hover:bg-slate-800 cursor-pointer transition-colors font-semibold">
          <td class="py-2.5 px-4 text-slate-900 dark:text-white whitespace-nowrap">
            <span class="inline-block w-4 text-slate-400 font-mono">${secOpen ? '▾' : '▸'}</span>
            <span>${esc(sec.name)}</span>
            <span class="ml-1.5 text-[11px] font-mono tabular-nums text-slate-400 font-normal">${sec.count} cos · ${sec.subCount} ind</span>
          </td>
          <td class="py-2.5 px-2.5 text-right font-mono tabular-nums ${pctClass(sec.rev_yoy)}">${fmtPct(sec.rev_yoy)}</td>
          <td class="py-2.5 px-2.5 text-right font-mono tabular-nums ${pctClass(sec.rev_qoq)}">${fmtPct(sec.rev_qoq)}</td>
          <td class="py-2.5 px-2.5 text-right font-mono tabular-nums ${pctClass(sec.ebitda_yoy)}">${fmtPct(sec.ebitda_yoy)}</td>
          <td class="py-2.5 px-2.5 text-right font-mono tabular-nums ${pctClass(sec.ebitda_qoq)}">${fmtPct(sec.ebitda_qoq)}</td>
          <td class="py-2.5 px-2.5 text-right font-mono tabular-nums ${pctClass(sec.pat_yoy)}">${fmtPct(sec.pat_yoy)}</td>
          <td class="py-2.5 px-2.5 text-right font-mono tabular-nums ${pctClass(sec.pat_qoq)}">${fmtPct(sec.pat_qoq)}</td>
          <td class="py-2.5 px-2.5 text-right font-mono tabular-nums text-slate-700 dark:text-slate-300">${sec.opm !== null ? `${sec.opm.toFixed(1)}%` : '—'}</td>
          <td class="py-2.5 px-2.5 text-right font-mono tabular-nums ${scoreCls}">${sec.score ?? '—'}</td>
          <td class="py-2.5 px-2.5 text-[11px] font-normal text-slate-500 dark:text-slate-400 whitespace-nowrap">Medians across sector</td>
          <td class="py-2.5 px-4 text-right font-mono tabular-nums whitespace-nowrap">
            <span class="text-slate-700 dark:text-slate-200">${sec.pos_pct}% PAT+</span>
          </td>
        </tr>`);

      if (!secOpen) continue;

      for (const sub of sec.subsectors) {
        const subOpen = autoExpandAll || raState.expandedSubsectors.has(sub.key);
        const subKeyEsc = esc(sub.key).replace(/'/g, "\\'");
        htmlParts.push(`
          <tr onclick="toggleResultAnalysisSubsector('${subKeyEsc}')"
            class="bg-white dark:bg-slate-900 hover:bg-slate-50 dark:hover:bg-slate-800/40 cursor-pointer transition-colors">
            <td class="py-2 pl-8 pr-4 text-slate-700 dark:text-slate-200 font-medium whitespace-nowrap">
              <span class="inline-block w-4 text-slate-400 font-mono">${subOpen ? '▾' : '▸'}</span>
              <span>${esc(sub.name)}</span>
              <span class="ml-1.5 text-[11px] font-mono tabular-nums text-slate-400">${sub.count}</span>
            </td>
            <td class="py-2 px-2.5 text-right font-mono tabular-nums ${pctClass(sub.rev_yoy)}">${fmtPct(sub.rev_yoy)}</td>
            <td class="py-2 px-2.5 text-right font-mono tabular-nums ${pctClass(sub.rev_qoq)}">${fmtPct(sub.rev_qoq)}</td>
            <td class="py-2 px-2.5 text-right font-mono tabular-nums ${pctClass(sub.ebitda_yoy)}">${fmtPct(sub.ebitda_yoy)}</td>
            <td class="py-2 px-2.5 text-right font-mono tabular-nums ${pctClass(sub.ebitda_qoq)}">${fmtPct(sub.ebitda_qoq)}</td>
            <td class="py-2 px-2.5 text-right font-mono tabular-nums ${pctClass(sub.pat_yoy)}">${fmtPct(sub.pat_yoy)}</td>
            <td class="py-2 px-2.5 text-right font-mono tabular-nums ${pctClass(sub.pat_qoq)}">${fmtPct(sub.pat_qoq)}</td>
            <td class="py-2 px-2.5 text-right font-mono tabular-nums text-slate-600 dark:text-slate-400">${sub.opm !== null ? `${sub.opm.toFixed(1)}%` : '—'}</td>
            <td class="py-2 px-2.5 text-right font-mono tabular-nums text-slate-700 dark:text-slate-300">${sub.score ?? '—'}</td>
            <td class="py-2 px-2.5 text-[11px] text-slate-400">Industry median</td>
            <td class="py-2 px-4 text-right font-mono tabular-nums text-slate-600 dark:text-slate-400 whitespace-nowrap">${sub.pos_pct}% PAT+</td>
          </tr>`);

        if (!subOpen) continue;

        for (const c of sub.companies) {
          const safeSym = esc(c.symbol);
          const scCls = c.score >= 80
            ? 'text-emerald-600 dark:text-emerald-400 font-bold'
            : c.score >= 65
              ? 'text-blue-600 dark:text-blue-400 font-semibold'
              : c.score >= 45
                ? 'text-amber-600 dark:text-amber-400'
                : 'text-rose-600 dark:text-rose-400';
          const opmBpsStr = c.opm_bps != null ? ` (${c.opm_bps > 0 ? '+' : ''}${Math.round(c.opm_bps)})` : '';
          const sigText = c.signals.length
            ? c.signals.slice(0, 3).join(' · ')
            : '—';
          htmlParts.push(`
            <tr class="hover:bg-slate-50/80 dark:hover:bg-slate-800/30 transition-colors">
              <td class="py-2 pl-12 pr-4 max-w-[260px]">
                <button type="button" onclick="switchView('stock','${safeSym}')"
                  class="text-left font-semibold text-slate-900 dark:text-slate-100 hover:text-blue-600 dark:hover:text-blue-400 cursor-pointer block truncate max-w-full">
                  ${esc(c.company)}
                </button>
                <div class="text-[10px] font-mono text-slate-400 truncate">${safeSym}${c.quarter ? ` · ${esc(c.quarter)}` : ''}${c.filing_date ? ` · ${esc(c.filing_date)}` : ''}</div>
              </td>
              <td class="py-2 px-2.5 text-right font-mono tabular-nums ${pctClass(c.rev_yoy)}">${fmtPct(c.rev_yoy)}</td>
              <td class="py-2 px-2.5 text-right font-mono tabular-nums ${pctClass(c.rev_qoq)}">${fmtPct(c.rev_qoq)}</td>
              <td class="py-2 px-2.5 text-right font-mono tabular-nums ${pctClass(c.ebitda_yoy)}">${fmtPct(c.ebitda_yoy)}</td>
              <td class="py-2 px-2.5 text-right font-mono tabular-nums ${pctClass(c.ebitda_qoq)}">${fmtPct(c.ebitda_qoq)}</td>
              <td class="py-2 px-2.5 text-right font-mono tabular-nums ${pctClass(c.pat_yoy)}">${fmtPct(c.pat_yoy)}</td>
              <td class="py-2 px-2.5 text-right font-mono tabular-nums ${pctClass(c.pat_qoq)}">${fmtPct(c.pat_qoq)}</td>
              <td class="py-2 px-2.5 text-right font-mono tabular-nums text-slate-700 dark:text-slate-300 whitespace-nowrap">${c.opm !== null ? `${c.opm.toFixed(1)}%` : '—'}<span class="text-[10px] text-slate-400">${opmBpsStr}</span></td>
              <td class="py-2 px-2.5 text-right font-mono tabular-nums ${scCls}">${c.score}</td>
              <td class="py-2 px-2.5 text-[11px] text-slate-600 dark:text-slate-300 max-w-[190px] truncate" title="${esc(c.signals.join(' · '))}">${esc(sigText)}</td>
              <td class="py-2 px-4 text-right font-mono tabular-nums text-slate-700 dark:text-slate-300 whitespace-nowrap">${fmtMcapCr(c.mcap)}</td>
            </tr>`);
        }
      }
    }

    tbody.innerHTML = htmlParts.join('');
    if (typeof window.refreshLucideIcons === 'function') window.refreshLucideIcons();
  }

  window.exportResultAnalysisCsv = function () {
    const rows = raState.lastRows || [];
    if (!rows.length) return;
    const headers = ['Custom Sector', 'Sub-Sector', 'Symbol', 'Company', 'Quarter', 'Filing Date', 'Rev YoY %', 'Rev QoQ %', 'Op.Profit YoY %', 'Op.Profit QoQ %', 'PAT YoY %', 'PAT QoQ %', 'OPM %', 'Score', 'Signals', 'MCap Cr'];
    const lines = [headers.join(',')];
    rows.forEach(r => {
      lines.push([
        `"${String(r.custom_sector).replace(/"/g, '""')}"`,
        `"${String(r.custom_subsector).replace(/"/g, '""')}"`,
        r.symbol,
        `"${String(r.company).replace(/"/g, '""')}"`,
        `"${r.quarter}"`,
        `"${r.filing_date}"`,
        r.rev_yoy ?? '',
        r.rev_qoq ?? '',
        r.ebitda_yoy ?? '',
        r.ebitda_qoq ?? '',
        r.pat_yoy ?? '',
        r.pat_qoq ?? '',
        r.opm ?? '',
        r.score ?? '',
        `"${r.signals.join('; ')}"`,
        r.mcap ?? '',
      ].join(','));
    });
    const blob = new Blob([lines.join('\n')], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `result_analysis_${new Date().toISOString().slice(0, 10)}.csv`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  };

  // ==========================================================================
  // 4. EQUAL-WEIGHTED CUSTOM SECTOR TRACKER & CONSTITUENTS OVERLAY
  // ==========================================================================
  const stState = {
    weighting: 'equal',
    sectionMode: 'perf', // 'perf' | 'ema_breadth'
    viewMode: 'hierarchy', // 'hierarchy' | 'subsectors'
    data: null,
    sortKey: 'ret_10w',
    sortDir: 'desc',
    emaSortKey: 'breadth_40w_pct',
    emaSortDir: 'desc',
    expandedSectors: new Set(),
    expandedSubsectors: new Set(),
    constituentsCache: {},
    constituentsErrors: {},
    constituentsPromises: {},
    overlaySector: null,
    overlaySubsector: 'ALL',
    overlayMaFilter: 'ALL',
    overlayConstituents: [],
    overlayIsBfsi: false,
    overlaySortKey: 'mcap_cr',
    overlaySortDir: 'desc',
    syncPoller: null,
    loadingPromise: null,
    loadingWeighting: null,
  };

  function _fmtPrice(v) {
    if (v === null || v === undefined || !Number.isFinite(Number(v))) return '—';
    return `₹${Number(v).toLocaleString('en-IN', { maximumFractionDigits: 1 })}`;
  }

  function _fmtMulti(v, suffix = '%') {
    if (v === null || v === undefined || !Number.isFinite(Number(v))) return '—';
    return `${Number(v).toFixed(1)}${suffix}`;
  }

  async function _ensureSectorConstituentsCached(sectorName, forceRetry = false) {
    if (!sectorName) return [];
    if (!forceRetry && Array.isArray(stState.constituentsCache[sectorName])) {
      return stState.constituentsCache[sectorName];
    }
    if (stState.constituentsPromises[sectorName]) {
      return stState.constituentsPromises[sectorName];
    }
    stState.constituentsErrors[sectorName] = null;
    const p = _fetchJson(`/api/custom-sectors/constituents?sector=${encodeURIComponent(sectorName)}`)
      .then(payload => {
        const list = Array.isArray(payload?.constituents) ? payload.constituents : [];
        stState.constituentsCache[sectorName] = list;
        stState.constituentsErrors[sectorName] = null;
        return list;
      })
      .catch(err => {
        console.warn(`Constituents preload failed for ${sectorName}:`, err);
        stState.constituentsErrors[sectorName] = err?.message || 'Failed to load constituents';
        return null;
      })
      .finally(() => {
        delete stState.constituentsPromises[sectorName];
        if (window.state?.activeView === 'sectorTracker') {
          renderSectorTrackerView();
        }
      });
    stState.constituentsPromises[sectorName] = p;
    return p;
  }

  window.retrySectorConstituents = function (secName) {
    if (!secName) return;
    _ensureSectorConstituentsCached(secName, true);
    renderSectorTrackerView();
  };

  window.loadSectorTrackerView = async function (forceRefresh = false) {
    const targetW = stState.weighting === 'mcap' ? 'mcap' : 'equal';
    if (stState.loadingPromise && stState.loadingWeighting === targetW && !forceRefresh) {
      return stState.loadingPromise;
    }

    const metaEl = document.getElementById('stHeaderMeta');
    const tbody = document.getElementById('stTableBody');
    const emptyEl = document.getElementById('stEmptyState');
    const countEl = document.getElementById('stTableCount');
    if (metaEl) metaEl.textContent = `Computing ${targetW === 'mcap' ? 'MCap-weighted' : 'equal-weighted'} 10W/20W/40W custom sector price & fundamental composites...`;
    if (countEl) countEl.textContent = 'Loading...';
    emptyEl?.classList.add('hidden');
    if (tbody && (!stState.data || stState.data.weighting !== targetW || forceRefresh)) {
      tbody.innerHTML = '<tr><td colspan="15" class="py-12 text-center text-xs text-slate-400">Loading custom sector 10W/20W/40W price &amp; fundamental trackers...</td></tr>';
    }
    if (forceRefresh) {
      stState.constituentsCache = {};
      stState.constituentsErrors = {};
    }

    renderCrossFilterBar('st', 'stCrossFilterMount', {}, () => renderSectorTrackerView());

    const run = async () => {
      try {
        const qs = `weighting=${encodeURIComponent(targetW)}${forceRefresh ? '&force_refresh=true' : ''}`;
        const [, trackerRes] = await Promise.allSettled([
          ensureTaxonomyLoaded(forceRefresh),
          _fetchJson(`/api/custom-sectors/tracker?${qs}`),
          _ensureUserListsHydrated(),
        ]);

        if (trackerRes.status === 'rejected') {
          throw trackerRes.reason || new Error('Failed to load Sector Tracker data');
        }
        const payload = trackerRes.value;
        if (!payload || !Array.isArray(payload.sectors)) {
          throw new Error('Unexpected Sector Tracker payload');
        }
        stState.data = payload;
        renderCrossFilterBar('st', 'stCrossFilterMount', {}, () => renderSectorTrackerView());
        renderSectorTrackerView();
        _updateSyncButtonUi(stState.data?.sync_status);
        if (stState.data?.sync_status?.running) _startSyncStatusPoller();
      } catch (err) {
        console.error('Sector Tracker load error:', err);
        const msg = err?.message || 'Error';
        if (metaEl) metaEl.textContent = `Could not load Sector Tracker: ${msg}`;
        if (countEl) countEl.textContent = 'Load failed';
        if (tbody) {
          tbody.innerHTML = `
            <tr>
              <td colspan="15" class="py-12 text-center space-y-2">
                <div class="text-xs text-rose-500 font-medium">Failed to load Custom Sector Tracker (${esc(msg)})</div>
                <button type="button" onclick="window.loadSectorTrackerView(true)"
                  class="px-3 py-1.5 rounded-lg text-xs font-semibold bg-slate-900 dark:bg-white text-white dark:text-slate-950 cursor-pointer">
                  Retry
                </button>
              </td>
            </tr>`;
        }
      } finally {
        stState.loadingPromise = null;
        stState.loadingWeighting = null;
      }
    };

    stState.loadingWeighting = targetW;
    stState.loadingPromise = run();
    return stState.loadingPromise;
  };

  window.setSectorTrackerWeighting = function (w) {
    stState.weighting = w === 'mcap' ? 'mcap' : 'equal';
    const bEq = document.getElementById('stWeightEqual');
    const bMc = document.getElementById('stWeightMcap');
    const act = 'px-2.5 py-1 rounded-md text-xs font-semibold bg-white dark:bg-slate-700 text-slate-900 dark:text-white shadow-2xs cursor-pointer whitespace-nowrap';
    const inact = 'px-2.5 py-1 rounded-md text-xs font-medium text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white cursor-pointer whitespace-nowrap';
    if (bEq) bEq.className = stState.weighting === 'equal' ? act : inact;
    if (bMc) bMc.className = stState.weighting === 'mcap' ? act : inact;
    window.loadSectorTrackerView(false);
  };

  window.setSectorTrackerSectionMode = function (mode) {
    stState.sectionMode = mode === 'ema_breadth' ? 'ema_breadth' : 'perf';
    const bPerf = document.getElementById('stSectionModePerf');
    const bEma = document.getElementById('stSectionModeEma');
    const secPerf = document.getElementById('stPerfSection');
    const secEma = document.getElementById('stEmaBreadthSection');
    const act = 'px-2.5 py-1 rounded-md text-xs font-semibold bg-white dark:bg-slate-700 text-slate-900 dark:text-white shadow-2xs cursor-pointer whitespace-nowrap';
    const inact = 'px-2.5 py-1 rounded-md text-xs font-medium text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white cursor-pointer whitespace-nowrap';
    if (bPerf) bPerf.className = stState.sectionMode === 'perf' ? act : inact;
    if (bEma) bEma.className = stState.sectionMode === 'ema_breadth' ? act : inact;
    if (secPerf) secPerf.classList.toggle('hidden', stState.sectionMode !== 'perf');
    if (secEma) secEma.classList.toggle('hidden', stState.sectionMode !== 'ema_breadth');
    if (stState.data) {
      if (stState.sectionMode === 'ema_breadth') renderSectorEmaBreadthTable();
      else renderSectorTrackerView();
    }
  };

  window.sortSectorEmaBy = function (key) {
    if (stState.emaSortKey === key) {
      stState.emaSortDir = stState.emaSortDir === 'desc' ? 'asc' : 'desc';
    } else {
      stState.emaSortKey = key;
      stState.emaSortDir = key === 'name' ? 'asc' : 'desc';
    }
    renderSectorEmaBreadthTable();
  };

  window.setSectorTrackerViewMode = function (mode) {
    stState.viewMode = mode === 'subsectors' ? 'subsectors' : 'hierarchy';
    const bHier = document.getElementById('stModeHierarchy');
    const bSub = document.getElementById('stModeSubsectors');
    const expBtn = document.getElementById('stExpandAllBtn');
    const colHdr = document.getElementById('stColNameHeader');
    const act = 'px-2.5 py-1 rounded-md text-[11px] font-semibold bg-white dark:bg-slate-700 text-slate-900 dark:text-white shadow-2xs cursor-pointer whitespace-nowrap';
    const inact = 'px-2.5 py-1 rounded-md text-[11px] font-medium text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white cursor-pointer whitespace-nowrap';
    if (bHier) bHier.className = stState.viewMode === 'hierarchy' ? act : inact;
    if (bSub) bSub.className = stState.viewMode === 'subsectors' ? act : inact;
    if (expBtn) expBtn.classList.toggle('hidden', stState.viewMode !== 'hierarchy');
    if (colHdr) colHdr.textContent = stState.viewMode === 'subsectors' ? 'Sub-Sector (Parent Sector)' : 'Sector / Sub-Sector';
    renderSectorTrackerView();
  };

  window.toggleAllSectorTrackerNodes = function () {
    const sectors = stState.data?.sectors || [];
    const anyCollapsed = sectors.some(s => !stState.expandedSectors.has(s.name));
    if (anyCollapsed) {
      sectors.forEach(s => {
        stState.expandedSectors.add(s.name);
        if ((s.subsectors || []).length <= 1 && !stState.constituentsCache[s.name]) {
          _ensureSectorConstituentsCached(s.name);
        }
      });
    } else {
      stState.expandedSectors.clear();
      stState.expandedSubsectors.clear();
    }
    renderSectorTrackerView();
  };

  window.sortSectorTrackerBy = function (key) {
    if (stState.sortKey === key) {
      stState.sortDir = stState.sortDir === 'desc' ? 'asc' : 'desc';
    } else {
      stState.sortKey = key;
      stState.sortDir = key === 'name' ? 'asc' : 'desc';
    }
    renderSectorTrackerView();
  };

  window.toggleSectorTrackerSubsectors = function (secName) {
    if (stState.expandedSectors.has(secName)) {
      stState.expandedSectors.delete(secName);
    } else {
      stState.expandedSectors.add(secName);
      // Preload sector constituents immediately so sub-sector drills are instant
      _ensureSectorConstituentsCached(secName);
    }
    renderSectorTrackerView();
  };

  window.expandAllSubsectorsForSector = function (secName) {
    const secObj = (stState.data?.sectors || []).find(s => s.name === secName);
    if (!secObj) return;
    stState.expandedSectors.add(secName);
    const subs = secObj.subsectors || [];
    const allOpen = subs.every(sub => stState.expandedSubsectors.has(`${secName}:::${sub.name}`));
    if (allOpen) {
      subs.forEach(sub => stState.expandedSubsectors.delete(`${secName}:::${sub.name}`));
    } else {
      subs.forEach(sub => stState.expandedSubsectors.add(`${secName}:::${sub.name}`));
      _ensureSectorConstituentsCached(secName);
    }
    renderSectorTrackerView();
  };

  window.toggleSectorTrackerInlineSubsector = function (secName, subName) {
    const subKey = `${secName}:::${subName}`;
    if (stState.expandedSubsectors.has(subKey)) {
      stState.expandedSubsectors.delete(subKey);
    } else {
      stState.expandedSubsectors.add(subKey);
      _ensureSectorConstituentsCached(secName);
    }
    renderSectorTrackerView();
  };

  function _formatValRatio(val, covCnt, totalCnt, covPct, suffix = '', isBfsiDe = false) {
    if (isBfsiDe) {
      return '<span class="text-slate-400 dark:text-slate-500" title="Debt/Equity is not applicable to Banks & NBFCs">N/A</span>';
    }
    if (val === null || val === undefined) {
      return `<span class="text-slate-400 dark:text-slate-500" title="Hidden to avoid inaccuracy: ${covCnt}/${totalCnt} (${covPct}%) reporting">—</span>`;
    }
    const dec = suffix === '%' ? 1 : 2;
    return `<span class="text-slate-800 dark:text-slate-200" title="Median across ${covCnt}/${totalCnt} (${covPct}%) reporting constituents">${Number(val).toFixed(dec)}${suffix}</span>`;
  }

  function _formatGroupPct(val, covCnt, totalCnt, covPct, label = 'Median') {
    if (val === null || val === undefined || !Number.isFinite(Number(val))) {
      return `<span class="text-slate-400 dark:text-slate-500" title="${covCnt}/${totalCnt} (${covPct}%) reporting">—</span>`;
    }
    return `<span class="${pctClass(val)}" title="${label} across ${covCnt}/${totalCnt} (${covPct}%) reporting constituents">${fmtPct(val)}</span>`;
  }

  function _renderRoeRoceCell(roe, roce, roeCov, roceCov, totalCnt, isStock = false) {
    const roeStr = roe != null ? `${Number(roe).toFixed(1)}%` : '—';
    const roceStr = roce != null ? `${Number(roce).toFixed(1)}%` : '—';
    const title = isStock
      ? `ROE ${roeStr} · ROCE ${roceStr}`
      : `Median ROE (${roeCov}/${totalCnt}) · ROCE (${roceCov}/${totalCnt})`;
    return `
      <div class="leading-tight" title="${esc(title)}">
        <div class="text-[11px] text-slate-800 dark:text-slate-200">${roeStr}</div>
        <div class="text-[10px] text-slate-400 dark:text-slate-500">ROCE ${roceStr}</div>
      </div>`;
  }

  function _renderInlineConstituentRows(secName, subName = 'ALL', indentClass = 'pl-11') {
    const cached = stState.constituentsCache[secName];
    const errMsg = stState.constituentsErrors[secName];
    const secArg = esc(secName).replace(/'/g, "\\'");
    const subArg = esc(subName).replace(/'/g, "\\'");

    if (errMsg) {
      return `
        <tr class="bg-slate-50/40 dark:bg-slate-950/30">
          <td colspan="15" class="py-3 ${indentClass} pr-4 text-[11px] text-rose-500 flex items-center gap-2">
            <span>Could not load stocks for ${esc(subName && subName !== 'ALL' ? subName : secName)} (${esc(errMsg)})</span>
            <button type="button" onclick="event.stopPropagation(); retrySectorConstituents('${secArg}')"
              class="px-2 py-0.5 rounded bg-slate-900 dark:bg-white text-white dark:text-slate-950 text-[10px] font-semibold cursor-pointer">Retry</button>
          </td>
        </tr>`;
    }

    if (!Array.isArray(cached)) {
      return `
        <tr class="bg-slate-50/40 dark:bg-slate-950/30">
          <td colspan="15" class="py-3 ${indentClass} pr-4 text-[11px] text-slate-400">
            Loading stocks for ${esc(subName && subName !== 'ALL' ? subName : secName)}...
          </td>
        </tr>`;
    }

    const isBfsi = secName.trim().toUpperCase() === 'BFSI';
    const filtered = cached.filter(c => {
      if (subName && subName !== 'ALL' && c.custom_subsector !== subName) return false;
      if (!matchesCrossFilter('st', c.symbol, c)) return false;
      return true;
    });

    if (!filtered.length) {
      return `
        <tr class="bg-slate-50/40 dark:bg-slate-950/30">
          <td colspan="15" class="py-3 ${indentClass} pr-4 text-[11px] text-slate-400">
            No constituent stocks match the active cross-filters.
          </td>
        </tr>`;
    }

    const maxPreview = 15;
    const preview = filtered.slice(0, maxPreview);
    const out = [];

    for (const c of preview) {
      const safeSym = esc(c.symbol);
      const peStr = c.pe != null && c.pe > 0 && c.pe < 500 ? `${Number(c.pe).toFixed(1)}x` : '—';
      const deStr = isBfsi ? 'N/A' : (c.de != null ? Number(c.de).toFixed(2) : '—');
      const cmpStr = _fmtPrice(c.cmp);
      const renderWCell = (retVal, maVal, wLabel) => `
        <div class="leading-tight">
          <div class="text-[11px] ${pctClass(retVal)}">${fmtPct(retVal)}</div>
          <div class="text-[10px] text-slate-400 dark:text-slate-500">${maVal != null ? `${wLabel} ${_fmtPrice(maVal)}` : '—'}</div>
        </div>`;

      out.push(`
        <tr class="bg-slate-50/30 dark:bg-slate-950/25 hover:bg-slate-100/60 dark:hover:bg-slate-800/30 transition-colors">
          <td class="py-1.5 ${indentClass} pr-3 max-w-[260px]">
            <div class="min-w-0">
              <button type="button" onclick="event.stopPropagation(); switchView('stock','${safeSym}')"
                class="text-xs font-medium text-slate-800 dark:text-slate-100 hover:text-blue-600 dark:hover:text-blue-400 cursor-pointer truncate text-left block max-w-full">
                ${esc(c.company_name || safeSym)}
              </button>
              <div class="text-[10px] font-mono tabular-nums text-slate-400">${safeSym} · CMP ${cmpStr}${c.latest_quarter ? ` · ${esc(c.latest_quarter)}` : ''}</div>
            </div>
          </td>
          <td class="py-1.5 px-2 text-right font-mono tabular-nums text-[11px] text-slate-400">1</td>
          <td class="py-1.5 px-2 text-right font-mono tabular-nums text-[11px] text-slate-700 dark:text-slate-300 whitespace-nowrap">${fmtMcapCr(c.mcap_cr)}</td>
          <td class="py-1.5 px-2 text-right font-mono tabular-nums whitespace-nowrap">${renderWCell(c.ret_10w, c.ma_10w, '10W')}</td>
          <td class="py-1.5 px-2 text-right font-mono tabular-nums whitespace-nowrap">${renderWCell(c.ret_20w, c.ma_20w, '20W')}</td>
          <td class="py-1.5 px-2 text-right font-mono tabular-nums whitespace-nowrap">${renderWCell(c.ret_40w, c.ma_40w, '40W')}</td>
          <td class="py-1.5 px-2 text-right font-mono tabular-nums whitespace-nowrap">
            <div class="leading-tight">
              <div class="text-[11px] ${pctClass(c.sales_yoy)}">${fmtPct(c.sales_yoy)}</div>
              ${c.sales_qoq != null ? `<div class="text-[10px] text-slate-400">QoQ ${fmtPct(c.sales_qoq, 0)}</div>` : ''}
            </div>
          </td>
          <td class="py-1.5 px-2 text-right font-mono tabular-nums whitespace-nowrap">
            <div class="leading-tight">
              <div class="text-[11px] font-medium ${pctClass(c.pat_yoy)}">${fmtPct(c.pat_yoy)}</div>
              ${c.pat_qoq != null ? `<div class="text-[10px] text-slate-400">QoQ ${fmtPct(c.pat_qoq, 0)}</div>` : ''}
            </div>
          </td>
          <td class="py-1.5 px-2 text-right font-mono tabular-nums text-[11px] text-slate-700 dark:text-slate-300">${_fmtMulti(c.opm_pct, '%')}</td>
          <td class="py-1.5 px-2 text-right font-mono tabular-nums whitespace-nowrap">${_renderRoeRoceCell(c.roe, c.roce, 1, 1, 1, true)}</td>
          <td class="py-1.5 px-2 text-right font-mono tabular-nums text-[11px] text-slate-600 dark:text-slate-300">${peStr}</td>
          <td class="py-1.5 px-2 text-right font-mono tabular-nums text-[11px] text-slate-600 dark:text-slate-300">${deStr}</td>
          <td class="py-1.5 px-2 text-right font-mono tabular-nums text-[11px] ${c.above_40w === true ? 'text-emerald-600 dark:text-emerald-400' : c.above_40w === false ? 'text-rose-500' : 'text-slate-400'}">${c.above_40w === true ? 'Above' : c.above_40w === false ? 'Below' : '—'}</td>
          <td class="py-1.5 px-2 text-center">${buildSparklineSvg(c.sparkline, 68, 20)}</td>
          <td class="py-1.5 px-3 text-right whitespace-nowrap">
            <button type="button" onclick="event.stopPropagation(); switchView('stock','${safeSym}')"
              class="text-[11px] font-medium text-blue-600 dark:text-blue-400 hover:underline cursor-pointer">
              Chart
            </button>
          </td>
        </tr>`);
    }

    if (filtered.length > maxPreview) {
      out.push(`
        <tr class="bg-slate-50/40 dark:bg-slate-950/35">
          <td colspan="15" class="py-2 ${indentClass} pr-4">
            <button type="button" onclick="event.stopPropagation(); openSectorConstituentsOverlay('${secArg}','${subArg}')"
              class="text-[11px] font-medium text-blue-600 dark:text-blue-400 hover:underline cursor-pointer">
              Showing top ${maxPreview} of ${filtered.length} stocks by Market Cap · Open all ${filtered.length} stocks in full table →
            </button>
          </td>
        </tr>`);
    }

    return out.join('');
  }

  function _queueConstituentsIfNeeded(secName) {
    if (!secName || Array.isArray(stState.constituentsCache[secName]) || stState.constituentsPromises[secName] || stState.constituentsErrors[secName]) return;
    queueMicrotask(() => _ensureSectorConstituentsCached(secName));
  }

  function renderSectorTrackerView() {
    const data = stState.data;
    const tbody = document.getElementById('stTableBody');
    const emptyEl = document.getElementById('stEmptyState');
    const summaryEl = document.getElementById('stSummaryCards');
    const metaEl = document.getElementById('stHeaderMeta');
    const countEl = document.getElementById('stTableCount');
    const expBtn = document.getElementById('stExpandAllBtn');
    if (!data || !tbody) return;

    document.querySelectorAll('[data-stsort]').forEach(el => {
      const k = el.getAttribute('data-stsort');
      el.textContent = k === stState.sortKey ? (stState.sortDir === 'asc' ? '↑' : '↓') : '';
    });

    const cf = crossFilters.st;
    const symMeta = taxonomyStore.data?.symbol_meta || {};
    const hasMemberFilter = cf.index !== 'ALL' || cf.watchlist !== 'ALL' || cf.portfolio !== 'ALL' || cf.mcapMin !== null || cf.mcapMax !== null;

    let sectors = (data.sectors || []).filter(sec => {
      if (cf.sector !== 'ALL' && sec.name !== cf.sector) return false;
      if (cf.subsector !== 'ALL' && !(sec.subsectors || []).some(s => s.name === cf.subsector)) return false;
      if (cf.company) {
        const q = cf.company.toLowerCase();
        const matchesSecName = sec.name.toLowerCase().includes(q)
          || (sec.subsectors || []).some(s => s.name.toLowerCase().includes(q));
        if (!matchesSecName) {
          const hasSym = Object.entries(symMeta).some(([sym, m]) => m.cs === sec.name && sym.toLowerCase().includes(q));
          if (!hasSym) return false;
        }
      }
      if (hasMemberFilter) {
        const hasMember = Object.entries(symMeta).some(([sym, m]) => m.cs === sec.name && matchesCrossFilter('st', sym));
        if (!hasMember) return false;
      }
      return true;
    });

    sectors = [...sectors].sort((a, b) => _compareNodes(a, b, stState.sortKey, stState.sortDir));

    if (expBtn) {
      const allOpen = sectors.length > 0 && sectors.every(s => stState.expandedSectors.has(s.name));
      expBtn.textContent = allOpen ? 'Collapse All' : 'Expand All';
    }

    const wLabel = stState.weighting === 'mcap' ? 'MCap-Weighted' : 'Equal-Weighted';
    const sum = data.summary || {};
    if (metaEl) {
      metaEl.textContent = `${wLabel} 10W/20W/40W & Fundamental Tracker · ${sum.classified_sectors || 35} custom sectors · ${(sum.total_stocks || 0).toLocaleString('en-IN')} stocks · As of ${data.as_of_date || '--'}`;
    }

    if (summaryEl) {
      const top10w = sum.top_sector_10w;
      const top40w = sum.top_sector_40w;
      const topPat = sum.top_sector_pat_yoy;
      const topBr = sum.strongest_breadth_40w;
      const qrCov = sum.total_stocks ? Math.round(((sum.qr_populated || 0) / sum.total_stocks) * 100) : 0;
      const roeCov = sum.total_stocks ? Math.round(((sum.roe_populated || 0) / sum.total_stocks) * 100) : 0;
      const peCov = sum.total_stocks ? Math.round(((sum.pe_populated || 0) / sum.total_stocks) * 100) : 0;

      summaryEl.innerHTML = `
        <div class="bg-white dark:bg-slate-900 rounded-xl border border-slate-200 dark:border-slate-800 px-4 py-3">
          <div class="text-[11px] text-slate-500 dark:text-slate-400">10W Leader (${wLabel})</div>
          <div class="text-sm font-bold text-slate-900 dark:text-white truncate mt-0.5">${esc(top10w?.name || '—')}</div>
          <div class="text-xs font-mono tabular-nums font-semibold ${pctClass(top10w?.ret_10w)}">${fmtPct(top10w?.ret_10w)} <span class="text-slate-400 font-normal">· 40W: ${esc(top40w?.name || '—')} (${fmtPct(top40w?.ret_40w)})</span></div>
        </div>
        <div class="bg-white dark:bg-slate-900 rounded-xl border border-slate-200 dark:border-slate-800 px-4 py-3">
          <div class="text-[11px] text-slate-500 dark:text-slate-400">Strongest Trend (&gt;40W MA)</div>
          <div class="text-sm font-bold text-slate-900 dark:text-white truncate mt-0.5">${esc(topBr?.name || '—')}</div>
          <div class="text-xs font-mono tabular-nums font-semibold text-emerald-600 dark:text-emerald-400">${topBr?.breadth_40w_pct != null ? `${topBr.breadth_40w_pct}% above 40W` : '—'}</div>
        </div>
        <div class="bg-white dark:bg-slate-900 rounded-xl border border-slate-200 dark:border-slate-800 px-4 py-3">
          <div class="text-[11px] text-slate-500 dark:text-slate-400">Fastest Profit Growth (PAT YoY)</div>
          <div class="text-sm font-bold text-slate-900 dark:text-white truncate mt-0.5">${esc(topPat?.name || '—')}</div>
          <div class="text-xs font-mono tabular-nums font-semibold ${pctClass(topPat?.median_pat_yoy)}">${fmtPct(topPat?.median_pat_yoy)} median PAT YoY</div>
        </div>
        <div class="bg-white dark:bg-slate-900 rounded-xl border border-slate-200 dark:border-slate-800 px-4 py-3">
          <div class="text-[11px] text-slate-500 dark:text-slate-400">Results &amp; Fundamental Coverage</div>
          <div class="text-sm font-bold font-mono tabular-nums text-slate-900 dark:text-white mt-0.5">Results ${qrCov}% · ROE ${roeCov}%</div>
          <div class="text-[11px] font-mono tabular-nums text-slate-400">P/E ${peCov}% · ${(sum.qr_populated || 0).toLocaleString('en-IN')} latest Qtr filings</div>
        </div>`;
    }

    if (stState.sectionMode === 'ema_breadth') {
      renderSectorEmaBreadthTable(sectors);
      return;
    }

    // Flat Sub-Sectors Leaderboard Mode
    if (stState.viewMode === 'subsectors') {
      const flatSubs = [];
      for (const sec of sectors) {
        for (const sub of (sec.subsectors || [])) {
          if (cf.subsector !== 'ALL' && sub.name !== cf.subsector) continue;
          if (cf.company) {
            const q = cf.company.toLowerCase();
            const matchesName = sub.name.toLowerCase().includes(q) || sec.name.toLowerCase().includes(q);
            if (!matchesName) {
              const hasSym = Object.entries(symMeta).some(([sym, m]) => m.cs === sec.name && m.css === sub.name && sym.toLowerCase().includes(q));
              if (!hasSym) continue;
            }
          }
          if (hasMemberFilter) {
            const hasMember = Object.entries(symMeta).some(([sym, m]) => m.cs === sec.name && m.css === sub.name && matchesCrossFilter('st', sym));
            if (!hasMember) continue;
          }
          flatSubs.push({ ...sub, parent_sector: sec.name });
        }
      }
      flatSubs.sort((a, b) => _compareNodes(a, b, stState.sortKey, stState.sortDir));

      if (countEl) countEl.textContent = `${flatSubs.length} sub-sectors`;
      if (!flatSubs.length) {
        tbody.innerHTML = '';
        emptyEl?.classList.remove('hidden');
        return;
      }
      emptyEl?.classList.add('hidden');

      const rowsHtml = [];
      for (const sub of flatSubs) {
        const secArg = esc(sub.parent_sector).replace(/'/g, "\\'");
        const subArg = esc(sub.name).replace(/'/g, "\\'");
        const subKey = `${sub.parent_sector}:::${sub.name}`;
        const subOpen = stState.expandedSubsectors.has(subKey) || (cf.subsector !== 'ALL' && cf.subsector === sub.name);
        const sameName = sub.name === sub.parent_sector;
        rowsHtml.push(`
          <tr onclick="toggleSectorTrackerInlineSubsector('${secArg}','${subArg}')"
            class="hover:bg-slate-50/90 dark:hover:bg-slate-800/40 cursor-pointer transition-colors">
            <td class="py-2.5 px-3 whitespace-nowrap">
              <div class="flex items-start gap-2">
                <span class="w-4 text-slate-400 font-mono mt-0.5 select-none">${subOpen ? '▾' : '▸'}</span>
                <div class="min-w-0">
                  <div class="font-semibold text-slate-900 dark:text-white">
                    ${esc(sub.name)}${sameName ? ' <span class="text-[11px] font-normal text-slate-400">· Core</span>' : ''}
                  </div>
                  <div class="text-[11px] text-slate-400">${esc(sub.parent_sector)}</div>
                </div>
              </div>
            </td>
            <td class="py-2.5 px-2 text-right font-mono tabular-nums text-slate-700 dark:text-slate-300">${sub.stock_count}</td>
            <td class="py-2.5 px-2 text-right font-mono tabular-nums text-slate-700 dark:text-slate-300 whitespace-nowrap">${fmtMcapCr(sub.total_mcap_cr)}</td>
            <td class="py-2.5 px-2 text-right font-mono tabular-nums font-medium ${pctClass(sub.ret_10w)}">${fmtPct(sub.ret_10w)}</td>
            <td class="py-2.5 px-2 text-right font-mono tabular-nums ${pctClass(sub.ret_20w)}">${fmtPct(sub.ret_20w)}</td>
            <td class="py-2.5 px-2 text-right font-mono tabular-nums ${pctClass(sub.ret_40w)}">${fmtPct(sub.ret_40w)}</td>
            <td class="py-2.5 px-2 text-right font-mono tabular-nums">${_formatGroupPct(sub.median_sales_yoy, sub.sales_coverage_count, sub.stock_count, sub.sales_coverage_pct, 'Median Sales YoY')}</td>
            <td class="py-2.5 px-2 text-right font-mono tabular-nums">${_formatGroupPct(sub.median_pat_yoy, sub.pat_coverage_count, sub.stock_count, sub.pat_coverage_pct, 'Median PAT YoY')}</td>
            <td class="py-2.5 px-2 text-right font-mono tabular-nums">${_formatValRatio(sub.median_opm, sub.opm_coverage_count, sub.stock_count, sub.opm_coverage_pct, '%', false)}</td>
            <td class="py-2.5 px-2 text-right font-mono tabular-nums">${_renderRoeRoceCell(sub.median_roe, sub.median_roce, sub.roe_coverage_count, sub.roce_coverage_count, sub.stock_count, false)}</td>
            <td class="py-2.5 px-2 text-right font-mono tabular-nums">${_formatValRatio(sub.median_pe, sub.pe_coverage_count, sub.stock_count, sub.pe_coverage_pct, 'x', false)}</td>
            <td class="py-2.5 px-2 text-right font-mono tabular-nums">${_formatValRatio(sub.median_de, sub.de_coverage_count, sub.stock_count, sub.de_coverage_pct, '', sub.is_bfsi)}</td>
            <td class="py-2.5 px-2 text-right font-mono tabular-nums text-slate-700 dark:text-slate-300">${sub.breadth_40w_pct != null ? `${sub.breadth_40w_pct}%` : '—'}</td>
            <td class="py-2.5 px-2 text-center">${buildSparklineSvg(sub.sparkline, 74, 22)}</td>
            <td class="py-2.5 px-3 text-right whitespace-nowrap">
              <button type="button" onclick="event.stopPropagation(); openSectorConstituentsOverlay('${secArg}','${subArg}')"
                class="px-2.5 py-1 rounded-md text-[11px] font-medium text-slate-700 dark:text-slate-200 bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 transition-colors cursor-pointer">
                Stocks
              </button>
            </td>
          </tr>`);
        if (subOpen) {
          _queueConstituentsIfNeeded(sub.parent_sector);
          rowsHtml.push(_renderInlineConstituentRows(sub.parent_sector, sub.name, 'pl-10'));
        }
      }
      tbody.innerHTML = rowsHtml.join('');
      if (typeof window.refreshLucideIcons === 'function') window.refreshLucideIcons();
      return;
    }

    // Hierarchical Sector -> Sub-Sector -> Stocks Mode
    const totalVisibleSubs = sectors.reduce((acc, s) => acc + (s.subsectors || []).length, 0);
    if (countEl) countEl.textContent = `${sectors.length} sectors · ${totalVisibleSubs} sub-sectors`;

    if (!sectors.length) {
      tbody.innerHTML = '';
      emptyEl?.classList.remove('hidden');
      return;
    }
    emptyEl?.classList.add('hidden');

    const rowsHtml = [];
    for (const sec of sectors) {
      const subsAll = sec.subsectors || [];
      const hasMultiSubs = subsAll.length > 1;
      const forceAutoOpen = cf.subsector !== 'ALL' || (cf.sector !== 'ALL' && sectors.length === 1);
      const isOpen = forceAutoOpen || stState.expandedSectors.has(sec.name);
      const secArg = esc(sec.name).replace(/'/g, "\\'");
      const hierarchyHint = hasMultiSubs
        ? `${subsAll.length} sub-sectors · click to drill down`
        : (subsAll[0] && subsAll[0].name !== sec.name ? subsAll[0].name : 'Direct constituents');

      rowsHtml.push(`
        <tr onclick="toggleSectorTrackerSubsectors('${secArg}')"
          class="hover:bg-slate-50/90 dark:hover:bg-slate-800/40 cursor-pointer transition-colors">
          <td class="py-2.5 px-3 whitespace-nowrap">
            <div class="flex items-start gap-2">
              <span class="w-4 text-slate-400 font-mono mt-0.5 select-none">${isOpen ? '▾' : '▸'}</span>
              <div class="min-w-0">
                <div class="font-semibold text-slate-900 dark:text-white">${esc(sec.name)}</div>
                <div class="text-[11px] text-slate-400 font-normal">${esc(hierarchyHint)}</div>
              </div>
            </div>
          </td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums text-slate-700 dark:text-slate-300">${sec.stock_count}</td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums text-slate-700 dark:text-slate-300 whitespace-nowrap">${fmtMcapCr(sec.total_mcap_cr)}</td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums font-medium ${pctClass(sec.ret_10w)}">${fmtPct(sec.ret_10w)}</td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums ${pctClass(sec.ret_20w)}">${fmtPct(sec.ret_20w)}</td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums ${pctClass(sec.ret_40w)}">${fmtPct(sec.ret_40w)}</td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums">${_formatGroupPct(sec.median_sales_yoy, sec.sales_coverage_count, sec.stock_count, sec.sales_coverage_pct, 'Median Sales YoY')}</td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums">${_formatGroupPct(sec.median_pat_yoy, sec.pat_coverage_count, sec.stock_count, sec.pat_coverage_pct, 'Median PAT YoY')}</td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums">${_formatValRatio(sec.median_opm, sec.opm_coverage_count, sec.stock_count, sec.opm_coverage_pct, '%', false)}</td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums">${_renderRoeRoceCell(sec.median_roe, sec.median_roce, sec.roe_coverage_count, sec.roce_coverage_count, sec.stock_count, false)}</td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums">${_formatValRatio(sec.median_pe, sec.pe_coverage_count, sec.stock_count, sec.pe_coverage_pct, 'x', false)}</td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums">${_formatValRatio(sec.median_de, sec.de_coverage_count, sec.stock_count, sec.de_coverage_pct, '', sec.is_bfsi)}</td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums text-slate-700 dark:text-slate-300">${sec.breadth_40w_pct != null ? `${sec.breadth_40w_pct}%` : '—'}</td>
          <td class="py-2.5 px-2 text-center">${buildSparklineSvg(sec.sparkline, 74, 22)}</td>
          <td class="py-2.5 px-3 text-right whitespace-nowrap">
            <button type="button" onclick="event.stopPropagation(); openSectorConstituentsOverlay('${secArg}','ALL')"
              class="px-2.5 py-1 rounded-md text-[11px] font-medium text-slate-700 dark:text-slate-200 bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 transition-colors cursor-pointer">
              Stocks (${sec.stock_count})
            </button>
          </td>
        </tr>`);

      if (!isOpen) continue;
      _queueConstituentsIfNeeded(sec.name);

      if (hasMultiSubs) {
        const subs = [...subsAll]
          .filter(sub => cf.subsector === 'ALL' || sub.name === cf.subsector)
          .filter(sub => {
            if (!hasMemberFilter) return true;
            return Object.entries(symMeta).some(([sym, m]) => m.cs === sec.name && m.css === sub.name && matchesCrossFilter('st', sym));
          })
          .sort((a, b) => _compareNodes(a, b, stState.sortKey, stState.sortDir));

        const anySubClosed = subs.some(s => !stState.expandedSubsectors.has(`${sec.name}:::${s.name}`));
        rowsHtml.push(`
          <tr class="bg-slate-50/50 dark:bg-slate-950/30">
            <td colspan="15" class="py-1.5 pl-9 pr-4 text-[11px] text-slate-500 dark:text-slate-400">
              <div class="flex items-center justify-between gap-2 flex-wrap">
                <span>Click any sub-sector row below to expand its constituent companies inline</span>
                <div class="flex items-center gap-3">
                  <button type="button" onclick="event.stopPropagation(); expandAllSubsectorsForSector('${secArg}')"
                    class="font-medium text-blue-600 dark:text-blue-400 hover:underline cursor-pointer">
                    ${anySubClosed ? `Expand all ${subs.length} sub-sectors` : `Collapse sub-sectors`}
                  </button>
                  <button type="button" onclick="event.stopPropagation(); openSectorConstituentsOverlay('${secArg}','ALL')"
                    class="font-medium text-slate-700 dark:text-slate-200 hover:underline cursor-pointer">
                    View all ${sec.stock_count} ${esc(sec.name)} stocks →
                  </button>
                </div>
              </div>
            </td>
          </tr>`);

        for (const sub of subs) {
          const subArg = esc(sub.name).replace(/'/g, "\\'");
          const subKey = `${sec.name}:::${sub.name}`;
          const subOpen = stState.expandedSubsectors.has(subKey) || (cf.subsector !== 'ALL' && cf.subsector === sub.name);
          const sameName = sub.name === sec.name;
          rowsHtml.push(`
            <tr onclick="toggleSectorTrackerInlineSubsector('${secArg}','${subArg}')"
              class="bg-slate-50/70 dark:bg-slate-950/45 hover:bg-slate-100/80 dark:hover:bg-slate-800/35 cursor-pointer transition-colors">
              <td class="py-2 pl-9 pr-3 whitespace-nowrap">
                <div class="flex items-center gap-2">
                  <span class="w-4 text-slate-400 font-mono select-none">${subOpen ? '▾' : '▸'}</span>
                  <span class="text-xs font-medium text-slate-800 dark:text-slate-200">${esc(sub.name)}</span>
                  ${sameName ? '<span class="text-[10px] text-slate-400">· Core</span>' : ''}
                </div>
              </td>
              <td class="py-2 px-2 text-right font-mono tabular-nums text-slate-500">${sub.stock_count}</td>
              <td class="py-2 px-2 text-right font-mono tabular-nums text-slate-600 dark:text-slate-400 whitespace-nowrap">${fmtMcapCr(sub.total_mcap_cr)}</td>
              <td class="py-2 px-2 text-right font-mono tabular-nums ${pctClass(sub.ret_10w)}">${fmtPct(sub.ret_10w)}</td>
              <td class="py-2 px-2 text-right font-mono tabular-nums ${pctClass(sub.ret_20w)}">${fmtPct(sub.ret_20w)}</td>
              <td class="py-2 px-2 text-right font-mono tabular-nums ${pctClass(sub.ret_40w)}">${fmtPct(sub.ret_40w)}</td>
              <td class="py-2 px-2 text-right font-mono tabular-nums">${_formatGroupPct(sub.median_sales_yoy, sub.sales_coverage_count, sub.stock_count, sub.sales_coverage_pct, 'Median Sales YoY')}</td>
              <td class="py-2 px-2 text-right font-mono tabular-nums">${_formatGroupPct(sub.median_pat_yoy, sub.pat_coverage_count, sub.stock_count, sub.pat_coverage_pct, 'Median PAT YoY')}</td>
              <td class="py-2 px-2 text-right font-mono tabular-nums">${_formatValRatio(sub.median_opm, sub.opm_coverage_count, sub.stock_count, sub.opm_coverage_pct, '%', false)}</td>
              <td class="py-2 px-2 text-right font-mono tabular-nums">${_renderRoeRoceCell(sub.median_roe, sub.median_roce, sub.roe_coverage_count, sub.roce_coverage_count, sub.stock_count, false)}</td>
              <td class="py-2 px-2 text-right font-mono tabular-nums">${_formatValRatio(sub.median_pe, sub.pe_coverage_count, sub.stock_count, sub.pe_coverage_pct, 'x', false)}</td>
              <td class="py-2 px-2 text-right font-mono tabular-nums">${_formatValRatio(sub.median_de, sub.de_coverage_count, sub.stock_count, sub.de_coverage_pct, '', sub.is_bfsi)}</td>
              <td class="py-2 px-2 text-right font-mono tabular-nums text-slate-500">${sub.breadth_40w_pct != null ? `${sub.breadth_40w_pct}%` : '—'}</td>
              <td class="py-2 px-2 text-center">${buildSparklineSvg(sub.sparkline, 70, 20)}</td>
              <td class="py-2 px-3 text-right whitespace-nowrap">
                <button type="button" onclick="event.stopPropagation(); openSectorConstituentsOverlay('${secArg}','${subArg}')"
                  class="text-[11px] font-medium text-blue-600 dark:text-blue-400 hover:underline cursor-pointer">
                  Stocks (${sub.stock_count})
                </button>
              </td>
            </tr>`);
          if (subOpen) {
            rowsHtml.push(_renderInlineConstituentRows(sec.name, sub.name, 'pl-14'));
          }
        }
      } else {
        // Single-subsector sector: expand constituent stocks directly inline
        rowsHtml.push(_renderInlineConstituentRows(sec.name, 'ALL', 'pl-10'));
      }
    }

    tbody.innerHTML = rowsHtml.join('');
    if (typeof window.refreshLucideIcons === 'function') window.refreshLucideIcons();
  }

  function renderSectorEmaBreadthTable(preFilteredSectors = null) {
    const tbody = document.getElementById('stEmaTableBody');
    const countEl = document.getElementById('stEmaTableCount');
    const data = stState.data;
    if (!tbody || !data) return;

    document.querySelectorAll('[data-stemasort]').forEach(el => {
      const k = el.getAttribute('data-stemasort');
      el.textContent = k === stState.emaSortKey ? (stState.emaSortDir === 'asc' ? '↑' : '↓') : '';
    });

    const cf = crossFilters.st;
    const symMeta = taxonomyStore.data?.symbol_meta || {};
    const hasMemberFilter = cf.index !== 'ALL' || cf.watchlist !== 'ALL' || cf.portfolio !== 'ALL' || cf.mcapMin !== null || cf.mcapMax !== null;

    let sectors = preFilteredSectors || (data.sectors || []).filter(sec => {
      if (cf.sector !== 'ALL' && sec.name !== cf.sector) return false;
      if (cf.subsector !== 'ALL' && !(sec.subsectors || []).some(s => s.name === cf.subsector)) return false;
      if (cf.company) {
        const q = cf.company.toLowerCase();
        const matchesSecName = sec.name.toLowerCase().includes(q)
          || (sec.subsectors || []).some(s => s.name.toLowerCase().includes(q));
        if (!matchesSecName) {
          const hasSym = Object.entries(symMeta).some(([sym, m]) => m.cs === sec.name && sym.toLowerCase().includes(q));
          if (!hasSym) return false;
        }
      }
      if (hasMemberFilter) {
        const hasMember = Object.entries(symMeta).some(([sym, m]) => m.cs === sec.name && matchesCrossFilter('st', sym));
        if (!hasMember) return false;
      }
      return true;
    });

    sectors = [...sectors].filter(s => !s.is_unclassified).sort((a, b) => _compareNodes(a, b, stState.emaSortKey, stState.emaSortDir));
    if (countEl) countEl.textContent = `${sectors.length} custom sectors · sorted by ${stState.emaSortKey.replace(/_/g, ' ')}`;

    if (!sectors.length) {
      tbody.innerHTML = '<tr><td colspan="10" class="py-10 text-center text-xs text-slate-400">No custom sectors match the active filters.</td></tr>';
      return;
    }

    const fmtBreadth = (pct, cnt, tot) => {
      if (pct == null) return '<span class="text-slate-400">—</span>';
      const p = Number(pct);
      const cls = p >= 60 ? 'text-emerald-600 dark:text-emerald-400 font-semibold'
        : p >= 45 ? 'text-blue-600 dark:text-blue-400 font-medium'
        : p >= 30 ? 'text-amber-600 dark:text-amber-400'
        : 'text-rose-500';
      return `<span class="${cls}" title="${cnt ?? '--'}/${tot} above MA">${p.toFixed(1)}%</span>`;
    };

    tbody.innerHTML = sectors.map(sec => {
      const secArg = esc(sec.name).replace(/'/g, "\\'");
      const b40 = sec.breadth_40w_pct != null ? Number(sec.breadth_40w_pct) : null;
      const barColor = b40 == null ? 'bg-slate-300' : (b40 >= 60 ? 'bg-emerald-500' : b40 >= 45 ? 'bg-blue-500' : b40 >= 30 ? 'bg-amber-500' : 'bg-rose-500');
      const sp = sec.early_momentum_spread;
      const spCls = sp != null && sp >= 5 ? 'text-emerald-600 dark:text-emerald-400 font-semibold' : sp != null && sp <= -5 ? 'text-rose-500' : 'text-slate-600 dark:text-slate-300';
      const ab40 = sec.above_40w_count ?? 0;

      return `
        <tr onclick="openSectorConstituentsOverlay('${secArg}','ALL','ABOVE_40W')"
          class="hover:bg-slate-50/90 dark:hover:bg-slate-800/40 cursor-pointer transition-colors">
          <td class="py-2.5 px-3 font-semibold text-slate-900 dark:text-white whitespace-nowrap">
            <div>${esc(sec.name)}</div>
            <div class="text-[10px] font-normal text-slate-400">${sec.subsector_count || 1} sub-sectors · ${ab40}/${sec.stock_count} above 40W</div>
          </td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums text-slate-600 dark:text-slate-300">${sec.stock_count}</td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums">${fmtBreadth(sec.breadth_4w_pct, sec.above_4w_count, sec.stock_count)}</td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums">${fmtBreadth(sec.breadth_10w_pct, sec.above_10w_count, sec.stock_count)}</td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums">${fmtBreadth(sec.breadth_20w_pct, sec.above_20w_count, sec.stock_count)}</td>
          <td class="py-2.5 px-3 min-w-[160px]">
            <div class="flex items-center gap-2">
              <div class="flex-1 h-1.5 bg-slate-200 dark:bg-slate-800 rounded-full overflow-hidden">
                <div class="h-full ${barColor}" style="width: ${b40 != null ? Math.min(100, Math.max(2, b40)) : 0}%"></div>
              </div>
              <span class="font-mono tabular-nums text-xs w-11 text-right">${fmtBreadth(sec.breadth_40w_pct, sec.above_40w_count, sec.stock_count)}</span>
            </div>
          </td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums ${spCls}">${sp != null ? `${sp > 0 ? '+' : ''}${Number(sp).toFixed(1)}%` : '—'}</td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums text-slate-700 dark:text-slate-300">${sec.pct_near_52w_high != null ? `${Number(sec.pct_near_52w_high).toFixed(1)}%` : '—'}</td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums text-slate-700 dark:text-slate-300">${sec.pct_above_52w_low != null ? `${Number(sec.pct_above_52w_low).toFixed(1)}%` : '—'}</td>
          <td class="py-2.5 px-3 text-right whitespace-nowrap">
            <button type="button" onclick="event.stopPropagation(); openSectorConstituentsOverlay('${secArg}','ALL','ALL')"
              class="px-2 py-1 rounded text-[11px] font-medium text-blue-600 dark:text-blue-400 hover:underline cursor-pointer">
              All (${sec.stock_count})
            </button>
          </td>
        </tr>`;
    }).join('');
  }

  // Constituents Overlay
  window.openSectorConstituentsOverlay = async function (sectorName, subsectorName = 'ALL', maFilter = 'ALL') {
    const overlay = document.getElementById('sectorTrackerOverlay');
    const titleEl = document.getElementById('stOverlayTitle');
    const metaEl = document.getElementById('stOverlayMeta');
    const tbody = document.getElementById('stOverlayTableBody');
    const subSel = document.getElementById('stOverlaySubsectorSelect');
    const maSel = document.getElementById('stOverlayMaFilter');
    const searchEl = document.getElementById('stOverlaySearch');
    if (!overlay) return;

    stState.overlaySector = sectorName;
    stState.overlaySubsector = subsectorName || 'ALL';
    stState.overlayMaFilter = maFilter || 'ALL';
    stState.overlaySortKey = 'mcap_cr';
    stState.overlaySortDir = 'desc';
    if (searchEl) searchEl.value = '';
    if (maSel) maSel.value = stState.overlayMaFilter;

    if (titleEl) titleEl.textContent = subsectorName && subsectorName !== 'ALL' ? `${sectorName} · ${subsectorName}` : sectorName;
    if (metaEl) metaEl.textContent = 'Loading constituent 10W/20W/40W prices, results & fundamentals...';
    if (tbody) tbody.innerHTML = '<tr><td colspan="14" class="py-10 text-center text-xs text-slate-400">Loading constituents...</td></tr>';

    overlay.classList.remove('hidden');
    document.body.style.overflow = 'hidden';

    try {
      const payload = await _fetchJson(`/api/custom-sectors/constituents?sector=${encodeURIComponent(sectorName)}`);
      stState.overlayConstituents = payload.constituents || [];
      stState.constituentsCache[sectorName] = stState.overlayConstituents;
      stState.overlayIsBfsi = Boolean(payload.is_bfsi);

      if (subSel) {
        const subs = [...new Set(stState.overlayConstituents.map(c => c.custom_subsector).filter(Boolean))].sort();
        subSel.innerHTML = `<option value="ALL">All Sub-Sectors (${subs.length})</option>` +
          subs.map(s => `<option value="${esc(s)}" ${s === stState.overlaySubsector ? 'selected' : ''}>${esc(s)}</option>`).join('');
      }
      renderSectorConstituentsTable();
    } catch (err) {
      if (metaEl) metaEl.textContent = `Error: ${err?.message || 'Failed to load'}`;
    }
  };

  window.closeSectorConstituentsOverlay = function () {
    document.getElementById('sectorTrackerOverlay')?.classList.add('hidden');
    document.body.style.overflow = '';
  };

  window.sortSectorConstituentsBy = function (key) {
    if (stState.overlaySortKey === key) {
      stState.overlaySortDir = stState.overlaySortDir === 'desc' ? 'asc' : 'desc';
    } else {
      stState.overlaySortKey = key;
      stState.overlaySortDir = key === 'symbol' ? 'asc' : 'desc';
    }
    renderSectorConstituentsTable();
  };

  window.renderSectorConstituentsTable = function () {
    const tbody = document.getElementById('stOverlayTableBody');
    const countEl = document.getElementById('stOverlayCount');
    const metaEl = document.getElementById('stOverlayMeta');
    if (!tbody) return;

    const q = (document.getElementById('stOverlaySearch')?.value || '').toLowerCase().trim();
    const sub = document.getElementById('stOverlaySubsectorSelect')?.value || 'ALL';
    const maFilt = document.getElementById('stOverlayMaFilter')?.value || 'ALL';

    document.querySelectorAll('[data-stcsort]').forEach(el => {
      const k = el.getAttribute('data-stcsort');
      el.textContent = k === stState.overlaySortKey ? (stState.overlaySortDir === 'asc' ? '↑' : '↓') : '';
    });

    let list = (stState.overlayConstituents || []).filter(c => {
      if (sub !== 'ALL' && c.custom_subsector !== sub) return false;
      if (maFilt === 'ABOVE_40W' && c.above_40w !== true) return false;
      if (maFilt === 'BELOW_40W' && c.above_40w !== false) return false;
      if (q && !c.symbol.toLowerCase().includes(q) && !c.company_name.toLowerCase().includes(q) && !(c.custom_subsector || '').toLowerCase().includes(q)) return false;
      if (!matchesCrossFilter('st', c.symbol, c, { ignoreTaxonomy: true })) return false;
      return true;
    });

    list.sort((a, b) => {
      const mult = stState.overlaySortDir === 'asc' ? 1 : -1;
      if (stState.overlaySortKey === 'symbol') return a.symbol.localeCompare(b.symbol) * mult;
      const va = a[stState.overlaySortKey];
      const vb = b[stState.overlaySortKey];
      if (va == null && vb == null) return 0;
      if (va == null) return 1;
      if (vb == null) return -1;
      return (Number(va) - Number(vb)) * mult;
    });

    const totalMcap = list.reduce((s, c) => s + (c.mcap_cr || 0), 0);
    const qrPop = list.filter(c => c.sales_yoy != null || c.pat_yoy != null).length;
    const wLabel = stState.weighting === 'mcap' ? 'MCap-weighted' : 'Equal-weighted';
    if (countEl) countEl.textContent = `${list.length} stocks`;
    if (metaEl) metaEl.textContent = `${list.length} constituents · Results ${qrPop}/${list.length} · Total ${fmtMcapCr(totalMcap)} · ${wLabel}`;

    if (!list.length) {
      tbody.innerHTML = '<tr><td colspan="14" class="py-10 text-center text-xs text-slate-400">No constituent stocks match the current filters.</td></tr>';
      return;
    }

    tbody.innerHTML = list.map(c => {
      const safeSym = esc(c.symbol);
      const cmpStr = _fmtPrice(c.cmp);
      const peStr = c.pe != null && c.pe > 0 && c.pe < 500 ? `${Number(c.pe).toFixed(1)}x` : '—';
      const deStr = stState.overlayIsBfsi ? 'N/A' : (c.de != null ? Number(c.de).toFixed(2) : '—');
      const renderWCell = (retVal, maVal, wLabel) => `
        <div class="leading-tight">
          <div class="${pctClass(retVal)}">${fmtPct(retVal)}</div>
          <div class="text-[10px] text-slate-400">${maVal != null ? `${wLabel} ${_fmtPrice(maVal)}` : '—'}</div>
        </div>`;

      return `
        <tr class="hover:bg-slate-50 dark:hover:bg-slate-800/40 transition-colors">
          <td class="py-2.5 px-3 max-w-[230px]">
            <button type="button" onclick="closeSectorConstituentsOverlay(); switchView('stock','${safeSym}')"
              class="font-semibold text-slate-900 dark:text-white hover:text-blue-600 dark:hover:text-blue-400 text-left cursor-pointer block truncate max-w-full">
              ${safeSym}
            </button>
            <div class="text-[11px] text-slate-500 dark:text-slate-400 truncate">${esc(c.company_name)}</div>
            <div class="text-[10px] text-slate-400 truncate">${esc(c.custom_subsector || '')}${c.latest_quarter ? ` · ${esc(c.latest_quarter)}` : ''}</div>
          </td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums text-slate-900 dark:text-slate-100 whitespace-nowrap">${cmpStr}</td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums whitespace-nowrap">${renderWCell(c.ret_10w, c.ma_10w, '10W')}</td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums whitespace-nowrap">${renderWCell(c.ret_20w, c.ma_20w, '20W')}</td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums whitespace-nowrap">${renderWCell(c.ret_40w, c.ma_40w, '40W')}</td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums whitespace-nowrap">
            <div class="${pctClass(c.sales_yoy)}">${fmtPct(c.sales_yoy)}</div>
            ${c.sales_qoq != null ? `<div class="text-[10px] text-slate-400">QoQ ${fmtPct(c.sales_qoq, 0)}</div>` : ''}
          </td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums whitespace-nowrap">
            <div class="font-semibold ${pctClass(c.pat_yoy)}">${fmtPct(c.pat_yoy)}</div>
            ${c.pat_qoq != null ? `<div class="text-[10px] text-slate-400">QoQ ${fmtPct(c.pat_qoq, 0)}</div>` : ''}
          </td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums text-slate-700 dark:text-slate-300">${_fmtMulti(c.opm_pct, '%')}</td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums whitespace-nowrap">${_renderRoeRoceCell(c.roe, c.roce, 1, 1, 1, true)}</td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums text-slate-700 dark:text-slate-300 whitespace-nowrap">${fmtMcapCr(c.mcap_cr)}</td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums text-slate-700 dark:text-slate-300">${peStr}</td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums text-slate-700 dark:text-slate-300">${deStr}</td>
          <td class="py-2.5 px-2 text-right font-mono tabular-nums ${c.study_score != null && c.study_score >= 70 ? 'text-emerald-600 dark:text-emerald-400 font-semibold' : 'text-slate-600 dark:text-slate-300'}">${c.study_score != null ? c.study_score : '—'}</td>
          <td class="py-2.5 px-3 text-center">${buildSparklineSvg(c.sparkline, 74, 20)}</td>
        </tr>`;
    }).join('');
  };

  window.exportSectorConstituentsCsv = function () {
    const list = stState.overlayConstituents || [];
    if (!list.length) return;
    const lines = ['Symbol,Company,Custom Sector,Sub-Sector,Quarter,CMP,10W %,10W Price,20W %,20W Price,40W %,40W Price,Sales YoY %,Sales QoQ %,PAT YoY %,PAT QoQ %,OPM %,ROE %,ROCE %,MCap Cr,PE,DE,Study Score'];
    list.forEach(c => {
      lines.push([
        c.symbol,
        `"${String(c.company_name || '').replace(/"/g, '""')}"`,
        `"${String(c.custom_sector || '').replace(/"/g, '""')}"`,
        `"${String(c.custom_subsector || '').replace(/"/g, '""')}"`,
        `"${String(c.latest_quarter || '').replace(/"/g, '""')}"`,
        c.cmp ?? '',
        c.ret_10w ?? '',
        c.ma_10w ?? '',
        c.ret_20w ?? '',
        c.ma_20w ?? '',
        c.ret_40w ?? '',
        c.ma_40w ?? '',
        c.sales_yoy ?? '',
        c.sales_qoq ?? '',
        c.pat_yoy ?? '',
        c.pat_qoq ?? '',
        c.opm_pct ?? '',
        c.roe ?? '',
        c.roce ?? '',
        c.mcap_cr ?? '',
        c.pe ?? '',
        c.de ?? '',
        c.study_score ?? '',
      ].join(','));
    });
    const blob = new Blob([lines.join('\n')], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `sector_${(stState.overlaySector || 'constituents').replace(/[^a-z0-9]+/gi, '_').toLowerCase()}.csv`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  };

  // Fresh Fundamentals Sync Controller
  function _updateSyncButtonUi(status) {
    const lbl = document.getElementById('stSyncFundBtnLabel');
    const btn = document.getElementById('stSyncFundBtn');
    if (!lbl || !btn || !status) return;
    if (status.running) {
      lbl.textContent = `Syncing ${status.processed || 0}/${status.total_target || '...'} (PE ${status.pe_coverage_pct || 0}%)`;
      btn.disabled = true;
      btn.classList.add('opacity-70');
    } else {
      lbl.textContent = 'Sync Fresh Fundamentals';
      btn.disabled = false;
      btn.classList.remove('opacity-70');
    }
  }

  function _startSyncStatusPoller() {
    if (stState.syncPoller) return;
    const fetchFn = typeof window.legacyApiFetch === 'function' ? window.legacyApiFetch : fetch;
    stState.syncPoller = setInterval(async () => {
      try {
        const res = await fetchFn('/api/custom-sectors/sync-status');
        if (!res.ok) return;
        const st = await res.json();
        _updateSyncButtonUi(st);
        if (!st.running) {
          clearInterval(stState.syncPoller);
          stState.syncPoller = null;
          // Refresh taxonomy & tracker with fresh fundamentals
          await ensureTaxonomyLoaded(true);
          if (window.state?.activeView === 'sectorTracker') {
            window.loadSectorTrackerView(true);
          }
        }
      } catch (e) {}
    }, 4500);
  }

  window.triggerFreshFundamentalsSync = async function () {
    const fetchFn = typeof window.legacyApiFetch === 'function' ? window.legacyApiFetch : fetch;
    try {
      const res = await fetchFn('/api/custom-sectors/sync-fundamentals?batch_limit=400', { method: 'POST' });
      const data = await res.json();
      _updateSyncButtonUi(data.status || { running: true, processed: 0, total_target: 400 });
      _startSyncStatusPoller();
    } catch (err) {
      console.error('Fresh fundamentals sync failed:', err);
    }
  };

  // Escape key closes overlays cleanly
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      const stOv = document.getElementById('sectorTrackerOverlay');
      if (stOv && !stOv.classList.contains('hidden')) {
        window.closeSectorConstituentsOverlay();
        return;
      }
      const rsOv = document.getElementById('readyScannersDetailWrap');
      if (rsOv && !rsOv.classList.contains('hidden') && typeof window.closeReadyScannerDetail === 'function') {
        window.closeReadyScannerDetail();
      }
    }
  });

  // Expose public API for app.js integration
  window.CustomAnalytics = {
    ensureTaxonomyLoaded,
    getSymbolMeta,
    renderCrossFilterBar,
    matchesCrossFilter,
    hasActiveCrossFilter,
    updateFilter,
    toggleMcapBucket,
    updateMcapRange,
    resetCrossFilter,
    mountGrowthMatrixCrossFilters,
    mountPeadCrossFilters,
    populateGrowthMatrixCustomSectors,
    openResultAnalysisForList,
    M_CAP_BUCKETS,
  };

  // Preload lightweight taxonomy metadata & hydrate active custom view if already navigated
  function _bootCustomAnalytics() {
    ensureTaxonomyLoaded(false);
    const active = window.state?.activeView;
    const h = (window.location.hash || '').replace('#', '').trim();
    if (active === 'resultAnalysis' || h === 'resultAnalysis') {
      window.loadResultAnalysisView(false);
    } else if (active === 'sectorTracker' || h === 'sectorTracker') {
      window.loadSectorTrackerView(false);
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', _bootCustomAnalytics);
  } else {
    _bootCustomAnalytics();
  }
})();
