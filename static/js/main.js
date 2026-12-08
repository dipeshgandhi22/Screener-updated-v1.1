/**
 * main.js - Native ES Module Entry Point & Modern View Router
 * Bootstraps top sync health indicators, registers tab navigation, and mounts modular views.
 */

import { getSystemHealth } from './api.js';
import { state } from './state.js';
import { renderFreshnessBadge } from './components/freshnessBadge.js?v=4.1.0';

import { renderConvergenceView } from './views/convergence.js?v=4.1.0';
import { renderSystemHealthView } from './views/systemHealth.js?v=4.1.0';
import { renderOverviewView } from './views/overview.js';
import { renderBreadthView } from './views/breadth.js';
import { renderSectorsView } from './views/sectors.js';
import { renderScreenerView } from './views/screener.js';
import { renderDealsView } from './views/deals.js';
import { renderResultsView } from './views/results.js';
import { renderWatchlistView } from './views/watchlist.js';
import { renderPortfolioView } from './views/portfolio.js';

// Router Map
const ROUTES = {
  convergence: renderConvergenceView,
  systemHealth: renderSystemHealthView,
  overview: renderOverviewView,
  breadth: renderBreadthView,
  sectors: renderSectorsView,
  screener: renderScreenerView,
  deals: renderDealsView,
  results: renderResultsView,
  watchlist: renderWatchlistView,
  portfolio: renderPortfolioView
};

export async function navigateTo(tabName) {
  state.activeTab = tabName;
  const mount = document.getElementById('modularViewMount');

  // Handle custom modular views: convergence and systemHealth
  if (tabName === 'convergence' || tabName === 'systemHealth') {
    hideLegacyAppSections();

    // Synchronize clustered navigation bar active state
    document.querySelectorAll('.nav-tab-btn').forEach(btn => btn.classList.remove('active'));
    if (tabName === 'convergence') {
      if (typeof window.selectNavCluster === 'function') {
        window.selectNavCluster('screener', false);
      }
      document.getElementById('tabNavConvergence')?.classList.add('active');
    }

    // Update URL hash cleanly without triggering recursive legacy hash router
    if (window.state) {
      window.state.isInternalRouteSwitch = true;
      window.state.activeView = tabName;
      setTimeout(() => {
        if (window.state) window.state.isInternalRouteSwitch = false;
      }, 120);
    }
    if (window.location.hash !== `#${tabName}`) {
      window.location.hash = tabName;
    }

    // Reset viewport scroll to top
    const mainScroll = document.getElementById('mainContentScroll');
    if (mainScroll) mainScroll.scrollTop = 0;
    window.scrollTo({ top: 0, behavior: 'instant' });

    if (mount) {
      mount.classList.remove('hidden');
      const viewRenderer = ROUTES[tabName];
      if (viewRenderer) {
        await viewRenderer(mount);
      }
    }
  } else {
    // Legacy view: hide modular mount, invoke switchView
    if (mount) mount.classList.add('hidden');
    if (typeof window.switchView === 'function') {
      const viewMapping = {
        overview: 'overview',
        breadth: 'breadth',
        sectors: 'sectorEmaBreadth',
        screener: 'scanners',
        deals: 'deals',
        results: 'results',
        watchlist: 'watchlist',
        portfolio: 'portfolio'
      };
      window.switchView(viewMapping[tabName] || tabName);
    }
  }

  updateNavPills(tabName);
}

function hideLegacyAppSections() {
  const sections = [
    'viewOverview', 'viewWatchlist', 'viewPortfolio', 'viewCompare',
    'viewResults', 'viewGrowthMatrix', 'viewPead', 'viewFilings', 'viewDeals',
    'viewIndices', 'viewIndexDetail', 'viewBreadth', 'viewScanners',
    'viewSectorEmaBreadth', 'viewAtlasAnalytics', 'viewRsi', 'viewStock',
    'loadingState', 'errorState'
  ];
  sections.forEach(id => {
    const el = document.getElementById(id);
    if (el) el.classList.add('hidden');
  });
}

function updateNavPills(activeTab) {
  document.querySelectorAll('[data-modular-tab]').forEach(btn => {
    const tab = btn.dataset.modularTab;
    if (tab === activeTab) {
      btn.classList.add('text-blue-600', 'dark:text-blue-400', 'font-bold');
      btn.classList.remove('text-slate-500', 'dark:text-slate-400');
    } else {
      btn.classList.remove('text-blue-600', 'dark:text-blue-400', 'font-bold');
      btn.classList.add('text-slate-500', 'dark:text-slate-400');
    }
  });
}

// Initialize Top Bar Health Indicator
async function initTopBarHealth() {
  const healthEl = document.getElementById('topBarHealthIndicator');
  if (!healthEl) return;

  const res = await getSystemHealth();
  const d = res.data || {};
  const meta = res.meta || {};

  healthEl.innerHTML = `
    <div class="flex items-center gap-2 cursor-pointer hover:opacity-80 transition-opacity"
         onclick="window.modularNavigate('systemHealth')" title="Click to view System Health & Sync Dashboard">
      ${renderFreshnessBadge(meta)}
      <span class="text-[11px] font-mono ${d.market_open ? 'text-emerald-600 dark:text-emerald-400' : 'text-slate-500 dark:text-slate-400'} hidden sm:inline">
        ${d.market_open ? '● MARKET OPEN' : '○ MARKET CLOSED'}
      </span>
    </div>
  `;
}

function initSectorGridToggle() {
  const btn2 = document.getElementById('btnSectorGrid2Col');
  const btn3 = document.getElementById('btnSectorGrid3Col');
  const container = document.getElementById('overviewSectorSplitChartsContainer');
  if (!btn2 || !btn3 || !container) return;

  btn2.addEventListener('click', () => {
    container.classList.remove('col-3-layout');
    btn2.className = 'px-2 py-0.5 rounded-md bg-white dark:bg-slate-700 text-slate-800 dark:text-white shadow-xs';
    btn3.className = 'px-2 py-0.5 rounded-md text-slate-500 hover:text-slate-800 dark:hover:text-white';
    if (window.overviewSector30dChartInstance) window.overviewSector30dChartInstance.resize();
    if (window.overviewSector1yChartInstance) window.overviewSector1yChartInstance.resize();
  });

  btn3.addEventListener('click', () => {
    container.classList.add('col-3-layout');
    btn3.className = 'px-2 py-0.5 rounded-md bg-white dark:bg-slate-700 text-slate-800 dark:text-white shadow-xs';
    btn2.className = 'px-2 py-0.5 rounded-md text-slate-500 hover:text-slate-800 dark:hover:text-white';
    if (window.overviewSector30dChartInstance) window.overviewSector30dChartInstance.resize();
    if (window.overviewSector1yChartInstance) window.overviewSector1yChartInstance.resize();
  });
}

// Global window router bridge
window.modularNavigate = navigateTo;

// Flush any view requested before ES module initialization finished
if (window.__pendingModularView) {
  const pending = window.__pendingModularView;
  window.__pendingModularView = null;
  navigateTo(pending);
}

// Boot on DOMContentLoaded
document.addEventListener('DOMContentLoaded', () => {
  initTopBarHealth();
  initSectorGridToggle();

  // Wire modular tab click listeners
  document.querySelectorAll('[data-modular-tab]').forEach(btn => {
    btn.addEventListener('click', (e) => {
      e.preventDefault();
      const tab = btn.dataset.modularTab;
      navigateTo(tab);
    });
  });

  if (window.__pendingModularView) {
    const pending = window.__pendingModularView;
    window.__pendingModularView = null;
    navigateTo(pending);
  }
});
