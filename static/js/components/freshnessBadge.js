/**
 * freshnessBadge.js - UI Component for Data Freshness Badging
 * Renders Live / EOD (Date) / Stale / Unavailable pills with source provenance tooltips.
 */

export function renderFreshnessBadge(meta = {}) {
  const freshness = (meta.freshness || 'unknown').toLowerCase();
  const source = meta.source || 'Not reported';
  const asOf = meta.as_of ? new Date(meta.as_of).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '';
  const dateStr = meta.as_of ? meta.as_of.substring(0, 10) : '';

  let colorClasses = 'bg-emerald-50 dark:bg-emerald-950/70 text-emerald-700 dark:text-emerald-400 border-emerald-200 dark:border-emerald-800/80';
  let dotClass = 'bg-emerald-500 dark:bg-emerald-400 animate-pulse';
  let label = 'LIVE';

  if (freshness === 'eod') {
    colorClasses = 'bg-sky-50 dark:bg-sky-950/70 text-sky-700 dark:text-sky-400 border-sky-200 dark:border-sky-800/80';
    dotClass = 'bg-sky-500 dark:bg-sky-400';
    label = `EOD (${dateStr || 'Settled'})`;
  } else if (freshness === 'stale') {
    colorClasses = 'bg-amber-50 dark:bg-amber-950/70 text-amber-700 dark:text-amber-400 border-amber-200 dark:border-amber-800/80';
    dotClass = 'bg-amber-500 dark:bg-amber-400';
    label = 'STALE CACHE';
  } else if (freshness === 'unavailable') {
    colorClasses = 'bg-rose-50 dark:bg-rose-950/70 text-rose-700 dark:text-rose-400 border-rose-200 dark:border-rose-800/80';
    dotClass = 'bg-rose-500 dark:bg-rose-400';
    label = 'UNAVAILABLE';
  } else if (freshness !== 'live') {
    colorClasses = 'bg-slate-100 dark:bg-slate-800/80 text-slate-600 dark:text-slate-400 border-slate-200 dark:border-slate-700/80';
    dotClass = 'bg-slate-400 dark:bg-slate-500';
    label = 'UNKNOWN';
  }

  return `
    <span class="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[10px] font-semibold tracking-wider border shadow-2xs ${colorClasses}"
          title="Data Source: ${source}&#10;As Of: ${meta.as_of || 'N/A'}&#10;Freshness: ${freshness.toUpperCase()}">
      <span class="w-1.5 h-1.5 rounded-full ${dotClass}"></span>
      <span>${label}</span>
      ${asOf && freshness === 'live' ? `<span class="text-slate-500 dark:text-slate-400 font-normal">(${asOf})</span>` : ''}
    </span>
  `;
}

export function renderMetricWithFallback(val, suffix = '', fallbackUrl = null) {
  if (val === null || val === undefined || (typeof val === 'number' && isNaN(val)) || val === '') {
    return `
      <span class="text-slate-400 dark:text-slate-500 font-mono inline-flex items-center gap-1 text-[11px]" title="Metric unavailable from free exchange feeds">
        N/A
        ${fallbackUrl ? `<a href="${fallbackUrl}" target="_blank" rel="noopener noreferrer" class="text-blue-600 dark:text-blue-400 hover:text-blue-700 dark:hover:text-blue-300 transition-colors" title="View exchange filing directly">↗</a>` : ''}
      </span>
    `;
  }
  return `<span class="font-mono text-slate-800 dark:text-slate-200">${val}${suffix}</span>`;
}
