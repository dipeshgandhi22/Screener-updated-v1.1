
"""
Watchlist Service:
Manages persistent watchlists (stored in watchlists.json) and fetches live quotes & metrics
via yfinance batch download and ticker metadata.
"""

import os
import re
import json
import logging
from collections import defaultdict
from typing import List, Dict, Any, Optional
from datetime import datetime, timedelta
import pandas as pd
import numpy as np
import yfinance as yf
from index_service import compute_multi_period_sparklines
from app_paths import get_data_path

logger = logging.getLogger("watchlist_service")

WATCHLISTS_FILE = str(get_data_path("watchlists.json"))

# In-memory quote cache with timestamp: { symbol: { "data": dict, "time": timestamp } }
_QUOTE_CACHE: Dict[str, Dict[str, Any]] = {}
CACHE_TTL_SECONDS = 45  # 45 seconds cache for fast tab-switching

# In-memory price history cache for sparkline calculations: { symbol: [close1, close2, ...] }
_HISTORY_CACHE: Dict[str, List[float]] = {}
_WATCHLISTS_COMPARISON_CACHE: Dict[str, Any] = {"data": None, "time": 0}

_ATLAS_CACHE: Dict[str, Any] = {}
_ATLAS_CACHE_MTIME: float = 0.0

_SPARKLINE_CACHE: Dict[str, List[float]] = {}
_SPARKLINE_CACHE_MTIME: float = 0.0

_CAGR_CACHE: Dict[str, Dict[str, Any]] = {}
CAGR_CACHE_TTL = 3600.0

def fetch_multi_year_cagr(symbols: List[str]) -> Dict[str, Dict[str, Optional[float]]]:
    """Computes 1Y, 3Y, 5Y CAGR for a list of symbols with caching."""
    now = datetime.now().timestamp()
    results = {}
    missing = []
    for s in symbols:
        cached = _CAGR_CACHE.get(s)
        if cached and (now - cached.get("time", 0)) < CAGR_CACHE_TTL:
            results[s] = cached["data"]
        else:
            missing.append(s)

    if missing:
        try:
            df = yf.download(missing, period="5y", interval="1mo", progress=False, auto_adjust=True, timeout=5)
            if not df.empty and "Close" in df:
                close = df["Close"]
                for sym in missing:
                    try:
                        if len(missing) == 1:
                            if isinstance(close, pd.DataFrame):
                                s_series = close.iloc[:, 0].dropna()
                            else:
                                s_series = close.dropna()
                        else:
                            if sym in close:
                                c_col = close[sym]
                                s_series = c_col.iloc[:, 0].dropna() if isinstance(c_col, pd.DataFrame) else c_col.dropna()
                            elif (sym,) in close:
                                c_col = close[(sym,)]
                                s_series = c_col.iloc[:, 0].dropna() if isinstance(c_col, pd.DataFrame) else c_col.dropna()
                            else:
                                s_series = pd.Series()
                        
                        if len(s_series) >= 2:
                            p_cur = float(s_series.iloc[-1])
                            end_date = pd.Timestamp(s_series.index[-1])

                            def _cagr_for_years(years):
                                target_date = end_date - pd.DateOffset(years=years)
                                eligible = s_series[s_series.index <= target_date]
                                if eligible.empty:
                                    return None
                                start_date = pd.Timestamp(eligible.index[-1])
                                start_price = float(eligible.iloc[-1])
                                elapsed_years = (end_date - start_date).days / 365.25
                                if start_price <= 0 or p_cur <= 0 or elapsed_years <= 0:
                                    return None
                                return round((((p_cur / start_price) ** (1.0 / elapsed_years)) - 1.0) * 100.0, 1)

                            c_1y = _cagr_for_years(1)
                            c_3y = _cagr_for_years(3)
                            c_5y = _cagr_for_years(5)
                            c_data = {"1y": c_1y, "3y": c_3y, "5y": c_5y}
                        else:
                            c_data = {"1y": None, "3y": None, "5y": None}
                        
                        results[sym] = c_data
                        _CAGR_CACHE[sym] = {"data": c_data, "time": now}
                    except Exception:
                        results[sym] = {"1y": None, "3y": None, "5y": None}
        except Exception as e:
            logger.warning(f"Error downloading CAGR data: {e}")
            for sym in missing:
                if sym not in results:
                    c_data = {"1y": None, "3y": None, "5y": None}
                    results[sym] = c_data
                    _CAGR_CACHE[sym] = {"data": c_data, "time": now}

    return results

_SPARKLINE_CACHE: Dict[str, List[float]] = {}
_SPARKLINE_CACHE_MTIME = 0.0
_MULTI_SPARKLINE_CACHE: Dict[str, Dict[str, List[float]]] = {}
_MULTI_SPARKLINE_CACHE_MTIME = 0.0

def _get_multi_period_sparklines() -> Dict[str, Dict[str, List[float]]]:
    """Preloads authentic 1M, 3M, 6M, and 12M sparklines from all index caches."""
    global _MULTI_SPARKLINE_CACHE, _MULTI_SPARKLINE_CACHE_MTIME
    import glob
    try:
        data_dir = os.path.dirname(get_data_path("closing_breadth_cache.json"))
        cache_files = glob.glob(os.path.join(data_dir, "index_cache_*.json"))
        max_mtime = max((os.path.getmtime(p) for p in cache_files), default=0.0)
        if not _MULTI_SPARKLINE_CACHE or max_mtime > _MULTI_SPARKLINE_CACHE_MTIME:
            new_cache = {}
            for path in cache_files:
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        d = json.load(f).get("data", {})
                        for c in d.get("constituents", []):
                            sp = c.get("sparklines")
                            if sp and isinstance(sp, dict) and len(sp.get("1m", [])) >= 2:
                                s = c.get("symbol", "").strip()
                                clean = c.get("cleanSymbol", "").strip() or s.split(".")[0]
                                new_cache[s] = sp
                                new_cache[clean] = sp
                                new_cache[f"{clean}.NS"] = sp
                                new_cache[f"{clean}.BO"] = sp
                except Exception:
                    pass
            _MULTI_SPARKLINE_CACHE = new_cache
            _MULTI_SPARKLINE_CACHE_MTIME = max_mtime
    except Exception as e:
        logger.warning(f"Could not load multi-period sparklines: {e}")
    return _MULTI_SPARKLINE_CACHE


def synthesize_multi_period_sparklines(*args, **kwargs) -> Dict[str, List[float]]:
    """Strictly authentic multi-period sparklines from real daily bars in market_cache.db; zero synthetic sawtooth."""
    symbol = kwargs.get("symbol")
    if not symbol and len(args) > 0 and isinstance(args[0], str):
        symbol = args[0]
    if not symbol:
        return {"1m": [], "3m": [], "6m": [], "12m": []}
    clean = str(symbol).replace(".NS", "").replace(".BO", "").replace("-SM", "").replace("-ST", "").strip().upper()
    try:
        import market_data_engine
        bars = market_data_engine.get_daily_bars(clean, limit=260)
        if bars and len(bars) >= 2:
            closes = [float(b["close"]) for b in bars if b.get("close") is not None]
            def _downsample(arr, n=15):
                if not arr:
                    return []
                if len(arr) <= n:
                    return [round(x, 2) for x in arr]
                step = (len(arr) - 1) / (n - 1)
                return [round(arr[int(round(i * step))], 2) for i in range(n)]
            return {
                "1m": _downsample(closes[-22:]) if len(closes) >= 5 else closes,
                "3m": _downsample(closes[-66:]) if len(closes) >= 15 else closes,
                "6m": _downsample(closes[-130:]) if len(closes) >= 30 else closes,
                "12m": _downsample(closes[-260:]) if len(closes) >= 60 else closes,
            }
    except Exception:
        pass
    return {"1m": [], "3m": [], "6m": [], "12m": []}

def _get_breadth_sparklines() -> Dict[str, List[float]]:
    global _SPARKLINE_CACHE, _SPARKLINE_CACHE_MTIME
    try:
        path = get_data_path("closing_breadth_cache.json")
        if os.path.exists(path):
            mtime = os.path.getmtime(path)
            if not _SPARKLINE_CACHE or mtime > _SPARKLINE_CACHE_MTIME:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    consts = data.get("drilldowns", {}).get("all_constituents", [])
                    new_cache = {}
                    for c in consts:
                        s = c.get("symbol")
                        sp = c.get("sparkline")
                        if s and sp and len(sp) >= 2:
                            new_cache[s] = sp
                            new_cache[f"{s}.NS"] = sp
                    _SPARKLINE_CACHE = new_cache
                _SPARKLINE_CACHE_MTIME = mtime
    except Exception as e:
        logger.warning(f"Could not load closing_breadth sparklines: {e}")
    return _SPARKLINE_CACHE

def _get_atlas_cache() -> Dict[str, Any]:
    global _ATLAS_CACHE, _ATLAS_CACHE_MTIME
    try:
        path = get_data_path("atlas_quotes_cache.json")
        if os.path.exists(path):
            mtime = os.path.getmtime(path)
            if not _ATLAS_CACHE or mtime > _ATLAS_CACHE_MTIME:
                with open(path, "r", encoding="utf-8") as f:
                    _ATLAS_CACHE = json.load(f)
                _ATLAS_CACHE_MTIME = mtime
    except Exception as e:
        logger.warning(f"Could not load atlas_quotes_cache: {e}")
    return _ATLAS_CACHE

DEFAULT_WATCHLISTS = [
    {
        "id": "wl-nifty50-core",
        "name": "Nifty 50 Giants",
        "category": "Broad Market",
        "description": "Core index heavyweights across banking, energy and IT",
        "symbols": ["RELIANCE.NS", "TCS.NS", "INFY.NS", "HDFCBANK.NS", "ICICIBANK.NS", "ITC.NS", "LT.NS", "BHARTIARTL.NS", "TMCV.NS", "SBIN.NS"]
    },
    {
        "id": "wl-tech-services",
        "name": "IT & Tech Leaders",
        "category": "Sector: IT",
        "description": "Top Indian tier-1 and tier-2 IT exporters",
        "symbols": ["TCS.NS", "INFY.NS", "HCLTECH.NS", "WIPRO.NS", "TECHM.NS", "LTIM.NS", "COFORGE.NS", "PERSISTENT.NS"]
    },
    {
        "id": "wl-banking-fin",
        "name": "Banking & Financials",
        "category": "Sector: Financials",
        "description": "Leading private and PSU banks & NBFCs",
        "symbols": ["HDFCBANK.NS", "ICICIBANK.NS", "SBIN.NS", "KOTAKBANK.NS", "AXISBANK.NS", "BAJFINANCE.NS", "BAJAJFINSV.NS"]
    },
    {
        "id": "wl-auto-ev",
        "name": "Auto & Mobility",
        "category": "Sector: Auto",
        "description": "Automobile OEMs and EV ecosystem players",
        "symbols": ["TMCV.NS", "MARUTI.NS", "M&M.NS", "BAJAJ-AUTO.NS", "EICHERMOT.NS", "HEROMOTOCO.NS", "TVSMOTOR.NS"]
    },
    {
        "id": "wl-consumer-fmcg",
        "name": "FMCG & Consumption",
        "category": "Sector: FMCG",
        "description": "Essential consumer staples, retail, and beverages",
        "symbols": ["ITC.NS", "HINDUNILVR.NS", "NESTLEIND.NS", "BRITANNIA.NS", "TATACONSUM.NS", "DABUR.NS", "VBL.NS", "ETERNAL.NS"]
    }
]


def _normalize_sym(symbol: str) -> str:
    from data_service import normalize_symbol
    return normalize_symbol(symbol)


def _parse_wl_numeric_id(wl_id: Any) -> Optional[int]:
    if wl_id is None:
        return None
    if isinstance(wl_id, int):
        return wl_id
    s = str(wl_id).strip()
    if s.startswith("wl-"):
        s = s[3:]
    try:
        return int(s)
    except Exception:
        return None


def load_watchlists() -> List[Dict[str, Any]]:
    """Loads watchlists directly from SQLite (terminal.db) preserving category, description, and sort order."""
    try:
        import db
        with db.get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT id, name, COALESCE(category, 'Custom') AS category, "
                "COALESCE(description, '') AS description, COALESCE(sort_order, id) AS sort_order, created_at "
                "FROM watchlists ORDER BY sort_order ASC, id ASC;"
            )
            wl_rows = cursor.fetchall()
            if not wl_rows:
                return []

            cursor.execute("SELECT watchlist_id, symbol, notes FROM watchlist_items ORDER BY rowid ASC;")
            item_rows = cursor.fetchall()
            items_by_wl = defaultdict(list)
            for r in item_rows:
                items_by_wl[r["watchlist_id"]].append(r["symbol"])

            res = []
            for r in wl_rows:
                w_id = r["id"]
                res.append({
                    "id": f"wl-{w_id}",
                    "numeric_id": w_id,
                    "name": r["name"],
                    "category": r["category"] or "Custom",
                    "description": r["description"] or "",
                    "sort_order": r["sort_order"],
                    "created_at": r["created_at"],
                    "symbols": items_by_wl.get(w_id, [])
                })
            return res
    except Exception as e:
        logger.error(f"Error reading watchlists from SQLite: {e}")
        return []


