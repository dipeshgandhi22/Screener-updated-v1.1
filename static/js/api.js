/**
 * api.js - Centralized API Gateway & Data Envelope Parser
 * Parses { data, meta } contract, handles freshness indicators, safely handles
 * proxy HTML warmup/error pages (e.g. nginx warmup.html returning <!doctype html>),
 * and provides resilient fetch helpers with automatic GET retry.
 */

let _lastApiMeta = null;

export function getLastApiMeta() {
  return _lastApiMeta;
}

function _isHtmlContentType(res) {
  const ct = (res?.headers?.get('content-type') || '').toLowerCase();
  return ct.includes('text/html') || ct.includes('application/xhtml');
}

function _looksLikeHtmlText(text) {
  const trimmed = String(text || '').trimStart().toLowerCase();
  return trimmed.startsWith('<!doctype') || trimmed.startsWith('<html') || trimmed.startsWith('<head') || trimmed.startsWith('<body');
}

function _sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function _fetchWithWarmupRetry(url, options = {}) {
  const method = String(options.method || 'GET').toUpperCase();
  const canRetry = method === 'GET' || method === 'HEAD';
  const maxAttempts = canRetry ? 3 : 1;

  let lastRes = null;
  for (let attempt = 1; attempt <= maxAttempts; attempt++) {
    const res = await fetch(url, {
      ...options,
      headers: {
        'Accept': 'application/json',
        ...(options.headers || {})
      }
    });
    lastRes = res;

    // 304 Not Modified has no body and is valid
    if (res.status === 304) return res;

    // Detect reverse-proxy warmup/502-504 HTML pages returned as HTTP 200 or 502/503/504
    const transientStatus = res.status === 502 || res.status === 503 || res.status === 504;
    if ((_isHtmlContentType(res) || transientStatus) && attempt < maxAttempts) {
      await _sleep(attempt * 1200);
      continue;
    }

    return res;
  }
  return lastRes;
}

async function _parseJsonSafely(res, url) {
  const rawText = await res.text();
  if (!rawText || !rawText.trim()) {
    return null;
  }
  if (_isHtmlContentType(res) || _looksLikeHtmlText(rawText)) {
    throw new Error('Server is warming up or temporarily unreachable. Please retry in a few seconds.');
  }
  try {
    return JSON.parse(rawText);
  } catch (err) {
    throw new Error(`Invalid JSON response from ${url}: ${err.message}`);
  }
}

export async function apiFetch(url, options = {}) {
  try {
    const res = await _fetchWithWarmupRetry(url, options);

    if (!res.ok) {
      if (_isHtmlContentType(res)) {
        throw new Error('Server is warming up or temporarily unreachable. Please retry in a few seconds.');
      }
      throw new Error(`HTTP Error ${res.status}: ${res.statusText}`);
    }

    const payload = await _parseJsonSafely(res, url);

    // Normalize envelope if { data, meta } or additive { ..., meta } is returned
    if (payload && payload.data !== undefined && payload.meta !== undefined) {
      _lastApiMeta = payload.meta;
      return payload;
    }

    if (payload && payload.meta !== undefined && typeof payload === 'object') {
      _lastApiMeta = payload.meta;
      return {
        data: payload,
        meta: payload.meta
      };
    }

    const fallbackMeta = {
      source: 'unreported',
      as_of: null,
      freshness: 'unknown',
      warnings: ['Endpoint did not provide data provenance or freshness metadata']
    };
    _lastApiMeta = fallbackMeta;
    return {
      data: payload,
      meta: fallbackMeta
    };
  } catch (err) {
    console.error(`API Fetch failed for ${url}:`, err);
    const errMeta = {
      source: 'unavailable',
      freshness: 'unavailable',
      warnings: [err.message]
    };
    _lastApiMeta = errMeta;
    return {
      data: null,
      meta: errMeta
    };
  }
}

export async function apiFetchRaw(url, options = {}) {
  const res = await _fetchWithWarmupRetry(url, options);
  let _cachedText = null;
  const readText = async () => {
    if (_cachedText === null) {
      _cachedText = await res.text();
    }
    return _cachedText;
  };
  return {
    ok: res.ok && !_isHtmlContentType(res),
    status: _isHtmlContentType(res) && res.ok ? 503 : res.status,
    statusText: _isHtmlContentType(res) && res.ok ? 'Service Warming Up' : res.statusText,
    headers: res.headers,
    text: readText,
    json: async () => {
      const rawText = await readText();
      if (_isHtmlContentType(res) || _looksLikeHtmlText(rawText)) {
        throw new Error('Server is warming up or temporarily unreachable. Please retry in a few seconds.');
      }
      const payload = rawText && rawText.trim() ? JSON.parse(rawText) : null;
      if (payload && payload.meta !== undefined) {
        _lastApiMeta = payload.meta;
      }
      if (payload && payload.data !== undefined && payload.meta !== undefined && Object.keys(payload).length === 2) {
        return payload.data;
      }
      return payload;
    }
  };
}

export const fetchApi = apiFetch;

if (typeof window !== 'undefined') {
  window.__apiClient = { apiFetch, fetchApi, apiFetchRaw, getLastApiMeta };
}

export async function postSync(job = 'all') {
  return apiFetch('/api/system/sync', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ job })
  });
}

export async function getSystemHealth() {
  return apiFetch('/api/system/health');
}

export async function getIdeaConvergence(params = {}) {
  const query = new URLSearchParams();
  if (params.sector) query.set('sector', params.sector);
  if (params.segment) query.set('segment', params.segment);
  if (params.mcap_bucket) query.set('mcap_bucket', params.mcap_bucket);
  if (params.min_score) query.set('min_score', params.min_score);

  return apiFetch(`/api/discovery/convergence?${query.toString()}`);
}