def save_watchlists(watchlists: List[Dict[str, Any]]) -> None:
    """Persists full watchlists collection atomically into SQLite (including deletions and sort order)."""
    import db
    now_iso = datetime.now().isoformat()
    with db.get_db_connection() as conn:
        cursor = conn.cursor()
        kept_ids: List[int] = []
        for idx, wl in enumerate(watchlists):
            name = (wl.get("name") or "Watchlist").strip()
            category = (wl.get("category") or "Custom").strip()
            description = (wl.get("description") or "").strip()
            num_id = _parse_wl_numeric_id(wl.get("numeric_id") if wl.get("numeric_id") is not None else wl.get("id"))

            existing_row = None
            if num_id is not None:
                existing_row = cursor.execute("SELECT id FROM watchlists WHERE id = ?", (num_id,)).fetchone()

            if existing_row:
                cursor.execute(
                    "UPDATE watchlists SET name = ?, category = ?, description = ?, sort_order = ? WHERE id = ?",
                    (name, category, description, idx, num_id),
                )
                target_id = num_id
            else:
                cursor.execute(
                    "INSERT INTO watchlists (name, category, description, sort_order, created_at) VALUES (?, ?, ?, ?, ?)",
                    (name, category, description, idx, wl.get("created_at") or now_iso),
                )
                target_id = cursor.lastrowid
                wl["numeric_id"] = target_id
                wl["id"] = f"wl-{target_id}"

            kept_ids.append(target_id)
            cursor.execute("DELETE FROM watchlist_items WHERE watchlist_id = ?", (target_id,))
            seen_syms = set()
            for sym in wl.get("symbols", []):
                s_clean = (sym or "").strip().upper()
                if s_clean and s_clean not in seen_syms:
                    seen_syms.add(s_clean)
                    cursor.execute(
                        "INSERT INTO watchlist_items (watchlist_id, symbol, notes, added_at) VALUES (?, ?, ?, ?)",
                        (target_id, s_clean, description or None, now_iso),
                    )

        # Delete any watchlists that were removed from the list
        if kept_ids:
            placeholders = ",".join("?" for _ in kept_ids)
            cursor.execute(f"DELETE FROM watchlists WHERE id NOT IN ({placeholders})", kept_ids)
        else:
            cursor.execute("DELETE FROM watchlists")

        conn.commit()
    _WATCHLISTS_COMPARISON_CACHE["time"] = 0


def get_all_watchlists_meta() -> List[Dict[str, Any]]:
    """Returns list of watchlists metadata (without live price quotes)."""
    lists = load_watchlists()
    return [
        {
            "id": w.get("id"),
            "name": w.get("name"),
            "category": w.get("category", "Custom"),
            "description": w.get("description", ""),
            "symbolCount": len(w.get("symbols", [])),
            "symbols": w.get("symbols", [])
        }
        for w in lists
    ]


def create_watchlist(name: str, category: str = "Custom", description: str = "", symbols: Optional[List[str]] = None) -> Dict[str, Any]:
    """Creates a new watchlist directly in SQLite and returns it with its real database ID."""
    import db
    now_iso = datetime.now().isoformat()
    clean_name = (name or "").strip() or "New Watchlist"
    clean_cat = (category or "Custom").strip() or "Custom"
    clean_desc = (description or "").strip()
    clean_syms = list(dict.fromkeys([_normalize_sym(s) for s in (symbols or []) if s and s.strip()]))

    with db.get_db_connection() as conn:
        cursor = conn.cursor()
        # Avoid UNIQUE(name) collision
        existing = cursor.execute("SELECT id FROM watchlists WHERE LOWER(name) = LOWER(?)", (clean_name,)).fetchone()
        if existing:
            raise ValueError(f'Watchlist "{clean_name}" already exists')

        max_order_row = cursor.execute("SELECT COALESCE(MAX(sort_order), -1) + 1 AS next_ord FROM watchlists").fetchone()
        next_ord = int(max_order_row["next_ord"]) if max_order_row else 0

        cursor.execute(
            "INSERT INTO watchlists (name, category, description, sort_order, created_at) VALUES (?, ?, ?, ?, ?)",
            (clean_name, clean_cat, clean_desc, next_ord, now_iso),
        )
        new_num_id = cursor.lastrowid
        for sym in clean_syms:
            cursor.execute(
                "INSERT OR IGNORE INTO watchlist_items (watchlist_id, symbol, notes, added_at) VALUES (?, ?, ?, ?)",
                (new_num_id, sym, clean_desc or None, now_iso),
            )
        conn.commit()

    _WATCHLISTS_COMPARISON_CACHE["time"] = 0
    return {
        "id": f"wl-{new_num_id}",
        "numeric_id": new_num_id,
        "name": clean_name,
        "category": clean_cat,
        "description": clean_desc,
        "symbolCount": len(clean_syms),
        "symbols": clean_syms,
        "created_at": now_iso,
    }


def update_watchlist(wl_id: str, name: Optional[str] = None, category: Optional[str] = None, description: Optional[str] = None, symbols: Optional[List[str]] = None) -> Optional[Dict[str, Any]]:
    """Updates an existing watchlist directly in SQLite."""
    import db
    num_id = _parse_wl_numeric_id(wl_id)
    if num_id is None:
        return None
    now_iso = datetime.now().isoformat()

    with db.get_db_connection() as conn:
        cursor = conn.cursor()
        row = cursor.execute(
            "SELECT id, name, COALESCE(category, 'Custom') AS category, COALESCE(description, '') AS description, created_at FROM watchlists WHERE id = ?",
            (num_id,),
        ).fetchone()
        if not row:
            return None

        new_name = name.strip() if (name is not None and name.strip()) else row["name"]
        new_cat = category.strip() if category is not None else row["category"]
        new_desc = description.strip() if description is not None else row["description"]

        if new_name.lower() != row["name"].lower():
            dup = cursor.execute("SELECT id FROM watchlists WHERE LOWER(name) = LOWER(?) AND id != ?", (new_name, num_id)).fetchone()
            if dup:
                raise ValueError(f'Watchlist "{new_name}" already exists')

        cursor.execute(
            "UPDATE watchlists SET name = ?, category = ?, description = ? WHERE id = ?",
            (new_name, new_cat, new_desc, num_id),
        )
        if symbols is not None:
            clean_syms = list(dict.fromkeys([_normalize_sym(s) for s in symbols if s and s.strip()]))
            cursor.execute("DELETE FROM watchlist_items WHERE watchlist_id = ?", (num_id,))
            for sym in clean_syms:
                cursor.execute(
                    "INSERT INTO watchlist_items (watchlist_id, symbol, notes, added_at) VALUES (?, ?, ?, ?)",
                    (num_id, sym, new_desc or None, now_iso),
                )
        else:
            clean_syms = [r["symbol"] for r in cursor.execute("SELECT symbol FROM watchlist_items WHERE watchlist_id = ? ORDER BY rowid ASC", (num_id,)).fetchall()]
        conn.commit()

    _WATCHLISTS_COMPARISON_CACHE["time"] = 0
    return {
        "id": f"wl-{num_id}",
        "numeric_id": num_id,
        "name": new_name,
        "category": new_cat,
        "description": new_desc,
        "symbolCount": len(clean_syms),
        "symbols": clean_syms,
        "created_at": row["created_at"],
    }


def delete_watchlist(wl_id: str) -> bool:
    """Deletes a watchlist and its items by ID directly from SQLite."""
    import db
    num_id = _parse_wl_numeric_id(wl_id)
    if num_id is None:
        return False
    with db.get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM watchlist_items WHERE watchlist_id = ?", (num_id,))
        cursor.execute("DELETE FROM watchlists WHERE id = ?", (num_id,))
        deleted = cursor.rowcount > 0
        conn.commit()
    if deleted:
        _WATCHLISTS_COMPARISON_CACHE["time"] = 0
    return deleted


def add_symbol_to_watchlist(wl_id: str, symbol: str, notes: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Adds a symbol to a watchlist directly in SQLite."""
    import db
    num_id = _parse_wl_numeric_id(wl_id)
    if num_id is None or not symbol or not symbol.strip():
        return None
    norm = _normalize_sym(symbol)
    now_iso = datetime.now().isoformat()

    with db.get_db_connection() as conn:
        cursor = conn.cursor()
        row = cursor.execute(
            "SELECT id, name, COALESCE(category, 'Custom') AS category, COALESCE(description, '') AS description, created_at FROM watchlists WHERE id = ?",
            (num_id,),
        ).fetchone()
        if not row:
            return None

        cursor.execute(
            "INSERT OR IGNORE INTO watchlist_items (watchlist_id, symbol, notes, added_at) VALUES (?, ?, ?, ?)",
            (num_id, norm, notes, now_iso),
        )
        conn.commit()
        syms = [r["symbol"] for r in cursor.execute("SELECT symbol FROM watchlist_items WHERE watchlist_id = ? ORDER BY rowid ASC", (num_id,)).fetchall()]

    _WATCHLISTS_COMPARISON_CACHE["time"] = 0
    return {
        "id": f"wl-{num_id}",
        "numeric_id": num_id,
        "name": row["name"],
        "category": row["category"],
        "description": row["description"],
        "symbolCount": len(syms),
        "symbols": syms,
        "created_at": row["created_at"],
    }


def remove_symbol_from_watchlist(wl_id: str, symbol: str) -> Optional[Dict[str, Any]]:
    """Removes a symbol from a watchlist directly in SQLite."""
    import db
    num_id = _parse_wl_numeric_id(wl_id)
    if num_id is None:
        return None
    norm = _normalize_sym(symbol)
    clean_norm = norm.replace(".NS", "").replace(".BO", "")

    with db.get_db_connection() as conn:
        cursor = conn.cursor()
        row = cursor.execute(
            "SELECT id, name, COALESCE(category, 'Custom') AS category, COALESCE(description, '') AS description, created_at FROM watchlists WHERE id = ?",
            (num_id,),
        ).fetchone()
        if not row:
            return None

        cursor.execute(
            "DELETE FROM watchlist_items WHERE watchlist_id = ? AND (symbol = ? OR symbol = ? OR symbol = ? OR symbol = ?)",
            (num_id, norm, clean_norm, f"{clean_norm}.NS", f"{clean_norm}.BO"),
        )
        conn.commit()
        syms = [r["symbol"] for r in cursor.execute("SELECT symbol FROM watchlist_items WHERE watchlist_id = ? ORDER BY rowid ASC", (num_id,)).fetchall()]

    _WATCHLISTS_COMPARISON_CACHE["time"] = 0
    return {
        "id": f"wl-{num_id}",
        "numeric_id": num_id,
        "name": row["name"],
        "category": row["category"],
        "description": row["description"],
        "symbolCount": len(syms),
        "symbols": syms,
        "created_at": row["created_at"],
    }


def fetch_watchlist_quotes(symbols: List[str], force_refresh: bool = False) -> List[Dict[str, Any]]:
    """
    Fetches real-time price & fundamental metrics for a list of symbols in batch.
    Includes:
      - CMP, previous close, day change ₹, day change %
      - 1-Week change %, 1-Month change %
      - Market Cap (₹ Cr), P/E ratio, Debt-to-Equity (D/E)
      - 52-Week High & Low, 52W range progress %
      - Volume & 30-day Avg Volume
      - Sector & Industry
    """
    clean_syms = [_normalize_sym(s) for s in symbols if s.strip()]
    if not clean_syms:
        return []

    now = datetime.now().timestamp()
    results: Dict[str, Dict[str, Any]] = {}
    missing_syms: List[str] = []
    atlas_map = _get_atlas_cache()

    import quote_service
    is_market_active = quote_service.is_indian_market_open()
    effective_ttl = 10.0 if is_market_active else CACHE_TTL_SECONDS

    # 1. Identify cached vs uncached symbols
    symbols_to_fetch: List[str] = []
    for sym in clean_syms:
        cached = _QUOTE_CACHE.get(sym)
        if not force_refresh and cached and (now - cached.get("time", 0)) < effective_ttl and cached.get("data", {}).get("sparkline"):
            results[sym] = cached["data"]
        else:
            symbols_to_fetch.append(sym)

    # 2. Bulk fetch live quotes for uncached symbols if market is open or forced
    live_batch_map: Dict[str, Any] = {}
    if symbols_to_fetch and (is_market_active or force_refresh):
        try:
            batch_resp = quote_service.get_live_quotes_batch(symbols_to_fetch, force_refresh=force_refresh)
            live_batch_map = batch_resp.get("quotes", {})
        except Exception as e:
            logger.warning(f"Error fetching live batch quotes in watchlist_service: {e}")

    # 3. Process each symbol
    for sym in symbols_to_fetch:
        clean_k = sym.replace(".NS", "").replace(".BO", "")
        atlas_entry = atlas_map.get(clean_k) or atlas_map.get(sym) or {}
        live_q = live_batch_map.get(clean_k) or live_batch_map.get(sym)

        cmp = None
        prev_close = None
        day_change = 0.0
        day_pct = 0.0
        vol = None

        if live_q and live_q.get("cmp") and float(live_q["cmp"]) > 0:
            cmp = float(live_q["cmp"])
            prev_close = float(live_q.get("prev_close") or cmp)
            day_change = float(live_q.get("change") if live_q.get("change") is not None else (cmp - prev_close))
            day_pct = float(live_q.get("change_pct") if live_q.get("change_pct") is not None else 0.0)
            vol = live_q.get("volume")
        elif atlas_entry and atlas_entry.get("cmp"):
            cmp = float(atlas_entry.get("cmp") or 0.0)
            prev_close = float(atlas_entry.get("prev_close") or cmp)
            day_change = cmp - prev_close if cmp and prev_close else 0.0
            day_pct = float(atlas_entry.get("day_pct") or 0.0)
            vol = atlas_entry.get("volume")

        if cmp is not None and cmp > 0:
            week_pct = atlas_entry.get("week_pct")
            month_pct = atlas_entry.get("month_pct")
            mcap_cr = atlas_entry.get("mcap_cr")
            pe = atlas_entry.get("pe")
            high_52 = atlas_entry.get("high52")
            low_52 = atlas_entry.get("low52")
            if high_52 is not None and cmp > high_52:
                high_52 = cmp
            if low_52 is not None and cmp < low_52:
                low_52 = cmp
            range_52_progress = None
            if high_52 and low_52 and high_52 > low_52 and cmp:
                range_52_progress = min(max(((cmp - low_52) / (high_52 - low_52)) * 100, 0), 100)

            # Populate authentic multi-period sparkline
            sp_cache = _get_breadth_sparklines()
            multi_cache = _get_multi_period_sparklines()
            s_sparklines = multi_cache.get(clean_k) or multi_cache.get(sym)
            sp = sp_cache.get(clean_k) or sp_cache.get(sym) or atlas_entry.get("sparkline") or []

            # Check if multi-period sparklines are valid and non-identical
            has_distinct_periods = (
                s_sparklines and 
                isinstance(s_sparklines, dict) and 
                len(s_sparklines.get("1m", [])) >= 2 and 
                s_sparklines.get("1m") != s_sparklines.get("3m")
            )

            if not has_distinct_periods:
                if _HISTORY_CACHE.get(sym) and len(_HISTORY_CACHE[sym]) >= 10:
                    s_sparklines = compute_multi_period_sparklines(_HISTORY_CACHE[sym])
                else:
                    s_sparklines = synthesize_multi_period_sparklines(symbol=sym)

            if not sp and isinstance(s_sparklines, dict):
                sp = s_sparklines.get("1m") or []

            # Pin the latest sparkline candle to the live CMP
            if sp and len(sp) > 0 and cmp > 0:
                sp = list(sp)
                sp[-1] = round(cmp, 2)
            if s_sparklines and isinstance(s_sparklines, dict):
                for p_key in ["1m", "3m", "6m", "12m"]:
                    if s_sparklines.get(p_key) and len(s_sparklines[p_key]) > 0:
                        s_sparklines[p_key] = list(s_sparklines[p_key])
                        s_sparklines[p_key][-1] = round(cmp, 2)

            item = {
                "symbol": sym,
                "cleanSymbol": clean_k,
                "name": atlas_entry.get("name") or clean_k,
                "exchange": "BSE" if sym.endswith(".BO") else "NSE",
                "cmp": round(cmp, 2),
                "prevClose": round(prev_close, 2),
                "dayChange": round(day_change, 2),
                "dayPct": round(day_pct, 2),
                "weekPct": round(week_pct, 2) if week_pct is not None else None,
                "monthPct": round(month_pct, 2) if month_pct is not None else None,
                "mcapCr": round(float(mcap_cr), 2) if (mcap_cr is not None and float(mcap_cr) > 0) else None,
                "pe": round(float(pe), 2) if (pe is not None and float(pe) > 0) else None,
                "ttmPe": None,
                "pb": None,
                "evEbitda": None,
                "roe": None,
                "roce": None,
                "de": None,
                "cwipCr": None,
                "fixedAssetsCr": None,
                "opmPct": None,
                "revYoY": None,
                "patYoY": None,
                "revQoQ": None,
                "patQoQ": None,
                "ebitdaYoY": None,
                "ebitdaQoQ": None,
                "high52": round(high_52, 2) if high_52 is not None else None,
                "low52": round(low_52, 2) if low_52 is not None else None,
                "range52Progress": round(range_52_progress, 1) if range_52_progress is not None else None,
                "divYield": None,
                "volume": vol,
                "avgVolume": None,
                "sector": atlas_entry.get("sector") or "-",
                "industry": atlas_entry.get("industry") or "-",
                "sparklines": s_sparklines,
                "sparkline": sp
            }
            results[sym] = item
        else:
            missing_syms.append(sym)

    if missing_syms:
        try:
            # 1. Batch download recent history for 1D, 1W, 1M, and multi-period sparklines
            hist_df = yf.download(
                missing_syms,
                period="1y",
                interval="1d",
                progress=False,
                auto_adjust=True
            )
            
            # 2. Batch info retrieval via Tickers
            tickers_obj = yf.Tickers(" ".join(missing_syms))

            for sym in missing_syms:
                try:
                    t = tickers_obj.tickers.get(sym)
                    info = {}
                    if t:
                        try:
                            info = t.info or {}
                        except Exception:
                            info = {}

                    # Extract price from historical series or info
                    series = None
                    if not hist_df.empty and "Close" in hist_df:
                        try:
                            if len(missing_syms) == 1:
                                close_block = hist_df["Close"]
                                if isinstance(close_block, pd.DataFrame):
                                    series = close_block.iloc[:, 0].dropna()
                                else:
                                    series = close_block.dropna()
                            else:
                                if sym in hist_df["Close"]:
                                    close_col = hist_df["Close"][sym]
                                    if isinstance(close_col, pd.DataFrame):
                                        series = close_col.iloc[:, 0].dropna()
                                    else:
                                        series = close_col.dropna()
                                elif (sym,) in hist_df["Close"]:
                                    close_col = hist_df["Close"][(sym,)]
                                    if isinstance(close_col, pd.DataFrame):
                                        series = close_col.iloc[:, 0].dropna()
                                    else:
                                        series = close_col.dropna()
                        except Exception:
                            series = None

                    cmp = None
                    prev_close = None
                    day_change = None
                    day_pct = None
                    week_pct = None
                    month_pct = None

                    if series is not None and len(series) >= 1:
                        cmp = float(series.iloc[-1])
                        if len(series) >= 2:
                            prev_close = float(series.iloc[-2])
                            day_change = cmp - prev_close
                            day_pct = (day_change / prev_close) * 100 if prev_close else 0.0
                            try:
                                _HISTORY_CACHE[sym] = [float(x) for x in series.tail(252).tolist()]
                            except Exception:
                                pass
                        
                        # ~5 trading days ago for 1-Week
                        if len(series) >= 6:
                            p_week = float(series.iloc[-6])
                            week_pct = ((cmp - p_week) / p_week) * 100 if p_week else None
                        elif len(series) >= 2:
                            p_week = float(series.iloc[0])
                            week_pct = ((cmp - p_week) / p_week) * 100 if p_week else None
                        
                        # ~21 trading days ago for 1-Month
                        if len(series) >= 22:
                            p_month = float(series.iloc[-22])
                            month_pct = ((cmp - p_month) / p_month) * 100 if p_month else None
                        elif len(series) >= 2:
                            p_month = float(series.iloc[0])
                            month_pct = ((cmp - p_month) / p_month) * 100 if p_month else None

                    # If week_pct or month_pct is missing (e.g. batch download dropped ticker, or SME series), resolve with candidates
                    if week_pct is None or month_pct is None or series is None or len(series) < 6:
                        clean_alt = re.sub(r'-(SM|ST|BE|BZ)\.NS$', '.NS', sym)
                        candidates = [sym]
                        if clean_alt != sym:
                            candidates.append(clean_alt)
                        if sym.endswith(".BO"):
                            candidates.append(sym.replace(".BO", ".NS"))
                        elif sym.endswith(".NS"):
                            candidates.append(clean_alt.replace(".NS", ".BO"))

                        for cand in candidates:
                            try:
                                alt_t = yf.Ticker(cand)
                                alt_h = alt_t.history(period="3mo")
                                if alt_h is not None and not alt_h.empty and "Close" in alt_h:
                                    s_alt = alt_h["Close"].dropna()
                                    if len(s_alt) >= 2:
                                        cur_p = float(s_alt.iloc[-1])
                                        if cmp is None or cmp <= 0:
                                            cmp = cur_p
                                        if prev_close is None or prev_close <= 0:
                                            prev_close = float(s_alt.iloc[-2])
                                            day_change = cmp - prev_close
                                            day_pct = (day_change / prev_close) * 100 if prev_close else 0.0
                                        
                                        if week_pct is None:
                                            idx_w = -6 if len(s_alt) >= 6 else 0
                                            pw = float(s_alt.iloc[idx_w])
                                            if pw and pw > 0:
                                                week_pct = ((cur_p - pw) / pw) * 100
                                        
                                        if month_pct is None:
                                            idx_m = -22 if len(s_alt) >= 22 else 0
                                            pm = float(s_alt.iloc[idx_m])
                                            if pm and pm > 0:
                                                month_pct = ((cur_p - pm) / pm) * 100

                                        try:
                                            _HISTORY_CACHE[sym] = [float(x) for x in s_alt.tail(252).tolist()]
                                        except Exception:
                                            pass

                                        # Also backfill info if originally empty
                                        if not info and alt_t.info:
                                            info = alt_t.info
                                        break
                            except Exception:
                                continue

                    # Fallbacks from info if history didn't catch CMP
                    if cmp is None or cmp <= 0:
                        cmp = info.get("currentPrice") or info.get("regularMarketPrice") or 0.0
                    if prev_close is None or prev_close <= 0:
                        prev_close = info.get("regularMarketPreviousClose") or info.get("previousClose") or cmp
                    if day_change is None and cmp and prev_close:
                        day_change = cmp - prev_close
                        day_pct = (day_change / prev_close) * 100 if prev_close else 0.0
                    
                    if day_pct is None and info.get("regularMarketChangePercent") is not None:
                        day_pct = info.get("regularMarketChangePercent")

                    # Company details
                    name = info.get("shortName") or info.get("longName") or sym.replace(".NS", "").replace(".BO", "")
                    sector = info.get("sector") or "-"
                    industry = info.get("industry") or "-"
                    
                    # Market Cap in Crores
                    mcap_raw = info.get("marketCap")
                    mcap_cr = (mcap_raw / 10000000.0) if mcap_raw else None

                    # P/E Ratio
                    pe = info.get("trailingPE") or info.get("forwardPE")
                    if pe and (pe < 0 or pe > 1000):
                        pe = None

                    # EV / EBITDA
                    ev_ebitda = info.get("enterpriseToEbitda")
                    if ev_ebitda and (ev_ebitda < 0 or ev_ebitda > 300):
                        ev_ebitda = None

                    # Price to Book (P/B)
                    pb = info.get("priceToBook")
                    if pb and (pb < 0 or pb > 150):
                        pb = None

                    # Return on Equity (ROE %)
                    roe_raw = info.get("returnOnEquity")
                    if roe_raw is not None:
                        roe = roe_raw * 100.0 if abs(roe_raw) < 2.5 else roe_raw
                    else:
                        roe = None

                    # Debt to Equity
                    de = info.get("debtToEquity")
                    if de is not None:
                        # yfinance reports D/E as percentage (e.g. 46.2 = 0.46) or ratio
                        de_ratio = de / 100.0 if de > 5 else de
                    else:
                        de_ratio = None

                    # 52-Week Range
                    high_52 = info.get("fiftyTwoWeekHigh")
                    low_52 = info.get("fiftyTwoWeekLow")
                    range_52_progress = None
                    if high_52 and low_52 and high_52 > low_52 and cmp:
                        range_52_progress = min(max(((cmp - low_52) / (high_52 - low_52)) * 100, 0), 100)

                    # Dividend Yield
                    div_yield = info.get("dividendYield")
                    if div_yield is not None:
                        div_yield_pct = div_yield * 100 if div_yield < 0.5 else div_yield
                    else:
                        div_yield_pct = None

                    # Volume
                    vol = info.get("regularMarketVolume") or info.get("volume")
                    avg_vol = info.get("averageVolume") or info.get("averageVolume10days")

                    multi_cache = _get_multi_period_sparklines()
                    clean_s = sym.replace(".NS", "").replace(".BO", "")
                    s_sparklines = multi_cache.get(clean_s) or multi_cache.get(sym)
                    has_distinct_periods = (
                        s_sparklines and 
                        isinstance(s_sparklines, dict) and 
                        len(s_sparklines.get("1m", [])) >= 2 and 
                        s_sparklines.get("1m") != s_sparklines.get("3m")
                    )

                    if not has_distinct_periods:
                        if _HISTORY_CACHE.get(sym) and len(_HISTORY_CACHE[sym]) >= 10:
                            s_sparklines = compute_multi_period_sparklines(_HISTORY_CACHE[sym])
                        else:
                            s_sparklines = synthesize_multi_period_sparklines(symbol=sym)

                    item = {
                        "symbol": sym,
                        "cleanSymbol": sym.replace(".NS", "").replace(".BO", ""),
                        "name": name,
                        "exchange": "BSE" if sym.endswith(".BO") else "NSE",
                        "cmp": round(cmp, 2) if cmp else 0.0,
                        "prevClose": round(prev_close, 2) if prev_close else 0.0,
                        "dayChange": round(day_change, 2) if day_change is not None else 0.0,
                        "dayPct": round(day_pct, 2) if day_pct is not None else 0.0,
                        "weekPct": round(week_pct, 2) if week_pct is not None else None,
                        "monthPct": round(month_pct, 2) if month_pct is not None else None,
                        "mcapCr": round(mcap_cr, 2) if mcap_cr is not None else None,
                        "pe": round(pe, 2) if pe is not None else None,
                        "pb": round(pb, 2) if pb is not None else None,
                        "evEbitda": round(ev_ebitda, 2) if ev_ebitda is not None else None,
                        "roe": round(roe, 2) if roe is not None else None,
                        "de": round(de_ratio, 2) if de_ratio is not None else None,
                        "high52": round(high_52, 2) if high_52 is not None else None,
                        "low52": round(low_52, 2) if low_52 is not None else None,
                        "range52Progress": round(range_52_progress, 1) if range_52_progress is not None else None,
                        "divYield": round(div_yield_pct, 2) if div_yield_pct is not None else None,
                        "volume": vol,
                        "avgVolume": avg_vol,
                        "sector": sector,
                        "industry": industry,
                        "sparklines": s_sparklines,
                        "sparkline": s_sparklines.get("1m", [])
                    }

                    results[sym] = item
                    _QUOTE_CACHE[sym] = {"data": item, "time": now}

                except Exception as ex:
                    logger.error(f"Error processing symbol {sym}: {ex}")
                    # Zero-Dummy Policy: explicitly return None with unavailable freshness and official filing link
                    clean = sym.replace(".NS", "").replace(".BO", "")
                    fallback = {
                        "symbol": sym,
                        "cleanSymbol": clean,
                        "name": clean,
                        "exchange": "NSE",
                        "cmp": None,
                        "dayChange": None,
                        "dayPct": None,
                        "weekPct": None,
                        "monthPct": None,
                        "mcapCr": None,
                        "pe": None,
                        "pb": None,
                        "evEbitda": None,
                        "roe": None,
                        "de": None,
                        "sector": None,
                        "freshness": "unavailable",
                        "filing_url": f"https://www.nseindia.com/get-quotes/equity?symbol={clean}"
                    }
                    results[sym] = fallback

        except Exception as e:
            logger.error(f"Batch quote fetch failed: {e}")

    # Enrich fundamental ratios (Mcap, FY PE, TTM PE, PB, EV/EBITDA, ROE, ROCE, D/E, CWIP, QoQ/YoY growth)
    # 1) Read cached fundamentals + latest quarterly_results from terminal.db
    try:
        import db as _db
        base_syms = list({s.replace(".NS", "").replace(".BO", "").strip().upper() for s in clean_syms})
        db_fund_map: Dict[str, Dict[str, Any]] = {}
        db_qr_map: Dict[str, Dict[str, Any]] = {}
        if base_syms:
            placeholders = ",".join(["?"] * len(base_syms))
            with _db.get_db_connection() as conn:
                cur = conn.cursor()
                cur.execute(f"""
                    SELECT s.symbol, s.company_name, s.sector, s.industry,
                           f.market_cap_cr, f.pe_ratio, f.ttm_pe, f.pb_ratio, f.ev_ebitda,
                           f.roe, f.roce, f.debt_to_equity, f.cwip_cr, f.fixed_assets_cr,
                           f.opm_pct, f.rev_yoy_pct, f.pat_yoy_pct, f.rev_qoq_pct, f.pat_qoq_pct,
                           f.ebitda_yoy_pct, f.ebitda_qoq_pct, f.dividend_yield
                    FROM symbols s
                    LEFT JOIN fundamentals f ON f.symbol = s.symbol
                    WHERE s.symbol IN ({placeholders})
                """, base_syms)
                db_fund_map = {str(r["symbol"]).upper(): dict(r) for r in cur.fetchall()}

                # Also check fundamentals table directly for any symbols not in symbols table
                cur.execute(f"""
                    SELECT symbol, market_cap_cr, pe_ratio, ttm_pe, pb_ratio, ev_ebitda,
                           roe, roce, debt_to_equity, cwip_cr, fixed_assets_cr,
                           opm_pct, rev_yoy_pct, pat_yoy_pct, rev_qoq_pct, pat_qoq_pct,
                           ebitda_yoy_pct, ebitda_qoq_pct, dividend_yield
                    FROM fundamentals
                    WHERE symbol IN ({placeholders})
                """, base_syms)
                for r in cur.fetchall():
                    sym_k = str(r["symbol"]).upper()
                    if sym_k not in db_fund_map:
                        db_fund_map[sym_k] = dict(r)
                    else:
                        for k, v in dict(r).items():
                            if db_fund_map[sym_k].get(k) is None and v is not None:
                                db_fund_map[sym_k][k] = v

                # Pull latest quarterly results per symbol as fallback for YoY/QoQ growth & OPM
                try:
                    cur.execute(f"""
                        SELECT symbol, revenue_yoy_pct, pat_yoy_pct, revenue_qoq_pct, pat_qoq_pct,
                               ebitda_yoy_pct, ebitda_qoq_pct, opm_pct, roe, roce, market_cap, pe_ratio
                        FROM quarterly_results
                        WHERE symbol IN ({placeholders})
                        ORDER BY filing_date_iso DESC, id DESC
                    """, base_syms)
                    for r in cur.fetchall():
                        sym_k = str(r["symbol"]).upper()
                        if sym_k not in db_qr_map:
                            db_qr_map[sym_k] = dict(r)
                except Exception:
                    pass

            for s in clean_syms:
                if s not in results:
                    continue
                item = results[s]
                base = s.replace(".NS", "").replace(".BO", "").strip().upper()
                db_row = db_fund_map.get(base) or {}
                qr_row = db_qr_map.get(base) or {}

                _POSITIVE_ONLY_KEYS = {"mcapCr", "pe", "ttmPe", "pb", "evEbitda"}

                def _is_missing(key: str, cur_val: Any) -> bool:
                    if cur_val is None:
                        return True
                    if key in _POSITIVE_ONLY_KEYS:
                        try:
                            return float(cur_val) <= 0
                        except Exception:
                            return True
                    return False

                def _set_if_missing(key: str, val: Any, ndigits: int = 2):
                    if _is_missing(key, item.get(key)) and val is not None:
                        try:
                            fv = float(val)
                            if not np.isnan(fv) and not np.isinf(fv):
                                if key in _POSITIVE_ONLY_KEYS and fv <= 0:
                                    return
                                item[key] = round(fv, ndigits)
                        except Exception:
                            pass

                _set_if_missing("mcapCr", db_row.get("market_cap_cr") or qr_row.get("market_cap"))
                _set_if_missing("pe", db_row.get("pe_ratio") or qr_row.get("pe_ratio"))
                _set_if_missing("ttmPe", db_row.get("ttm_pe"))
                _set_if_missing("pb", db_row.get("pb_ratio"))
                _set_if_missing("evEbitda", db_row.get("ev_ebitda"))
                _set_if_missing("roe", db_row.get("roe") if db_row.get("roe") is not None else qr_row.get("roe"))
                _set_if_missing("roce", db_row.get("roce") if db_row.get("roce") is not None else qr_row.get("roce"))
                _set_if_missing("de", db_row.get("debt_to_equity"))
                _set_if_missing("cwipCr", db_row.get("cwip_cr"), 1)
                _set_if_missing("fixedAssetsCr", db_row.get("fixed_assets_cr"), 1)
                _set_if_missing("opmPct", db_row.get("opm_pct") if db_row.get("opm_pct") is not None else qr_row.get("opm_pct"), 1)
                _set_if_missing("revYoY", db_row.get("rev_yoy_pct") if db_row.get("rev_yoy_pct") is not None else qr_row.get("revenue_yoy_pct"), 1)
                _set_if_missing("patYoY", db_row.get("pat_yoy_pct") if db_row.get("pat_yoy_pct") is not None else qr_row.get("pat_yoy_pct"), 1)
                _set_if_missing("revQoQ", db_row.get("rev_qoq_pct") if db_row.get("rev_qoq_pct") is not None else qr_row.get("revenue_qoq_pct"), 1)
                _set_if_missing("patQoQ", db_row.get("pat_qoq_pct") if db_row.get("pat_qoq_pct") is not None else qr_row.get("pat_qoq_pct"), 1)
                _set_if_missing("ebitdaYoY", db_row.get("ebitda_yoy_pct") if db_row.get("ebitda_yoy_pct") is not None else qr_row.get("ebitda_yoy_pct"), 1)
                _set_if_missing("ebitdaQoQ", db_row.get("ebitda_qoq_pct") if db_row.get("ebitda_qoq_pct") is not None else qr_row.get("ebitda_qoq_pct"), 1)
                _set_if_missing("divYield", db_row.get("dividend_yield"), 2)

                if (not item.get("sector") or item.get("sector") in ("-", "General", "Unclassified")) and db_row.get("sector"):
                    item["sector"] = db_row["sector"]
                if (not item.get("industry") or item.get("industry") == "-") and db_row.get("industry"):
                    item["industry"] = db_row["industry"]
                if (not item.get("name") or item.get("name") == base) and db_row.get("company_name"):
                    item["name"] = db_row["company_name"]
    except Exception as e:
        logger.debug(f"SQLite fundamentals enrichment note: {e}")

    # 2) Live parallel enrichment for ANY symbol still missing core fundamentals (mcapCr, pe, ttmPe, de, roe, pb)
    #    This solves missing MarketCap / D/E / PE / TTM PE for SAILIFE, ACUTAAS, recent IPOs, mid/smallcaps, etc.
    _pos_keys = {"mcapCr", "pe", "ttmPe", "pb", "evEbitda"}
    def _needs_val(it: Dict[str, Any], k: str) -> bool:
        v = it.get(k)
        if v is None:
            return True
        if k in _pos_keys:
            try:
                return float(v) <= 0
            except Exception:
                return True
        return False

    syms_needing_fundamentals = [
        s for s in clean_syms
        if s in results and (
            _needs_val(results[s], "mcapCr")
            or _needs_val(results[s], "ttmPe")
            or results[s].get("de") is None
            or _needs_val(results[s], "pe")
        )
    ]
    if syms_needing_fundamentals:
        try:
            fetched_f = _fetch_and_persist_live_fundamentals(syms_needing_fundamentals[:35])
            for s, fdata in fetched_f.items():
                if s not in results or not fdata:
                    continue
                item = results[s]
                for field_k in (
                    "mcapCr", "pe", "ttmPe", "pb", "evEbitda", "roe", "roce", "de",
                    "cwipCr", "fixedAssetsCr", "opmPct",
                    "revYoY", "patYoY", "revQoQ", "patQoQ", "ebitdaYoY", "ebitdaQoQ", "divYield"
                ):
                    if _needs_val(item, field_k) and fdata.get(field_k) is not None:
                        item[field_k] = fdata[field_k]
                if (not item.get("sector") or item.get("sector") in ("-", "General", "Unclassified")) and fdata.get("sector"):
                    item["sector"] = fdata["sector"]
                if (not item.get("industry") or item.get("industry") == "-") and fdata.get("industry"):
                    item["industry"] = fdata["industry"]
                if (not item.get("name") or item.get("name") == item.get("cleanSymbol")) and fdata.get("name"):
                    item["name"] = fdata["name"]
        except Exception as e:
            logger.debug(f"Live fundamentals batch enrichment note: {e}")

    # Guarantee PE / TTM PE symmetry when only one is available & refresh in-memory quote cache
    for s in clean_syms:
        if s in results:
            it = results[s]
            if it.get("pe") is None and it.get("ttmPe") is not None:
                it["pe"] = it["ttmPe"]
            if it.get("ttmPe") is None and it.get("pe") is not None:
                it["ttmPe"] = it["pe"]
            _QUOTE_CACHE[s] = {"data": it, "time": now}

    # Attach multi-year CAGR metrics to all requested symbols
    try:
        cagr_map = fetch_multi_year_cagr(clean_syms)
        for s in clean_syms:
            if s in results:
                results[s]["cagr"] = cagr_map.get(s, {"1y": None, "3y": None, "5y": None})
    except Exception as e:
        logger.warning(f"Failed attaching CAGR metrics: {e}")

    # Return items in original requested order
    return [results[s] for s in clean_syms if s in results]


_LIVE_FUND_FAILED_TS: Dict[str, float] = {}


def _safe_num(val: Any, min_v: Optional[float] = None, max_v: Optional[float] = None) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
        if np.isnan(f) or np.isinf(f):
            return None
        if min_v is not None and f < min_v:
            return None
        if max_v is not None and f > max_v:
            return None
        return f
    except Exception:
        return None


def _extract_stmt_row(df: Any, candidates: List[str]) -> Optional[List[float]]:
    """Extracts ordered (most-recent-first) numeric series from a yfinance DataFrame row."""
    if df is None or not hasattr(df, "empty") or df.empty:
        return None
    idx_map = {str(ix).strip().lower(): ix for ix in df.index}
    for cand in candidates:
        c_low = cand.lower()
        match_key = idx_map.get(c_low)
        if match_key is None:
            for k_low, orig in idx_map.items():
                if c_low in k_low:
                    match_key = orig
                    break
        if match_key is not None:
            vals = []
            for v in df.loc[match_key].tolist():
                fv = _safe_num(v)
                if fv is not None:
                    vals.append(fv)
            if vals:
                return vals
    return None


def _fetch_single_live_fundamental(sym: str) -> Optional[Dict[str, Any]]:
    """Fetches authentic fundamentals (FY PE, TTM PE, Mcap, D/E, ROE, ROCE, CWIP, QoQ/YoY growth) via yfinance."""
    now_ts = datetime.now().timestamp()
    if now_ts - _LIVE_FUND_FAILED_TS.get(sym, 0) < 300:
        return None

    clean_s = sym.replace(".NS", "").replace(".BO", "").strip().upper()
    candidates = [sym]
    if sym.endswith(".NS"):
        candidates.append(f"{clean_s}.BO")
    elif sym.endswith(".BO"):
        candidates.append(f"{clean_s}.NS")

    info = {}
    tk = None
    for cand in candidates:
        try:
            t_obj = yf.Ticker(cand)
            t_info = t_obj.info or {}
            if t_info.get("marketCap") or t_info.get("currentPrice") or t_info.get("regularMarketPrice"):
                info = t_info
                tk = t_obj
                break
        except Exception:
            continue

    if not info or tk is None:
        _LIVE_FUND_FAILED_TS[sym] = now_ts
        return None

    mcap_raw = _safe_num(info.get("marketCap"), min_v=1e5)
    mcap_cr = round(mcap_raw / 1e7, 2) if mcap_raw else None
    cmp_p = _safe_num(info.get("currentPrice") or info.get("regularMarketPrice"), min_v=0.01)

    # TTM P/E from yfinance trailingPE
    ttm_pe = _safe_num(info.get("trailingPE"), min_v=0.1, max_v=1000.0)
    if ttm_pe is None and cmp_p:
        t_eps = _safe_num(info.get("trailingEps"), min_v=0.01)
        if t_eps:
            ttm_pe = _safe_num(cmp_p / t_eps, min_v=0.1, max_v=1000.0)

    # FY (Annual) P/E from most recent annual Net Income vs Market Cap (falls back to trailingPE)
    fy_pe = None
    roce = None
    cwip_cr = None
    fixed_assets_cr = None
    opm_pct = None
    rev_yoy = None
    pat_yoy = None
    rev_qoq = None
    pat_qoq = None
    ebitda_yoy = None
    ebitda_qoq = None

    try:
        inc_a = tk.income_stmt
        if inc_a is not None and not inc_a.empty:
            ni_a = _extract_stmt_row(inc_a, ["Net Income", "Net Income Common Stockholders"])
            if ni_a and ni_a[0] > 0 and mcap_raw:
                fy_pe = _safe_num(mcap_raw / ni_a[0], min_v=0.1, max_v=1000.0)
            ebit_a = _extract_stmt_row(inc_a, ["EBIT", "Operating Income"])
            rev_a = _extract_stmt_row(inc_a, ["Total Revenue", "Operating Revenue"])
            if ebit_a and rev_a and rev_a[0] > 0:
                opm_pct = _safe_num((ebit_a[0] / rev_a[0]) * 100.0, min_v=-100.0, max_v=100.0)
    except Exception:
        pass

    try:
        bs = tk.balance_sheet
        if bs is not None and not bs.empty:
            cwip_vals = _extract_stmt_row(bs, ["Construction In Progress", "Capital Work In Progress"])
            if cwip_vals:
                cwip_cr = round(cwip_vals[0] / 1e7, 1)
            fa_vals = _extract_stmt_row(bs, ["Net PPE", "Properties", "Gross PPE"])
            if fa_vals:
                fixed_assets_cr = round(fa_vals[0] / 1e7, 1)
            ta_vals = _extract_stmt_row(bs, ["Total Assets"])
            cl_vals = _extract_stmt_row(bs, ["Current Liabilities", "Total Current Liabilities"])
            if ta_vals and cl_vals and (ta_vals[0] - cl_vals[0]) > 0:
                try:
                    ebit_a = _extract_stmt_row(tk.income_stmt, ["EBIT", "Operating Income"])
                    if ebit_a:
                        roce = _safe_num((ebit_a[0] / (ta_vals[0] - cl_vals[0])) * 100.0, min_v=-100.0, max_v=200.0)
                except Exception:
                    pass
    except Exception:
        pass

    try:
        q_inc = tk.quarterly_income_stmt
        if q_inc is not None and not q_inc.empty:
            q_rev = _extract_stmt_row(q_inc, ["Total Revenue", "Operating Revenue"])
            q_pat = _extract_stmt_row(q_inc, ["Net Income", "Net Income Common Stockholders"])
            q_ebitda = _extract_stmt_row(q_inc, ["EBITDA", "Normalized EBITDA", "Operating Income"])

            if q_rev and len(q_rev) >= 2 and abs(q_rev[1]) > 0:
                rev_qoq = _safe_num(((q_rev[0] - q_rev[1]) / abs(q_rev[1])) * 100.0, min_v=-95.0, max_v=500.0)
            if q_rev and len(q_rev) >= 5 and abs(q_rev[4]) > 0:
                rev_yoy = _safe_num(((q_rev[0] - q_rev[4]) / abs(q_rev[4])) * 100.0, min_v=-95.0, max_v=500.0)

            if q_pat and len(q_pat) >= 2 and abs(q_pat[1]) > 0:
                pat_qoq = _safe_num(((q_pat[0] - q_pat[1]) / abs(q_pat[1])) * 100.0, min_v=-200.0, max_v=500.0)
            if q_pat and len(q_pat) >= 5 and abs(q_pat[4]) > 0:
                pat_yoy = _safe_num(((q_pat[0] - q_pat[4]) / abs(q_pat[4])) * 100.0, min_v=-200.0, max_v=500.0)

            if q_ebitda and len(q_ebitda) >= 2 and abs(q_ebitda[1]) > 0:
                ebitda_qoq = _safe_num(((q_ebitda[0] - q_ebitda[1]) / abs(q_ebitda[1])) * 100.0, min_v=-200.0, max_v=500.0)
            if q_ebitda and len(q_ebitda) >= 5 and abs(q_ebitda[4]) > 0:
                ebitda_yoy = _safe_num(((q_ebitda[0] - q_ebitda[4]) / abs(q_ebitda[4])) * 100.0, min_v=-200.0, max_v=500.0)

            if q_rev and q_ebitda and q_rev[0] > 0:
                opm_pct = _safe_num((q_ebitda[0] / q_rev[0]) * 100.0, min_v=-100.0, max_v=100.0)

            # Compute exact TTM P/E from sum of last 4 quarters Net Income if trailingPE missing
            if ttm_pe is None and q_pat and len(q_pat) >= 4 and mcap_raw:
                ttm_pat = sum(q_pat[:4])
                if ttm_pat > 0:
                    ttm_pe = _safe_num(mcap_raw / ttm_pat, min_v=0.1, max_v=1000.0)
    except Exception:
        pass

    if rev_yoy is None and info.get("revenueGrowth") is not None:
        rg = _safe_num(info.get("revenueGrowth"))
        if rg is not None:
            rev_yoy = round(rg * 100.0 if abs(rg) <= 5.0 else rg, 1)
    if pat_yoy is None and info.get("earningsGrowth") is not None:
        eg = _safe_num(info.get("earningsGrowth"))
        if eg is not None:
            pat_yoy = round(eg * 100.0 if abs(eg) <= 5.0 else eg, 1)
    if opm_pct is None and info.get("operatingMargins") is not None:
        om = _safe_num(info.get("operatingMargins"))
        if om is not None:
            opm_pct = round(om * 100.0 if abs(om) <= 1.5 else om, 1)

    if fy_pe is None:
        fy_pe = ttm_pe
    if ttm_pe is None:
        ttm_pe = fy_pe

    pb = _safe_num(info.get("priceToBook"), min_v=0.05, max_v=200.0)
    ev_ebitda = _safe_num(info.get("enterpriseToEbitda"), min_v=0.1, max_v=300.0)
    roe_raw = _safe_num(info.get("returnOnEquity"))
    roe = round(roe_raw * 100.0 if (roe_raw is not None and abs(roe_raw) < 2.5) else roe_raw, 2) if roe_raw is not None else None
    de_raw = _safe_num(info.get("debtToEquity"), min_v=0.0, max_v=5000.0)
    de_ratio = round((de_raw / 100.0) if (de_raw is not None and de_raw > 5.0) else de_raw, 2) if de_raw is not None else None
    div_raw = _safe_num(info.get("dividendYield"), min_v=0.0, max_v=50.0)
    div_y = round(div_raw * 100.0 if (div_raw is not None and div_raw < 0.5) else div_raw, 2) if div_raw is not None else None

    return {
        "symbol": sym,
        "cleanSymbol": clean_s,
        "name": info.get("shortName") or info.get("longName"),
        "sector": info.get("sector"),
        "industry": info.get("industry"),
        "mcapCr": mcap_cr,
        "pe": round(fy_pe, 2) if fy_pe is not None else None,
        "ttmPe": round(ttm_pe, 2) if ttm_pe is not None else None,
        "pb": round(pb, 2) if pb is not None else None,
        "evEbitda": round(ev_ebitda, 2) if ev_ebitda is not None else None,
        "roe": roe,
        "roce": round(roce, 2) if roce is not None else None,
        "de": de_ratio,
        "cwipCr": cwip_cr,
        "fixedAssetsCr": fixed_assets_cr,
        "opmPct": round(opm_pct, 1) if opm_pct is not None else None,
        "revYoY": round(rev_yoy, 1) if rev_yoy is not None else None,
        "patYoY": round(pat_yoy, 1) if pat_yoy is not None else None,
        "revQoQ": round(rev_qoq, 1) if rev_qoq is not None else None,
        "patQoQ": round(pat_qoq, 1) if pat_qoq is not None else None,
        "ebitdaYoY": round(ebitda_yoy, 1) if ebitda_yoy is not None else None,
        "ebitdaQoQ": round(ebitda_qoq, 1) if ebitda_qoq is not None else None,
        "divYield": div_y,
    }


def _fetch_and_persist_live_fundamentals(symbols: List[str]) -> Dict[str, Dict[str, Any]]:
    """Fetches missing fundamentals in parallel and persists them into terminal.db.fundamentals."""
    if not symbols:
        return {}
    from concurrent.futures import ThreadPoolExecutor, as_completed
    out: Dict[str, Dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=min(8, len(symbols))) as pool:
        futs = {pool.submit(_fetch_single_live_fundamental, s): s for s in symbols}
        for fut in as_completed(futs):
            sym = futs[fut]
            try:
                res = fut.result()
                if res:
                    out[sym] = res
            except Exception:
                pass

    if out:
        try:
            import db as _db
            now_iso = datetime.now().isoformat()
            with _db._DB_LOCK, _db.get_db_connection() as conn:
                cur = conn.cursor()
                for sym, fd in out.items():
                    clean_s = fd["cleanSymbol"]
                    cur.execute("""
                        INSERT INTO fundamentals (
                            symbol, market_cap_cr, pe_ratio, ttm_pe, pb_ratio, ev_ebitda,
                            roe, roce, debt_to_equity, dividend_yield, cwip_cr, fixed_assets_cr,
                            opm_pct, rev_yoy_pct, pat_yoy_pct, rev_qoq_pct, pat_qoq_pct,
                            ebitda_yoy_pct, ebitda_qoq_pct, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(symbol) DO UPDATE SET
                            market_cap_cr = COALESCE(excluded.market_cap_cr, fundamentals.market_cap_cr),
                            pe_ratio = COALESCE(excluded.pe_ratio, fundamentals.pe_ratio),
                            ttm_pe = COALESCE(excluded.ttm_pe, fundamentals.ttm_pe),
                            pb_ratio = COALESCE(excluded.pb_ratio, fundamentals.pb_ratio),
                            ev_ebitda = COALESCE(excluded.ev_ebitda, fundamentals.ev_ebitda),
                            roe = COALESCE(excluded.roe, fundamentals.roe),
                            roce = COALESCE(excluded.roce, fundamentals.roce),
                            debt_to_equity = COALESCE(excluded.debt_to_equity, fundamentals.debt_to_equity),
                            dividend_yield = COALESCE(excluded.dividend_yield, fundamentals.dividend_yield),
                            cwip_cr = COALESCE(excluded.cwip_cr, fundamentals.cwip_cr),
                            fixed_assets_cr = COALESCE(excluded.fixed_assets_cr, fundamentals.fixed_assets_cr),
                            opm_pct = COALESCE(excluded.opm_pct, fundamentals.opm_pct),
                            rev_yoy_pct = COALESCE(excluded.rev_yoy_pct, fundamentals.rev_yoy_pct),
                            pat_yoy_pct = COALESCE(excluded.pat_yoy_pct, fundamentals.pat_yoy_pct),
                            rev_qoq_pct = COALESCE(excluded.rev_qoq_pct, fundamentals.rev_qoq_pct),
                            pat_qoq_pct = COALESCE(excluded.pat_qoq_pct, fundamentals.pat_qoq_pct),
                            ebitda_yoy_pct = COALESCE(excluded.ebitda_yoy_pct, fundamentals.ebitda_yoy_pct),
                            ebitda_qoq_pct = COALESCE(excluded.ebitda_qoq_pct, fundamentals.ebitda_qoq_pct),
                            updated_at = excluded.updated_at
                    """, (
                        clean_s, fd.get("mcapCr"), fd.get("pe"), fd.get("ttmPe"), fd.get("pb"),
                        fd.get("evEbitda"), fd.get("roe"), fd.get("roce"), fd.get("de"),
                        fd.get("divYield"), fd.get("cwipCr"), fd.get("fixedAssetsCr"),
                        fd.get("opmPct"), fd.get("revYoY"), fd.get("patYoY"),
                        fd.get("revQoQ"), fd.get("patQoQ"), fd.get("ebitdaYoY"), fd.get("ebitdaQoQ"),
                        now_iso,
                    ))
                    # Also backfill sector/industry on symbols table if currently missing
                    if fd.get("sector"):
                        cur.execute("""
                            UPDATE symbols SET
                                sector = CASE WHEN sector IS NULL OR sector IN ('', 'General', 'Unclassified') THEN ? ELSE sector END,
                                industry = CASE WHEN industry IS NULL OR industry = '' THEN ? ELSE industry END
                            WHERE symbol = ?
                        """, (fd.get("sector"), fd.get("industry") or "", clean_s))
                conn.commit()
        except Exception as e:
            logger.debug(f"Persisting live fundamentals failed: {e}")

    return out


def _classify_weinstein_stage(daily_series) -> Optional[Dict[str, Any]]:
    """
    Computes authentic Stan Weinstein 4-Stage Technical Analysis on a daily price/index Series:
      - Resamples daily closes to weekly closes (W-FRI)
      - Computes 30-Week Moving Average (MA30W; adapts down to 20W/10W for shorter histories)
      - Evaluates price distance vs MA30W, 4-week MA30W slope, 52W range position, and consecutive weeks in stage
      - Classifies:
          Stage 1 (Basing): Flat/bottoming MA30W in lower range, or early cross above flattening MA30W
          Stage 2 (Advancing): Price > rising MA30W (Early Breakout / Strong Uptrend / Extended)
          Stage 3 (Topping): Flattening MA30W in upper range, or price slipping below still-rising/flat MA30W
          Stage 4 (Declining): Price < declining MA30W (Breakdown / Downtrend)
    """
    try:
        import pandas as pd
        s = daily_series.dropna()
        if len(s) < 25:
            return None

        s_dt = s.copy()
        s_dt.index = pd.to_datetime(s_dt.index, errors="coerce")
        s_dt = s_dt[s_dt.index.notna()].sort_index()
        if len(s_dt) < 25:
            return None

        weekly = s_dt.resample("W-FRI").last().dropna()
        if len(weekly) < 8:
            return None

        ma_window = 30 if len(weekly) >= 34 else (20 if len(weekly) >= 24 else max(6, len(weekly) // 2))
        ma_series = weekly.rolling(window=ma_window, min_periods=max(5, ma_window // 2)).mean().dropna()
        if len(ma_series) < 3:
            return None

        def _stage_at(idx_pos: int) -> int:
            price = float(weekly.iloc[idx_pos])
            dt_key = weekly.index[idx_pos]
            if dt_key not in ma_series.index:
                return 1
            ma_pos = ma_series.index.get_loc(dt_key)
            ma_now = float(ma_series.iloc[ma_pos])
            lookback = min(4, ma_pos)
            ma_prev = float(ma_series.iloc[ma_pos - lookback]) if lookback > 0 else ma_now
            slope = ((ma_now - ma_prev) / ma_prev * 100.0) if ma_prev > 0 else 0.0
            dist = ((price - ma_now) / ma_now * 100.0) if ma_now > 0 else 0.0

            w_slice = weekly.iloc[max(0, idx_pos - 51):idx_pos + 1]
            hi = float(w_slice.max())
            lo = float(w_slice.min())
            pos_52w = ((price - lo) / (hi - lo) * 100.0) if hi > lo else 50.0

            if price >= ma_now and (slope > 0.20 or (dist > 3.0 and slope >= -0.10)):
                return 2
            if price < ma_now and (slope < -0.20 or (dist < -3.0 and slope <= 0.10)):
                return 4
            if price < ma_now and slope >= -0.20:
                return 3 if pos_52w >= 45.0 else 1
            # price >= ma_now with flattening or gently declining MA
            return 3 if (pos_52w >= 65.0 and slope <= 0.20) else 1

        last_idx = len(weekly) - 1
        stage = _stage_at(last_idx)

        latest_price = float(weekly.iloc[-1])
        ma_now = float(ma_series.iloc[-1])
        slope_lb = min(4, len(ma_series) - 1)
        ma_prev = float(ma_series.iloc[-(slope_lb + 1)]) if slope_lb > 0 else ma_now
        slope_4w = round(((ma_now - ma_prev) / ma_prev * 100.0), 2) if ma_prev > 0 else 0.0
        dist_pct = round(((latest_price - ma_now) / ma_now * 100.0), 2) if ma_now > 0 else 0.0

        w52 = weekly.iloc[-52:]
        hi52 = float(w52.max())
        lo52 = float(w52.min())
        pos_52w = round(((latest_price - lo52) / (hi52 - lo52) * 100.0), 1) if hi52 > lo52 else 50.0

        # Count consecutive trailing weeks in the current stage
        weeks_in_stage = 1
        for k in range(last_idx - 1, max(-1, last_idx - 52), -1):
            if _stage_at(k) == stage:
                weeks_in_stage += 1
            else:
                break

        stage_meta = {
            1: ("S1", "Basing", "Accumulation" if dist_pct < 0 else "Stage 1B Breakout Watch"),
            2: ("S2", "Advancing", "Early Breakout" if dist_pct <= 6.0 else ("Extended Uptrend" if dist_pct >= 20.0 else "Confirmed Uptrend")),
            3: ("S3", "Topping", "Distribution" if dist_pct >= -2.0 else "Late Topping"),
            4: ("S4", "Declining", "Early Breakdown" if dist_pct >= -6.0 else "Confirmed Downtrend"),
        }
        code, name, sub_stage = stage_meta[stage]

        return {
            "stage": stage,
            "code": code,
            "name": name,
            "label": f"Stage {stage} · {name}",
            "subStage": sub_stage,
            "maWindowWeeks": ma_window,
            "ma30w": round(ma_now, 2),
            "distFromMa30wPct": dist_pct,
            "ma30wSlope4wPct": slope_4w,
            "pos52wPct": pos_52w,
            "weeksInStage": weeks_in_stage,
        }
    except Exception:
        return None


def compute_aligned_watchlist_series(
    symbols: List[str],
    weights_map: Optional[Dict[str, float]] = None,
    base_level: float = 1000.0,
) -> Dict[str, Any]:
    """
    Computes an aligned, daily-rebalanced return series from adjusted daily_bars in market_cache.db.
    Returns index_value, day_change, day_pct, week_pct, month_pct, six_month_pct, year_pct,
    sparklines (1m/3m/6m/12m), Stan Weinstein stage_analysis (index + constituent breakdown),
    methodology, and as_of date. Never fabricates synthetic curves.
    """
    clean_syms = sorted({
        str(s).replace(".NS", "").replace(".BO", "").strip().upper()
        for s in (symbols or []) if s
    })
    if not clean_syms:
        return {}

    try:
        import pandas as pd
        import market_data_engine
        cutoff = (datetime.now() - timedelta(days=460)).strftime("%Y-%m-%d")
        placeholders = ",".join("?" for _ in clean_syms)
        with market_data_engine.get_db_connection() as conn:
            df = pd.read_sql_query(
                f"SELECT symbol, bar_date, close FROM daily_bars "
                f"WHERE symbol IN ({placeholders}) AND bar_date >= ? AND close > 0 "
                f"ORDER BY bar_date ASC",
                conn,
                params=[*clean_syms, cutoff],
            )
        if df.empty:
            return {}

        piv = df.pivot_table(index="bar_date", columns="symbol", values="close", aggfunc="last").sort_index()
        if len(piv) < 2:
            return {}

        piv = piv.ffill(limit=3)
        rets = piv.pct_change().iloc[1:]
        if rets.empty:
            return {}

        # Daily-rebalanced portfolio/watchlist return across constituents with valid returns on each day
        daily_port_rets = []
        dates = list(rets.index)
        for dt in dates:
            row = rets.loc[dt].dropna()
            if row.empty:
                daily_port_rets.append(0.0)
                continue
            if weights_map:
                raw_w = {sym: max(0.0, float(weights_map.get(sym, 0.0))) for sym in row.index}
                w_sum = sum(raw_w.values())
                if w_sum > 0:
                    r_t = sum(float(row[sym]) * (raw_w[sym] / w_sum) for sym in row.index)
                else:
                    r_t = float(row.mean())
            else:
                r_t = float(row.mean())
            daily_port_rets.append(r_t)

        levels = [base_level]
        for r_t in daily_port_rets:
            levels.append(levels[-1] * (1.0 + r_t))
        # levels[0] is day 0 (piv.index[0]), levels[1:] correspond to dates
        series = pd.Series(levels[1:], index=dates)
        if len(series) < 2:
            return {}

        latest_val = float(series.iloc[-1])
        prev_val = float(series.iloc[-2])
        day_change = round(latest_val - prev_val, 2)
        day_pct = round(((latest_val / prev_val) - 1.0) * 100.0, 2) if prev_val > 0 else None

        def _period_ret(n_bars: int) -> Optional[float]:
            if len(series) > n_bars:
                ref = float(series.iloc[-(n_bars + 1)])
                return round(((latest_val / ref) - 1.0) * 100.0, 2) if ref > 0 else None
            elif len(series) >= 2:
                ref = float(series.iloc[0])
                return round(((latest_val / ref) - 1.0) * 100.0, 2) if ref > 0 else None
            return None

        sparklines: Dict[str, List[float]] = {}
        for label, n_bars in [("1m", 21), ("3m", 63), ("6m", 126), ("12m", 252)]:
            sub = series.iloc[-n_bars:] if len(series) >= n_bars else series
            if len(sub) >= 2 and float(sub.iloc[0]) > 0:
                norm = [round((float(v) / float(sub.iloc[0])) * 100.0, 2) for v in sub.values]
                if len(norm) > 15:
                    step = (len(norm) - 1) / 14.0
                    norm = [norm[int(round(i * step))] for i in range(15)]
                sparklines[label] = norm
            else:
                sparklines[label] = []

        # Stan Weinstein Stage Analysis on the composite index AND per-constituent distribution
        stage_analysis = _classify_weinstein_stage(series)
        c_counts = {1: 0, 2: 0, 3: 0, 4: 0}
        c_total = 0
        for col_sym in piv.columns:
            st = _classify_weinstein_stage(piv[col_sym])
            if st and st.get("stage") in c_counts:
                c_counts[st["stage"]] += 1
                c_total += 1
        if stage_analysis is not None:
            stage_analysis["constituentStages"] = {
                "stage1": c_counts[1],
                "stage2": c_counts[2],
                "stage3": c_counts[3],
                "stage4": c_counts[4],
                "total": c_total,
                "pctStage2": round((c_counts[2] / c_total) * 100.0, 1) if c_total > 0 else 0.0,
            }

        return {
            "index_value": round(latest_val, 2),
            "day_change": day_change,
            "day_pct": day_pct,
            "week_pct": _period_ret(5),
            "month_pct": _period_ret(21),
            "six_month_pct": _period_ret(126),
            "year_pct": _period_ret(245),
            "sparklines": sparklines,
            "stage_analysis": stage_analysis,
            "as_of": str(dates[-1]),
            "methodology": "mcap_weighted_daily_rebalanced" if weights_map else "equal_weight_daily_rebalanced",
            "aligned_days": len(series),
        }
    except Exception as e:
        logger.debug(f"Aligned watchlist series fallback failed: {e}")
        return {}


def compute_watchlist_index(
    wl: Dict[str, Any],
    quotes: List[Dict[str, Any]],
    weights_override: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """
    Computes a synthetic, weighted index, composite fundamentals, and Weinstein Stage Analysis
    for a watchlist or portfolio.
    """
    valid_quotes = [q for q in quotes if q.get("cmp") and q["cmp"] > 0]
    sym_count = len(wl.get("symbols", []))
    if not valid_quotes:
        return {
            "id": wl.get("id"),
            "name": wl.get("name"),
            "category": wl.get("category", "Custom"),
            "description": wl.get("description", ""),
            "symbolCount": sym_count,
            "indexValue": None,
            "dayChange": None,
            "dayPct": None,
            "weekPct": None,
            "monthPct": None,
            "sixMonthPct": None,
            "yearPct": None,
            "stageAnalysis": None,
            "sparkline": [],
            "advances": 0,
            "declines": 0,
            "unchanged": 0,
            "pe": None,
            "pb": None,
            "evEbitda": None,
            "de": None,
            "roe": None,
            "totalMcapCr": None,
            "totalMcapLakhCr": None,
            "topGainer": None,
            "topLoser": None,
            "freshness": "unavailable"
        }

    total_mcap = sum(q.get("mcapCr") or 0.0 for q in valid_quotes)
    is_custom_list = str(wl.get("category", "Custom")).lower() == "custom"
    if weights_override:
        weights_map = weights_override
    else:
        weights_map = (
            None if (is_custom_list or total_mcap <= 0)
            else {
                (q.get("cleanSymbol") or q.get("symbol", "")).replace(".NS", "").replace(".BO", "").strip().upper(): float(q.get("mcapCr") or 0.0)
                for q in valid_quotes
            }
        )

    aligned = compute_aligned_watchlist_series(
        [q.get("cleanSymbol") or q.get("symbol") for q in valid_quotes],
        weights_map=weights_map,
        base_level=1000.0,
    )

    # 1. Day / Week / Month Change % (prefer aligned daily-close series; fallback to quote-level)
    if total_mcap > 0 and not is_custom_list:
        q_day_pct = sum(q.get("dayPct", 0.0) * ((q.get("mcapCr") or 0.0) / total_mcap) for q in valid_quotes)
    else:
        q_day_pct = sum(q.get("dayPct", 0.0) for q in valid_quotes) / len(valid_quotes)
    q_day_pct = round(q_day_pct, 2)

    week_quotes = [q for q in valid_quotes if q.get("weekPct") is not None]
    if week_quotes:
        w_mcap = sum(q.get("mcapCr") or 1.0 for q in week_quotes) if not is_custom_list else len(week_quotes)
        q_week_pct = round(sum(q["weekPct"] * (((q.get("mcapCr") or 1.0) if not is_custom_list else 1.0) / w_mcap) for q in week_quotes), 2)
    else:
        q_week_pct = None

    month_quotes = [q for q in valid_quotes if q.get("monthPct") is not None]
    if month_quotes:
        m_mcap = sum(q.get("mcapCr") or 1.0 for q in month_quotes) if not is_custom_list else len(month_quotes)
        q_month_pct = round(sum(q["monthPct"] * (((q.get("mcapCr") or 1.0) if not is_custom_list else 1.0) / m_mcap) for q in month_quotes), 2)
    else:
        q_month_pct = None

    day_pct = aligned.get("day_pct") if aligned.get("day_pct") is not None else q_day_pct
    week_pct = aligned.get("week_pct") if aligned.get("week_pct") is not None else q_week_pct
    month_pct = aligned.get("month_pct") if aligned.get("month_pct") is not None else q_month_pct
    index_val = aligned.get("index_value")
    day_change = aligned.get("day_change")
    if index_val is None:
        index_val = round(1000.0 * (1.0 + ((month_pct if month_pct is not None else day_pct) / 100.0)), 2)
        prev_idx = index_val / (1.0 + (day_pct / 100.0)) if day_pct != -100.0 else index_val
        day_change = round(index_val - prev_idx, 2)

    # 5. Breadth
    advances = sum(1 for q in valid_quotes if q.get("dayPct", 0.0) > 0.05)
    declines = sum(1 for q in valid_quotes if q.get("dayPct", 0.0) < -0.05)
    unchanged = len(valid_quotes) - advances - declines

    # 6. Aggregate Valuation Multiples
    # Harmonic mean for P/E
    pe_quotes = [q for q in valid_quotes if q.get("pe") and q["pe"] > 0]
    if pe_quotes:
        sum_mcap = sum(q.get("mcapCr") or 1.0 for q in pe_quotes)
        sum_inv = sum((q.get("mcapCr") or 1.0) / q["pe"] for q in pe_quotes)
        agg_pe = round(sum_mcap / sum_inv, 2) if sum_inv > 0 else None
    else:
        # Fallback to simple median if harmonic failed
        pe_vals = [q["pe"] for q in valid_quotes if q.get("pe") and q["pe"] > 0]
        agg_pe = round(float(np.median(pe_vals)), 2) if pe_vals else None

    # Harmonic mean for P/B
    pb_quotes = [q for q in valid_quotes if q.get("pb") and q["pb"] > 0]
    if pb_quotes:
        sum_mcap = sum(q.get("mcapCr") or 1.0 for q in pb_quotes)
        sum_inv = sum((q.get("mcapCr") or 1.0) / q["pb"] for q in pb_quotes)
        agg_pb = round(sum_mcap / sum_inv, 2) if sum_inv > 0 else None
    else:
        pb_vals = [q["pb"] for q in valid_quotes if q.get("pb") and q["pb"] > 0]
        agg_pb = round(float(np.median(pb_vals)), 2) if pb_vals else None

    # Weighted EV/EBITDA
    ev_quotes = [q for q in valid_quotes if q.get("evEbitda") and 0 < q["evEbitda"] < 150]
    if ev_quotes:
        sum_mcap = sum(q.get("mcapCr") or 1.0 for q in ev_quotes)
        agg_ev = round(sum(q["evEbitda"] * ((q.get("mcapCr") or 1.0) / sum_mcap) for q in ev_quotes), 2)
    else:
        ev_vals = [q["evEbitda"] for q in valid_quotes if q.get("evEbitda") and 0 < q["evEbitda"] < 150]
        agg_ev = round(float(np.median(ev_vals)), 2) if ev_vals else None

    # Weighted D/E
    de_quotes = [q for q in valid_quotes if q.get("de") is not None and q["de"] >= 0]
    if de_quotes:
        sum_mcap = sum(q.get("mcapCr") or 1.0 for q in de_quotes)
        agg_de = round(sum(q["de"] * ((q.get("mcapCr") or 1.0) / sum_mcap) for q in de_quotes), 2)
    else:
        de_vals = [q["de"] for q in valid_quotes if q.get("de") is not None and q["de"] >= 0]
        agg_de = round(float(np.median(de_vals)), 2) if de_vals else None

    # Weighted ROE
    roe_quotes = [q for q in valid_quotes if q.get("roe") is not None]
    if roe_quotes:
        sum_mcap = sum(q.get("mcapCr") or 1.0 for q in roe_quotes)
        agg_roe = round(sum(q["roe"] * ((q.get("mcapCr") or 1.0) / sum_mcap) for q in roe_quotes), 2)
    else:
        roe_vals = [q["roe"] for q in valid_quotes if q.get("roe") is not None]
        agg_roe = round(float(np.median(roe_vals)), 2) if roe_vals else None

    # 7. Multi-Period Sparklines Calculation (Aligned daily closes first, quote sparklines fallback; never synthetic)
    idx_sparklines = aligned.get("sparklines") or {"1m": [], "3m": [], "6m": [], "12m": []}
    for p in ["1m", "3m", "6m", "12m"]:
        if idx_sparklines.get(p) and len(idx_sparklines[p]) >= 2:
            continue
        p_series = []
        for q in valid_quotes:
            q_sp = (q.get("sparklines") or {}).get(p)
            if q_sp and len(q_sp) >= 2:
                base_pt = float(q_sp[0]) if float(q_sp[0]) > 0 else 1.0
                norm_pts = [(float(val) / base_pt) * 100.0 for val in q_sp]
                p_series.append(norm_pts)
        if p_series:
            min_l = min(len(s) for s in p_series)
            idx_sparklines[p] = [round(sum(s[i] for s in p_series) / len(p_series), 2) for i in range(min_l)]
        else:
            idx_sparklines[p] = []

    sparkline = idx_sparklines.get("1m") or []

    # 8. Top Gainer & Loser
    sorted_by_pct = sorted(valid_quotes, key=lambda x: x.get("dayPct", 0.0), reverse=True)
    top_gainer = {
        "symbol": sorted_by_pct[0]["cleanSymbol"],
        "name": sorted_by_pct[0]["name"],
        "dayPct": sorted_by_pct[0]["dayPct"],
        "cmp": sorted_by_pct[0]["cmp"]
    } if sorted_by_pct else None

    top_loser = {
        "symbol": sorted_by_pct[-1]["cleanSymbol"],
        "name": sorted_by_pct[-1]["name"],
        "dayPct": sorted_by_pct[-1]["dayPct"],
        "cmp": sorted_by_pct[-1]["cmp"]
    } if sorted_by_pct and len(sorted_by_pct) > 1 else None

    total_lakh_cr = round(total_mcap / 100000.0, 2) if total_mcap else None

    # Harmonic mean for TTM P/E + Median P/E
    ttm_pe_quotes = [q for q in valid_quotes if q.get("ttmPe") and q["ttmPe"] > 0]
    if ttm_pe_quotes:
        sum_mcap_t = sum(q.get("mcapCr") or 1.0 for q in ttm_pe_quotes)
        sum_inv_t = sum((q.get("mcapCr") or 1.0) / q["ttmPe"] for q in ttm_pe_quotes)
        agg_ttm_pe = round(sum_mcap_t / sum_inv_t, 2) if sum_inv_t > 0 else None
    else:
        agg_ttm_pe = agg_pe
    pe_list_all = [q["pe"] for q in valid_quotes if q.get("pe") and q["pe"] > 0]
    median_pe = round(float(np.median(pe_list_all)), 2) if pe_list_all else agg_pe

    # Weighted ROCE
    roce_quotes = [q for q in valid_quotes if q.get("roce") is not None]
    if roce_quotes:
        sum_mcap_r = sum(q.get("mcapCr") or 1.0 for q in roce_quotes)
        agg_roce = round(sum(q["roce"] * ((q.get("mcapCr") or 1.0) / sum_mcap_r) for q in roce_quotes), 2)
    else:
        agg_roce = None

    # Index-Level Growth Matrix (QoQ & YoY Revenue, EBITDA, PAT, OPM) + CWIP Capex Intelligence
    def _avg_field(field_name: str) -> Optional[float]:
        vals = [float(q[field_name]) for q in valid_quotes if q.get(field_name) is not None]
        if not vals:
            return None
        return round(float(np.median(vals) if len(vals) >= 5 else np.mean(vals)), 1)

    avg_rev_yoy = _avg_field("revYoY")
    avg_pat_yoy = _avg_field("patYoY")
    avg_ebitda_yoy = _avg_field("ebitdaYoY")
    avg_rev_qoq = _avg_field("revQoQ")
    avg_pat_qoq = _avg_field("patQoQ")
    avg_ebitda_qoq = _avg_field("ebitdaQoQ")
    avg_opm_pct = _avg_field("opmPct")

    cwip_vals = [float(q["cwipCr"]) for q in valid_quotes if q.get("cwipCr") is not None and float(q["cwipCr"]) > 0]
    fa_vals = [float(q["fixedAssetsCr"]) for q in valid_quotes if q.get("fixedAssetsCr") is not None and float(q["fixedAssetsCr"]) > 0]
    total_cwip_cr = round(sum(cwip_vals), 1) if cwip_vals else 0.0
    total_fa_cr = round(sum(fa_vals), 1) if fa_vals else 0.0
    cwip_to_fa_pct = round((total_cwip_cr / total_fa_cr) * 100.0, 1) if total_fa_cr > 0 else None

    # Technical Breadth (% > 20 / 50 / 200 EMA & Avg RSI) from terminal.db.technical_snapshot
    pct_above_20, pct_above_50, pct_above_200, avg_rsi14 = None, None, None, None
    try:
        import db as _db
        c_syms = list({(q.get("cleanSymbol") or q.get("symbol", "")).replace(".NS", "").replace(".BO", "").strip().upper() for q in valid_quotes})
        if c_syms:
            ph = ",".join("?" for _ in c_syms)
            with _db.get_db_connection() as conn:
                trows = conn.execute(
                    f"SELECT above_20d_ema, above_50d_ema, above_40w_ema, rsi_14 FROM technical_snapshot WHERE symbol IN ({ph})",
                    c_syms,
                ).fetchall()
                if trows:
                    n_t = len(trows)
                    pct_above_20 = round(sum(1 for r in trows if r["above_20d_ema"]) / n_t * 100.0, 1)
                    pct_above_50 = round(sum(1 for r in trows if r["above_50d_ema"]) / n_t * 100.0, 1)
                    pct_above_200 = round(sum(1 for r in trows if r["above_40w_ema"]) / n_t * 100.0, 1)
                    rsis = [float(r["rsi_14"]) for r in trows if r["rsi_14"] is not None]
                    avg_rsi14 = round(sum(rsis) / len(rsis), 1) if rsis else None
    except Exception:
        pass

    return {
        "id": wl.get("id"),
        "name": wl.get("name"),
        "category": wl.get("category", "Custom"),
        "description": wl.get("description", ""),
        "symbolCount": sym_count,
        "indexValue": index_val,
        "dayChange": day_change,
        "dayPct": day_pct,
        "weekPct": week_pct,
        "monthPct": month_pct,
        "sixMonthPct": aligned.get("six_month_pct"),
        "yearPct": aligned.get("year_pct"),
        "stageAnalysis": aligned.get("stage_analysis"),
        "indexMethodology": aligned.get("methodology") or ("equal_weight_quote_proxy" if is_custom_list else "mcap_weighted_quote_proxy"),
        "asOf": aligned.get("as_of"),
        "sparklines": idx_sparklines,
        "sparkline": sparkline,
        "advances": advances,
        "declines": declines,
        "unchanged": unchanged,
        "breadth": {
            "advances": advances,
            "declines": declines,
            "unchanged": unchanged,
            "pctAbove20Ema": pct_above_20,
            "pctAbove50Ema": pct_above_50,
            "pctAbove200Ema": pct_above_200,
            "avgRsi14": avg_rsi14,
        },
        "pe": agg_pe,
        "harmonicPe": agg_pe,
        "ttmPe": agg_ttm_pe,
        "harmonicTtmPe": agg_ttm_pe,
        "medianPe": median_pe,
        "pb": agg_pb,
        "harmonicPb": agg_pb,
        "evEbitda": agg_ev,
        "weightedEvEbitda": agg_ev,
        "de": agg_de,
        "weightedDe": agg_de,
        "roe": agg_roe,
        "weightedRoe": agg_roe,
        "roce": agg_roce,
        "weightedRoce": agg_roce,
        "avgRevYoY": avg_rev_yoy,
        "avgPatYoY": avg_pat_yoy,
        "avgEbitdaYoY": avg_ebitda_yoy,
        "avgRevQoQ": avg_rev_qoq,
        "avgPatQoQ": avg_pat_qoq,
        "avgEbitdaQoQ": avg_ebitda_qoq,
        "avgOpmPct": avg_opm_pct,
        "totalCwipCr": total_cwip_cr,
        "totalFixedAssetsCr": total_fa_cr,
        "cwipToFixedAssetsPct": cwip_to_fa_pct,
        "activeCapexCount": len(cwip_vals),
        "totalMcapCr": round(total_mcap, 2) if total_mcap else None,
        "totalMcapLakhCr": total_lakh_cr,
        "topGainer": top_gainer,
        "topLoser": top_loser,
        "ratiosCoverage": {
            "pe": {"value": agg_pe, "covered": len(pe_quotes), "total": len(valid_quotes)},
            "ttmPe": {"value": agg_ttm_pe, "covered": len(ttm_pe_quotes), "total": len(valid_quotes)},
            "pb": {"value": agg_pb, "covered": len(pb_quotes), "total": len(valid_quotes)},
            "evEbitda": {"value": agg_ev, "covered": len(ev_quotes), "total": len(valid_quotes)},
            "de": {"value": agg_de, "covered": len(de_quotes), "total": len(valid_quotes)},
            "roe": {"value": agg_roe, "covered": len(roe_quotes), "total": len(valid_quotes)},
            "roce": {"value": agg_roce, "covered": len(roce_quotes), "total": len(valid_quotes)},
        }
    }


def reorder_watchlists(order_ids: List[str]) -> bool:
    """
    Reorders the watchlists so that the order of IDs matches order_ids.
    Any watchlists not mentioned in order_ids are placed at the end.
    """
    try:
        lists = load_watchlists()
        id_to_wl = {w.get("id"): w for w in lists}
        new_lists = []
        for oid in order_ids:
            if oid in id_to_wl:
                new_lists.append(id_to_wl.pop(oid))
        for remaining in id_to_wl.values():
            new_lists.append(remaining)
        save_watchlists(new_lists)
        _WATCHLISTS_COMPARISON_CACHE["time"] = 0  # invalidate comparison cache
        return True
    except Exception as e:
        logger.error(f"Error reordering watchlists: {e}")
        return False


def get_all_watchlists_comparison(force_refresh: bool = False) -> Dict[str, Any]:
    """
    Computes comparative metrics, indexes, and sparklines across all saved watchlists.
    """
    now = datetime.now().timestamp()
    if not force_refresh and _WATCHLISTS_COMPARISON_CACHE.get("data") and (now - _WATCHLISTS_COMPARISON_CACHE.get("time", 0)) < 30:
        return _WATCHLISTS_COMPARISON_CACHE["data"]

    lists = load_watchlists()
    all_syms = list({s for wl in lists for s in wl.get("symbols", [])})
    quotes_raw = fetch_watchlist_quotes(all_syms, force_refresh=force_refresh)
    quotes_map = {q.get("cleanSymbol", q.get("symbol")): q for q in quotes_raw}
    for q in quotes_raw:
        if q.get("symbol"): quotes_map[q["symbol"]] = q

    comparison = []
    total_adv = 0
    total_dec = 0
    total_unc = 0
    total_mcap_all = 0.0

    for wl in lists:
        symbols = wl.get("symbols", [])
        quotes = [quotes_map[s] for s in symbols if s in quotes_map]
        idx = compute_watchlist_index(wl, quotes)
        comparison.append(idx)
        total_adv += idx.get("advances", 0)
        total_dec += idx.get("declines", 0)
        total_unc += idx.get("unchanged", 0)
        if idx.get("totalMcapCr"):
            total_mcap_all += idx["totalMcapCr"]

    valid_wl_quotes = [q for q in quotes_raw if q.get("cmp") and q.get("dayPct") is not None]
    wl_top_gainers = sorted([q for q in valid_wl_quotes if q["dayPct"] > 0], key=lambda x: x["dayPct"], reverse=True)[:8]
    wl_top_losers = sorted([q for q in valid_wl_quotes if q["dayPct"] < 0], key=lambda x: x["dayPct"])[:8]

    result = {
        "watchlists": comparison,
        "topGainers": wl_top_gainers,
        "topLosers": wl_top_losers,
        "marketBreadth": {
            "advances": total_adv,
            "declines": total_dec,
            "unchanged": total_unc,
            "totalTracked": total_adv + total_dec + total_unc,
            "ratio": round(total_adv / max(total_dec, 1), 2)
        },
        "totalMcapLakhCr": round(total_mcap_all / 100000.0, 2) if total_mcap_all else 0.0,
        "updatedAt": datetime.now().strftime("%H:%M:%S")
    }
    _WATCHLISTS_COMPARISON_CACHE["data"] = result
    _WATCHLISTS_COMPARISON_CACHE["time"] = now
    return result


# ==========================================
# BULK ADD & CSV / PDF STOCK EXTRACTION
# ==========================================

def _load_symbol_lookup_index() -> Dict[str, Any]:
    """Builds fast lookup maps (symbol, isin, normalized company name) from terminal.db.symbols."""
    sym_map: Dict[str, Dict[str, str]] = {}
    isin_map: Dict[str, Dict[str, str]] = {}
    name_map: Dict[str, Dict[str, str]] = {}
    try:
        import db as _db
        with _db.get_db_connection() as conn:
            rows = conn.execute(
                "SELECT symbol, isin, company_name, sector FROM symbols WHERE is_active = 1"
            ).fetchall()
            for r in rows:
                s = str(r["symbol"]).strip().upper()
                if not s:
                    continue
                rec = {
                    "symbol": f"{s}.NS",
                    "cleanSymbol": s,
                    "name": str(r["company_name"] or s).strip(),
                    "sector": str(r["sector"] or "Unclassified").strip(),
                }
                sym_map[s] = rec
                isin = str(r["isin"] or "").strip().upper()
                if isin:
                    isin_map[isin] = rec
                cname_norm = re.sub(r"\b(limited|ltd|india|industries|enterprises|corp|corporation|inc|co)\b", "", rec["name"].lower())
                cname_norm = re.sub(r"[^a-z0-9]+", " ", cname_norm).strip()
                if len(cname_norm) >= 4:
                    name_map[cname_norm] = rec
    except Exception as e:
        logger.debug(f"Symbol lookup index load error: {e}")
    return {"sym": sym_map, "isin": isin_map, "name": name_map}


_COMMON_STOPWORDS = {
    "SYMBOL", "TICKER", "STOCK", "SCRIP", "NAME", "COMPANY", "ISIN", "QTY", "QUANTITY",
    "PRICE", "VALUE", "TOTAL", "BUY", "SELL", "DATE", "NSE", "BSE", "EQ", "LTD", "LIMITED",
    "INDIA", "HOLDINGS", "PORTFOLIO", "WATCHLIST", "SECTOR", "INDUSTRY", "MARKET", "CAP",
    "SHARES", "AVG", "CMP", "LTP", "PNL", "GAIN", "LOSS", "RETURN", "RATIO", "NET", "TAX",
    "THE", "AND", "FOR", "FROM", "WITH", "THIS", "THAT", "REPORT", "STATEMENT", "SUMMARY",
    "EQUITY", "EQUITIES", "FUND", "FUNDS", "ACCOUNT", "CLIENT", "ORDER", "TRADE", "STATUS",
    "OPEN", "HIGH", "LOW", "CLOSE", "VOLUME", "CHANGE", "AMOUNT", "INR", "RS", "CR", "LAKH",
    "PAGE", "OF", "AS", "ON", "AT", "IN", "TO", "BY", "OR", "BE", "NO", "SL", "SR",
}


def resolve_bulk_tokens(tokens: List[str]) -> Dict[str, Any]:
    """Resolves a list of raw stock symbols, ISINs, or company names against NSE symbols master."""
    idx = _load_symbol_lookup_index()
    sym_map = idx["sym"]
    isin_map = idx["isin"]
    name_map = idx["name"]

    matched: List[Dict[str, str]] = []
    seen_clean: set = set()
    unmatched: List[str] = []

    for raw_tok in tokens:
        tok = str(raw_tok or "").strip()
        if not tok:
            continue
        upper = tok.upper().replace("NSE:", "").replace("BSE:", "").strip()
        clean = re.sub(r"\.(NS|BO)$", "", upper)

        # 1. Exact ISIN match
        if upper in isin_map:
            rec = isin_map[upper]
            if rec["cleanSymbol"] not in seen_clean:
                seen_clean.add(rec["cleanSymbol"])
                matched.append({**rec, "matchType": "ISIN"})
            continue

        # 2. Exact symbol match
        if clean in sym_map:
            rec = sym_map[clean]
            if rec["cleanSymbol"] not in seen_clean:
                seen_clean.add(rec["cleanSymbol"])
                matched.append({**rec, "matchType": "Symbol"})
            continue

        # 3. Company name match (normalized exact or prefix)
        norm_q = re.sub(r"\b(limited|ltd|india|industries|enterprises|corp|corporation|inc|co)\b", "", tok.lower())
        norm_q = re.sub(r"[^a-z0-9]+", " ", norm_q).strip()
        found_rec = None
        if len(norm_q) >= 4:
            if norm_q in name_map:
                found_rec = name_map[norm_q]
            else:
                for n_key, rec in name_map.items():
                    if n_key.startswith(norm_q) or (len(norm_q) >= 6 and norm_q in n_key):
                        found_rec = rec
                        break
        if found_rec:
            if found_rec["cleanSymbol"] not in seen_clean:
                seen_clean.add(found_rec["cleanSymbol"])
                matched.append({**found_rec, "matchType": "Company Name"})
            continue

        # 4. Accept valid-looking direct NSE/BSE ticker explicitly entered by user
        if re.fullmatch(r"[A-Z0-9&\-]{2,18}", clean) and clean not in _COMMON_STOPWORDS and not clean.isdigit():
            # Keep in unmatched list if not in master so user knows, unless explicitly adding via bulk paste
            unmatched.append(tok)
        else:
            unmatched.append(tok)

    return {"matched": matched, "unmatched": unmatched[:50]}


def bulk_add_symbols_to_watchlist(wl_id: str, symbols: Optional[List[str]] = None, raw_text: str = "") -> Dict[str, Any]:
    """
    Adds multiple stocks to a watchlist in a single call.
    Accepts either an explicit symbols list and/or raw comma/newline/semicolon/tab-separated text.
    """
    raw_items: List[str] = []
    if symbols:
        raw_items.extend([str(s).strip() for s in symbols if str(s).strip()])
    if raw_text:
        for chunk in re.split(r"[\n\r,;\t]+", raw_text):
            c = chunk.strip()
            if c:
                # If a single line has space-separated all-caps tickers like "RELIANCE TCS INFY", split them
                parts = c.split()
                if len(parts) > 1 and all(re.fullmatch(r"[A-Z0-9&\-\.]{2,20}", p.upper()) for p in parts) and all(p == p.upper() for p in parts):
                    raw_items.extend(parts)
                else:
                    raw_items.append(c)

    if not raw_items:
        return {"watchlist": None, "added": [], "skipped": [], "unmatched": [], "error": "No symbols provided"}

    resolved = resolve_bulk_tokens(raw_items)
    to_add_norms = [m["symbol"] for m in resolved["matched"]]

    # Also allow explicitly typed valid NSE ticker formats that might be brand-new listings not yet in master
    still_unmatched = []
    for u in resolved["unmatched"]:
        u_clean = re.sub(r"\.(NS|BO)$", "", u.upper().replace("NSE:", "").replace("BSE:", "").strip())
        if re.fullmatch(r"[A-Z][A-Z0-9&\-]{1,16}", u_clean) and u_clean not in _COMMON_STOPWORDS:
            to_add_norms.append(_normalize_sym(u_clean))
        else:
            still_unmatched.append(u)

    lists = load_watchlists()
    target_wl = None
    added: List[str] = []
    skipped: List[str] = []
    for w in lists:
        if w.get("id") == wl_id:
            existing = set(w.get("symbols", []))
            for norm in to_add_norms:
                if norm in existing:
                    skipped.append(norm)
                else:
                    w.setdefault("symbols", []).append(norm)
                    existing.add(norm)
                    added.append(norm)
            target_wl = w
            break

    if target_wl is None:
        return {"watchlist": None, "added": [], "skipped": [], "unmatched": still_unmatched, "error": "Watchlist not found"}

    if added:
        save_watchlists(lists)
        _WATCHLISTS_COMPARISON_CACHE["time"] = 0

    return {
        "watchlist": target_wl,
        "added": added,
        "skipped": skipped,
        "unmatched": still_unmatched,
    }


def extract_symbols_from_upload(filename: str, content_bytes: bytes) -> Dict[str, Any]:
    """
    Extracts NSE/BSE stock symbols from an uploaded CSV, TXT, or PDF file.
    Uses only Python stdlib (csv, io, re) + already-installed pdfplumber (zero extra heavy dependencies).
    """
    import csv as _csv
    import io as _io

    fname = (filename or "").lower().strip()
    idx = _load_symbol_lookup_index()
    sym_map = idx["sym"]
    isin_map = idx["isin"]
    name_map = idx["name"]

    candidates: List[str] = []
    source_type = "text"

    if fname.endswith(".pdf"):
        source_type = "pdf"
        try:
            import pdfplumber
            with pdfplumber.open(_io.BytesIO(content_bytes)) as pdf:
                for page in pdf.pages[:40]:
                    # 1. Extract structured tables first (broker holdings, Demat statements, screener exports)
                    try:
                        tables = page.extract_tables() or []
                        for tbl in tables:
                            for row in tbl:
                                for cell in (row or []):
                                    if cell:
                                        candidates.append(str(cell).strip())
                    except Exception:
                        pass
                    # 2. Extract raw page text for ISINs & tickers
                    txt = page.extract_text() or ""
                    for isin_m in re.findall(r"\bIN[A-Z0-9]{10}\b", txt):
                        candidates.append(isin_m)
                    for line in txt.splitlines():
                        line_s = line.strip()
                        if not line_s:
                            continue
                        # Uppercase token scan for exact NSE ticker matches
                        for tok in re.findall(r"\b[A-Z][A-Z0-9&\-]{2,16}\b", line_s):
                            if tok in sym_map and tok not in _COMMON_STOPWORDS:
                                candidates.append(tok)
                        candidates.append(line_s)
        except Exception as e:
            logger.error(f"PDF extraction error: {e}")
            return {"matched": [], "unmatched": [], "sourceType": "pdf", "error": f"Could not parse PDF: {e}"}

    elif fname.endswith(".csv"):
        source_type = "csv"
        try:
            text = content_bytes.decode("utf-8-sig", errors="replace")
            reader = _csv.reader(_io.StringIO(text))
            rows = list(reader)
            if rows:
                header = [str(c or "").strip().lower() for c in rows[0]]
                preferred_cols = [
                    i for i, h in enumerate(header)
                    if any(k in h for k in ("symbol", "ticker", "scrip", "stock", "isin", "instrument", "company", "security", "name"))
                ]
                start_row = 1 if preferred_cols else 0
                for row in rows[start_row:]:
                    cols = [row[i] for i in preferred_cols if i < len(row)] if preferred_cols else row
                    for cell in cols:
                        c = str(cell or "").strip()
                        if c:
                            candidates.append(c)
        except Exception as e:
            logger.error(f"CSV extraction error: {e}")
            return {"matched": [], "unmatched": [], "sourceType": "csv", "error": f"Could not parse CSV: {e}"}

    else:
        source_type = "text"
        text = content_bytes.decode("utf-8-sig", errors="replace")
        for chunk in re.split(r"[\n\r,;\t]+", text):
            c = chunk.strip()
            if c:
                candidates.append(c)

    # Match candidates against NSE symbols master (ISIN -> exact symbol -> company name)
    matched: List[Dict[str, str]] = []
    seen: set = set()
    unmatched: List[str] = []

    for raw in candidates:
        s = str(raw or "").strip()
        if not s or len(s) > 120:
            continue
        up = s.upper().replace("NSE:", "").replace("BSE:", "").strip()
        clean = re.sub(r"\.(NS|BO)$", "", up)

        if up in isin_map:
            rec = isin_map[up]
            if rec["cleanSymbol"] not in seen:
                seen.add(rec["cleanSymbol"])
                matched.append({**rec, "matchType": "ISIN"})
            continue

        if clean in sym_map and clean not in _COMMON_STOPWORDS:
            rec = sym_map[clean]
            if rec["cleanSymbol"] not in seen:
                seen.add(rec["cleanSymbol"])
                matched.append({**rec, "matchType": "Symbol"})
            continue

        # Company name matching for CSV cells or concise PDF table cells
        if len(s) <= 65:
            norm = re.sub(r"\b(limited|ltd|india|industries|enterprises|corp|corporation|inc|co)\b", "", s.lower())
            norm = re.sub(r"[^a-z0-9]+", " ", norm).strip()
            if len(norm) >= 5 and norm in name_map:
                rec = name_map[norm]
                if rec["cleanSymbol"] not in seen:
                    seen.add(rec["cleanSymbol"])
                    matched.append({**rec, "matchType": "Company Name"})
                continue
            elif source_type == "csv" and len(norm) >= 6:
                hit = next((rec for nk, rec in name_map.items() if nk.startswith(norm)), None)
                if hit:
                    if hit["cleanSymbol"] not in seen:
                        seen.add(hit["cleanSymbol"])
                        matched.append({**hit, "matchType": "Company Name"})
                    continue

        if source_type == "csv" and re.fullmatch(r"[A-Z0-9&\-]{2,18}", clean) and clean not in _COMMON_STOPWORDS and not clean.isdigit():
            if clean not in unmatched:
                unmatched.append(clean)

    return {
        "matched": matched,
        "unmatched": unmatched[:30],
        "sourceType": source_type,
        "filename": filename,
        "totalMatched": len(matched),
    }


# ==========================================
# CUSTOM INDEXES INTELLIGENCE ENGINE
# ==========================================

def get_custom_indexes_intelligence(kind: str = "all", force_refresh: bool = False) -> Dict[str, Any]:
    """
    Presents all user Watchlists and Portfolios as Custom Institutional Indexes with:
      - Composite index level, 1D/1W/1M/6M/1Y return & Alpha vs NIFTY 50
      - Valuation Ratios: Harmonic P/E, Harmonic TTM P/E, Median P/E, P/B, EV/EBITDA, ROE, ROCE, D/E
      - QoQ & YoY Index-Level Growth Matrix: Revenue, EBITDA, PAT growth & Avg OPM %
      - Capex Intelligence: Total CWIP (₹ Cr), CWIP % of Fixed Assets, Active Capex Constituents
      - Technical Breadth: Advances/Declines, % > 20/50/200 EMA, Avg RSI-14
    """
    # Fetch NIFTY 50 benchmark returns for Alpha computation
    nifty_1m = 0.0
    nifty_1y = 0.0
    try:
        import index_service
        idx_list = index_service.get_all_indices_tracker_data(force_refresh=False) or []
        n50 = next((x for x in idx_list if x.get("symbol") == "^NSEI"), None)
        if n50:
            nifty_1m = float(n50.get("month_pct") or 0.0)
            nifty_1y = float(n50.get("year_pct") or 0.0)
    except Exception:
        pass

    wl_indexes: List[Dict[str, Any]] = []
    port_indexes: List[Dict[str, Any]] = []

    if kind in ("all", "watchlist", "watchlists"):
        wl_comp = get_all_watchlists_comparison(force_refresh=force_refresh)
        for item in wl_comp.get("watchlists", []):
            m_ret = item.get("monthPct")
            y_ret = item.get("yearPct")
            wl_indexes.append({
                **item,
                "indexType": "watchlist",
                "alphaVsNifty1M": round(float(m_ret) - nifty_1m, 2) if m_ret is not None else None,
                "alphaVsNifty1Y": round(float(y_ret) - nifty_1y, 2) if y_ret is not None else None,
            })

    if kind in ("all", "portfolio", "portfolios"):
        try:
            import portfolio_service
            pcomp = portfolio_service.get_all_portfolios_comparison(force_refresh=force_refresh) or {}
            for item in pcomp.get("portfolios", []):
                m_ret = item.get("monthPct")
                y_ret = item.get("yearPct")
                port_indexes.append({
                    **item,
                    "indexType": "portfolio",
                    "alphaVsNifty1M": round(float(m_ret) - nifty_1m, 2) if m_ret is not None else None,
                    "alphaVsNifty1Y": round(float(y_ret) - nifty_1y, 2) if y_ret is not None else None,
                })
        except Exception as e:
            logger.error(f"Error building portfolio custom indexes: {e}")

    return {
        "benchmark": {"symbol": "^NSEI", "name": "NIFTY 50", "monthPct": nifty_1m, "yearPct": nifty_1y},
        "watchlists": wl_indexes,
        "portfolios": port_indexes,
        "updatedAt": datetime.now().strftime("%H:%M:%S"),
    }

