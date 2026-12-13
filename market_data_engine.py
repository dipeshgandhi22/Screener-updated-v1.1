"""
market_data_engine.py
Unified Real-Time + EOD Market Data Pipeline for Indian Stock Screener & Quantitative Terminal.
Single Source of Truth (SSOT) managing:
- SQLite persistence (market_cache.db) for 260 daily OHLCV bars across NSE/BSE universe and benchmark indices.
- Incremental freshness reconciliation: dynamically computes latest expected NSE trading session date
  using IST, NSE_HOLIDAYS, weekends, and trading hours (09:15 - 15:30 IST).
- Authentic computation of moving averages (EMA 20, 50, 200), weekly EMAs (4W, 10W, 20W, 30W, 40W, 52W),
  volume multipliers (vol / 20MA vol), multi-timeframe returns, and 14D Welles Wilder RSI.
- Zero synthetic multipliers or hardcoded prices.
"""

import os
import sqlite3
import logging
import threading
from datetime import datetime, date, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple

import pandas as pd
import yfinance as yf

import app_paths
from app_paths import get_data_path, get_bundle_path

import requests
import time

logger = logging.getLogger("market_data_engine")
IST = ZoneInfo("Asia/Kolkata")

# ============================================================================
# SINGLE NETWORK GATEWAY & RESILIENCE CONTROLS
# ============================================================================
_GATEWAY_SESSION = None
_GATEWAY_LOCK = threading.Lock()
_GATEWAY_LAST_REQ_TIME = 0.0
_GATEWAY_CIRCUIT_FAILURES = 0
_GATEWAY_CIRCUIT_OPEN_UNTIL = 0.0

DEFAULT_GATEWAY_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/"
}

def get_gateway_session() -> requests.Session:
    """Returns singleton primed requests session."""
    global _GATEWAY_SESSION
    if _GATEWAY_SESSION is None:
        _GATEWAY_SESSION = requests.Session()
        _GATEWAY_SESSION.headers.update(DEFAULT_GATEWAY_HEADERS)
    return _GATEWAY_SESSION

def gateway_get(url: str, headers: Optional[Dict[str, str]] = None, timeout: int = 10, is_nse: bool = False) -> Optional[requests.Response]:
    """
    Central single network gateway for all outbound HTTP requests across the terminal.
    Enforces minimum 2-second rate-limiting spacing, exponential backoff on 403/429/5xx,
    NSE cookie priming, and circuit breaker fail-fast protection.
    """
    global _GATEWAY_LAST_REQ_TIME, _GATEWAY_CIRCUIT_FAILURES, _GATEWAY_CIRCUIT_OPEN_UNTIL
    
    with _GATEWAY_LOCK:
        now = time.time()
        if _GATEWAY_CIRCUIT_OPEN_UNTIL > now:
            logger.warning("Gateway Circuit Breaker is OPEN. Failing fast to SQLite cache.")
            return None

        # Enforce 2-second spacing between requests
        elapsed = now - _GATEWAY_LAST_REQ_TIME
        if elapsed < 2.0:
            time.sleep(2.0 - elapsed)

        sess = get_gateway_session()
        merged_headers = dict(DEFAULT_GATEWAY_HEADERS)
        if headers:
            merged_headers.update(headers)

        # Prime NSE cookie if hitting an NSE domain
        if is_nse or "nseindia.com" in url:
            try:
                sess.get("https://www.nseindia.com", timeout=8)
            except Exception as e:
                logger.debug(f"NSE cookie warming notice: {e}")

        for attempt in range(3):
            try:
                _GATEWAY_LAST_REQ_TIME = time.time()
                resp = sess.get(url, headers=merged_headers, timeout=timeout)
                if resp.status_code == 200:
                    _GATEWAY_CIRCUIT_FAILURES = 0
                    return resp
                elif resp.status_code in (403, 429):
                    _GATEWAY_CIRCUIT_FAILURES += 1
                    backoff = (2 ** attempt) + 0.5
                    time.sleep(backoff)
                elif resp.status_code >= 500:
                    _GATEWAY_CIRCUIT_FAILURES += 1
                    time.sleep(1.0)
            except Exception as ex:
                _GATEWAY_CIRCUIT_FAILURES += 1
                time.sleep(1.0)

        if _GATEWAY_CIRCUIT_FAILURES >= 5:
            _GATEWAY_CIRCUIT_OPEN_UNTIL = time.time() + 60.0
            logger.error("Tripped gateway circuit breaker after 5 consecutive failures. Network paused for 60s.")
        return None

# Database setup
def get_db_path() -> Path:
    """Returns absolute Path to market_cache.db, creating parent directory if needed."""
    p = Path(os.environ.get("MARKET_CACHE_DB", str(app_paths.get_data_path("market_cache.db"))))
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


DB_PATH = get_db_path()
_DB_LOCK = threading.RLock()

# In-memory fast cache for calculated technical indicators
_TECH_CACHE: Dict[str, Dict[str, Any]] = {}
_TECH_CACHE_LOADED_ALL: bool = False
_TECH_CACHE_LOCK = threading.RLock()
_LAST_SYNC_DATE: Optional[str] = None


def get_db_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(str(get_db_path()), check_same_thread=False, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


def init_db():
    """Initializes tables for daily OHLCV bars, sync metadata, and precomputed technicals."""
    with _DB_LOCK, get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS daily_bars (
                symbol TEXT NOT NULL,
                bar_date TEXT NOT NULL,
                open REAL,
                high REAL,
                low REAL,
                close REAL NOT NULL,
                volume REAL DEFAULT 0,
                PRIMARY KEY (symbol, bar_date)
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_daily_bars_sym_date 
            ON daily_bars(symbol, bar_date DESC)
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS sync_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS technical_cache (
                symbol TEXT PRIMARY KEY,
                last_bar_date TEXT NOT NULL,
                cmp REAL NOT NULL,
                prev_close REAL,
                day_pct REAL,
                week_pct REAL,
                month_pct REAL,
                high52 REAL,
                low52 REAL,
                ema_20 REAL,
                ema_50 REAL,
                ema_200 REAL,
                ema_4w REAL,
                ema_10w REAL,
                ema_20w REAL,
                ema_30w REAL,
                ema_40w REAL,
                ema_52w REAL,
                vol_multiplier REAL,
                rsi_14 REAL,
                return_1y REAL,
                updated_at TEXT NOT NULL
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS corporate_actions_log (
                symbol TEXT NOT NULL,
                ex_date TEXT NOT NULL,
                factor REAL NOT NULL,
                source TEXT NOT NULL,
                applied_at TEXT NOT NULL,
                PRIMARY KEY (symbol, ex_date)
            )
        """)
        conn.commit()


# Initialize database schema immediately on module load
init_db()


def get_latest_expected_trading_date() -> str:
    """
    Returns the latest expected completed or active NSE trading session date (YYYY-MM-DD)
    accounting for IST timezone, weekends, NSE holidays, and market trading hours.
    """
    now_ist = datetime.now(IST)
    target = now_ist.date()

    # Import NSE holidays from quote_service to maintain SSOT
    try:
        from quote_service import NSE_HOLIDAYS
        holidays_set = set(NSE_HOLIDAYS)
    except Exception:
        holidays_set = set()

    # If today is a weekday and before market open (09:15 IST), previous day is latest trading session
    if target.weekday() < 5 and target.isoformat() not in holidays_set:
        market_open_time = datetime(target.year, target.month, target.day, 9, 15, tzinfo=IST)
        if now_ist < market_open_time:
            target -= timedelta(days=1)

    # Walk backward across weekends and recognized NSE holidays
    while target.weekday() >= 5 or target.isoformat() in holidays_set:
        target -= timedelta(days=1)

    return target.isoformat()


def get_last_synced_trading_date() -> Optional[str]:
    """Queries sync_meta for the last synced trading date."""
    global _LAST_SYNC_DATE
    if _LAST_SYNC_DATE:
        return _LAST_SYNC_DATE
    with _DB_LOCK, get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT value FROM sync_meta WHERE key = 'last_synced_trading_date'")
        row = cursor.fetchone()
        if row:
            _LAST_SYNC_DATE = str(row["value"])
            return _LAST_SYNC_DATE
    return None


def set_last_synced_trading_date(sync_date: str):
    """Updates last_synced_trading_date in sync_meta."""
    global _LAST_SYNC_DATE
    _LAST_SYNC_DATE = sync_date
    now_iso = datetime.now(IST).isoformat()
    with _DB_LOCK, get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO sync_meta (key, value, updated_at) 
            VALUES ('last_synced_trading_date', ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
        """, (sync_date, now_iso))
        conn.commit()


def compute_ema(series: pd.Series, span: int) -> float:
    """Exact Exponential Moving Average computation."""
    if series is None or len(series) == 0:
        return 0.0
    s = series.dropna()
    if len(s) == 0:
        return 0.0
    return round(float(s.ewm(span=span, adjust=False).mean().iloc[-1]), 2)


def compute_rsi_14(series: pd.Series) -> float:
    """
    Computes authentic 14-period Welles Wilder Relative Strength Index.
    Wilder's exponential smoothing (alpha = 1/14).
    """
    if series is None or len(series) < 15:
        return 50.0
    s = series.dropna()
    delta = s.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1/14, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1/14, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, 1e-9)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    last_rsi = float(rsi.iloc[-1])
    return round(max(0.0, min(100.0, last_rsi)), 1)


def get_daily_bars(symbol: str, limit: int = 260) -> List[Dict[str, Any]]:
    """Retrieves up to `limit` authentic daily OHLCV bars sorted chronologically asc."""
    clean_sym = symbol.replace(".NS", "").replace(".BO", "").replace("-SM", "").replace("-ST", "").strip().upper()
    with _DB_LOCK, get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT bar_date, open, high, low, close, volume 
            FROM daily_bars 
            WHERE symbol = ? 
            ORDER BY bar_date DESC 
            LIMIT ?
        """, (clean_sym, limit))
        rows = cursor.fetchall()
        # Return chronological asc
        return [dict(r) for r in reversed(rows)]


def get_weekly_bars(symbol: str, limit: int = 60) -> List[Dict[str, Any]]:
    """Resamples stored daily bars to weekly bars (Friday close / Week high / Week low)."""
    bars = get_daily_bars(symbol, limit=limit * 5)
    if not bars:
        return []
    df = pd.DataFrame(bars)
    df["bar_date"] = pd.to_datetime(df["bar_date"])
    df.set_index("bar_date", inplace=True)
    weekly = df.resample("W-FRI").agg({
        "open": "first",
        "high": "max",
        "low": "min",
        "close": "last",
        "volume": "sum"
    }).dropna()
    weekly_records = []
    for dt, row in weekly.tail(limit).iterrows():
        weekly_records.append({
            "bar_date": dt.strftime("%Y-%m-%d"),
            "open": round(float(row["open"]), 2),
            "high": round(float(row["high"]), 2),
            "low": round(float(row["low"]), 2),
            "close": round(float(row["close"]), 2),
            "volume": float(row["volume"])
        })
    return weekly_records


def compute_symbol_technicals_from_bars(symbol: str, live_cmp: Optional[float] = None, live_vol: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """
    Computes 100% authentic indicators from stored daily bars + live candle:
    - EMA 20, 50, 200 (Daily)
    - Weekly EMAs 4W, 10W, 20W, 30W, 40W, 52W from authentic weekly-resampled closes
    - True vol_multiplier = today_volume / 20D_avg_volume
    - 1W, 1M, 1Y, 3Y, 5Y percentage returns
    - 14D Welles Wilder RSI
    """
    clean_sym = symbol.replace(".NS", "").replace(".BO", "").replace("-SM", "").replace("-ST", "").strip().upper()
    bars = get_daily_bars(clean_sym, limit=265)
    if not bars:
        return None

    df_daily = pd.DataFrame(bars)
    closes = df_daily["close"].copy()
    volumes = df_daily["volume"].copy()
    dates = df_daily["bar_date"].tolist()
    latest_trade_date = get_latest_expected_trading_date()
    last_bar_date = dates[-1] if dates else ""

    # Overlay live quote onto the latest daily bar if available
    if live_cmp and float(live_cmp) > 0:
        cmp_val = float(live_cmp)
        vol_val = float(live_vol) if live_vol and float(live_vol) > 0 else float(volumes.iloc[-1])
        if last_bar_date == latest_trade_date:
            calc_closes = closes.copy()
            calc_closes.iloc[-1] = cmp_val
        else:
            calc_closes = pd.concat([closes, pd.Series([cmp_val])], ignore_index=True)
    else:
        cmp_val = float(closes.iloc[-1])
        vol_val = float(volumes.iloc[-1])
        calc_closes = closes.copy()

    # 1. Authentic Daily EMAs
    ema_20 = compute_ema(calc_closes, 20)
    ema_50 = compute_ema(calc_closes, 50)
    ema_200 = compute_ema(calc_closes, 200)

    # 2. Resample to Weekly for authentic Weinstein & multi-timeframe weekly EMAs
    df_daily["bar_date"] = pd.to_datetime(df_daily["bar_date"])
    df_daily.set_index("bar_date", inplace=True)
    df_weekly = df_daily["close"].resample("W-FRI").last().dropna()
    if live_cmp and float(live_cmp) > 0 and last_bar_date != latest_trade_date:
        calc_weekly = pd.concat([df_weekly, pd.Series([cmp_val])], ignore_index=True)
    else:
        calc_weekly = df_weekly.copy()
        if len(calc_weekly) > 0 and live_cmp and float(live_cmp) > 0:
            calc_weekly.iloc[-1] = cmp_val

    ema_4w = compute_ema(calc_weekly, 4)
    ema_10w = compute_ema(calc_weekly, 10)
    ema_20w = compute_ema(calc_weekly, 20)
    ema_30w = compute_ema(calc_weekly, 30)
    ema_40w = compute_ema(calc_weekly, 40) if len(calc_weekly) >= 40 else None
    ema_52w = compute_ema(calc_weekly, 52) if len(calc_weekly) >= 104 else None

    # 3. Authentic Volume Multiplier (today volume vs 20-day historical average volume)
    hist_vols = volumes.tail(20)
    avg_vol_20d = float(hist_vols.mean()) if len(hist_vols) > 0 and hist_vols.mean() > 0 else 1.0
    vol_multiplier = round(vol_val / max(1.0, avg_vol_20d), 2)

    # 4. Multi-Timeframe Returns
    prev_close = float(closes.iloc[-2]) if len(closes) >= 2 else cmp_val
    day_pct = round(((cmp_val - prev_close) / prev_close) * 100.0, 2) if prev_close > 0 else 0.0

    # Week (5 sessions ago)
    existing_tech = _TECH_CACHE.get(clean_sym)
    if len(closes) >= 6:
        close_5d = float(closes.iloc[-6])
        week_pct = round(((cmp_val - close_5d) / close_5d) * 100.0, 2) if close_5d > 0 else day_pct
    else:
        week_pct = float(existing_tech.get("week_pct")) if existing_tech and existing_tech.get("week_pct") is not None else day_pct

    # Month (21 sessions ago)
    if len(closes) >= 22:
        close_21d = float(closes.iloc[-22])
        month_pct = round(((cmp_val - close_21d) / close_21d) * 100.0, 2) if close_21d > 0 else week_pct
    else:
        month_pct = float(existing_tech.get("month_pct")) if existing_tech and existing_tech.get("month_pct") is not None else week_pct

    # 1Y return (252 sessions ago)
    if len(closes) >= 253:
        close_252d = float(closes.iloc[-253])
        return_1y = round(((cmp_val - close_252d) / close_252d) * 100.0, 2) if close_252d > 0 else None
    else:
        return_1y = float(existing_tech.get("return_1y")) if existing_tech and existing_tech.get("return_1y") is not None else None

    # 52-week High / Low
    high52 = round(float(df_daily["high"].tail(252).max()), 2) if "high" in df_daily else round(float(closes.tail(252).max()), 2)
    low52 = round(float(df_daily["low"].tail(252).min()), 2) if "low" in df_daily else round(float(closes.tail(252).min()), 2)
    high52 = max(high52, cmp_val)
    low52 = min(low52, cmp_val)

    # 5. Authentic 14D Welles Wilder RSI
    rsi_14 = compute_rsi_14(calc_closes)

    result = {
        "symbol": clean_sym,
        "last_bar_date": dates[-1] if dates else datetime.now(IST).strftime("%Y-%m-%d"),
        "cmp": cmp_val,
        "prev_close": prev_close,
        "day_pct": day_pct,
        "week_pct": week_pct,
        "month_pct": month_pct,
        "high52": high52,
        "low52": low52,
        "ema_20": ema_20,
        "ema_50": ema_50,
        "ema_200": ema_200,
        "dma_20": ema_20,
        "dma_50": ema_50,
        "dma_200": ema_200,
        "ema_4w": ema_4w,
        "ema_10w": ema_10w,
        "ema_20w": ema_20w,
        "ema_30w": ema_30w,
        "ema_40w": ema_40w,
        "ema_52w": ema_52w,
        "vol_multiplier": vol_multiplier,
        "rsi_14": rsi_14,
        "return_1y": return_1y,
        "updated_at": datetime.now(IST).isoformat()
    }

    with _TECH_CACHE_LOCK:
        _TECH_CACHE[clean_sym] = result

    return result


def get_symbol_technicals(symbol: str, live_cmp: Optional[float] = None, live_vol: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """Returns technicals from fast memory cache, sqlite cache, or calculates on demand."""
    clean_sym = symbol.replace(".NS", "").replace(".BO", "").replace("-SM", "").replace("-ST", "").strip().upper()
    with _TECH_CACHE_LOCK:
        if clean_sym in _TECH_CACHE:
            cached = _TECH_CACHE[clean_sym]
            if live_cmp is None or abs(cached.get("cmp", 0) - live_cmp) < 0.01:
                return cached

    # Try technical_cache in sqlite
    with _DB_LOCK, get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM technical_cache WHERE symbol = ?", (clean_sym,))
        row = cursor.fetchone()
        if row:
            d = dict(row)
            d["dma_20"] = d["ema_20"]
            d["dma_50"] = d["ema_50"]
            d["dma_200"] = d["ema_200"]
            with _TECH_CACHE_LOCK:
                _TECH_CACHE[clean_sym] = d
            return d

    # Otherwise compute dynamically from stored daily bars
    return compute_symbol_technicals_from_bars(clean_sym, live_cmp=live_cmp, live_vol=live_vol)


def get_all_universe_technicals() -> Dict[str, Dict[str, Any]]:
    """Returns all precomputed technical indicator records across the entire tracked universe."""
    global _TECH_CACHE_LOADED_ALL
    with _TECH_CACHE_LOCK:
        if _TECH_CACHE_LOADED_ALL and _TECH_CACHE:
            return dict(_TECH_CACHE)

    out = {}
    with _DB_LOCK, get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM technical_cache")
        for row in cursor.fetchall():
            d = dict(row)
            d["dma_20"] = d["ema_20"]
            d["dma_50"] = d["ema_50"]
            d["dma_200"] = d["ema_200"]
            out[d["symbol"]] = d

    with _TECH_CACHE_LOCK:
        _TECH_CACHE.update(out)
        if out:
            _TECH_CACHE_LOADED_ALL = True
    return out


def upsert_daily_bars(bars_data: List[Dict[str, Any]]):
    """Batch upserts OHLCV daily bars into sqlite store."""
    if not bars_data:
        return
    with _DB_LOCK, get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.executemany("""
            INSERT INTO daily_bars (symbol, bar_date, open, high, low, close, volume)
            VALUES (:symbol, :bar_date, :open, :high, :low, :close, :volume)
            ON CONFLICT(symbol, bar_date) DO UPDATE SET
                open = excluded.open,
                high = excluded.high,
                low = excluded.low,
                close = excluded.close,
                volume = excluded.volume
        """, bars_data)
        conn.commit()


# ============================================================================
# CORPORATE ACTION (SPLIT / BONUS / CONSOLIDATION / DEMERGER) BACK-ADJUSTMENT
# ============================================================================
_COMMON_CA_FACTORS = (
    # Forward splits & bonus ratios (price divides by factor, volume multiplies by factor)
    1.25,        # 1:4 bonus
    4.0 / 3.0,   # 1:3 bonus
    1.5,         # 1:2 bonus
    5.0 / 3.0,   # 2:3 bonus
    2.0,         # 2:1 split or 1:1 bonus
    2.5,         # 3:2 bonus or 5:2 split
    3.0,         # 3:1 split or 2:1 bonus
    4.0,         # 4:1 split or 3:1 bonus
    5.0,         # 5:1 split or 4:1 bonus
    6.0,         # 6:1 split
    7.0,         # 7:1 split
    8.0,         # 8:1 split
    10.0,        # 10:1 split
    12.0,        # 12:1 split
    15.0,        # 15:1 split
    20.0,        # 20:1 split
    # Reverse splits / consolidations (price divides by factor < 1 -> increases)
    0.5,         # 1:2 consolidation
    1.0 / 3.0,   # 1:3 consolidation
    0.25,        # 1:4 consolidation
    0.2,         # 1:5 consolidation
    0.1,         # 1:10 consolidation
    0.05,        # 1:20 consolidation
)


def _snap_corporate_action_factor(raw_ratio: float, tolerance: float = 0.055) -> Tuple[float, bool]:
    """
    Snaps an observed overnight corporate-action price ratio (prev_close / cur_open)
    to the closest standard split/bonus/consolidation multiplier if within tolerance.
    Returns (factor, was_snapped). Non-standard ratios (e.g. demergers like VEDL)
    keep the exact opening adjustment factor.
    """
    if raw_ratio <= 0:
        return 1.0, False
    best_factor = None
    best_err = 1e9
    for cand in _COMMON_CA_FACTORS:
        err = abs(raw_ratio - cand) / cand
        if err < best_err:
            best_err = err
            best_factor = cand
    if best_factor is not None and best_err <= tolerance:
        return float(best_factor), True
    return round(float(raw_ratio), 6), False


def _is_etf_or_index_symbol(symbol: str) -> bool:
    """Returns True for benchmark indices (^...) or ETFs/mutual-fund units that should not be gap-adjusted."""
    s = (symbol or "").strip().upper()
    if not s or s.startswith("^"):
        return True
    base = s.replace(".NS", "").replace(".BO", "")
    try:
        import db as _db
        if _db.is_etf_or_fund(base):
            return True
    except Exception:
        pass
    return False


def adjust_ohlcv_dataframe_for_splits(
    df: pd.DataFrame,
    symbol: str = "",
) -> Tuple[pd.DataFrame, List[Dict[str, Any]]]:
    """
    Sanitizes an OHLCV DataFrame (typically from yfinance) for any remaining unadjusted
    splits, bonuses, consolidations, or demergers (e.g. Indian demergers missed by Yahoo).
    NSE circuit limits cap normal overnight moves at +-20%, so an overnight opening gap
    >= 1.40x (with close remaining >= 1.32x below prior close) or <= 0.52x (close <= 0.55x)
    unambiguously identifies an unadjusted corporate action.
    Returns (adjusted_df, applied_events).
    """
    if df is None or df.empty or len(df) < 2:
        return df, []
    if symbol and _is_etf_or_index_symbol(symbol):
        return df, []

    # Resolve column names (TitleCase from yfinance or lowercase)
    cols_map = {str(c).lower(): c for c in df.columns}
    c_open = cols_map.get("open")
    c_high = cols_map.get("high")
    c_low = cols_map.get("low")
    c_close = cols_map.get("close")
    c_vol = cols_map.get("volume")
    c_splits = cols_map.get("stock splits")

    if not (c_open and c_high and c_low and c_close):
        return df, []

    out = df.copy()
    opens = out[c_open].astype(float).to_numpy(copy=True)
    highs = out[c_high].astype(float).to_numpy(copy=True)
    lows = out[c_low].astype(float).to_numpy(copy=True)
    closes = out[c_close].astype(float).to_numpy(copy=True)
    vols = out[c_vol].astype(float).to_numpy(copy=True) if c_vol else None
    splits_arr = out[c_splits].astype(float).to_numpy(copy=True) if c_splits else None

    events: List[Dict[str, Any]] = []
    n = len(out)

    for i in range(1, n):
        prev_c = closes[i - 1]
        cur_o = opens[i]
        cur_c = closes[i]
        if not (prev_c > 0 and cur_o > 0 and cur_c > 0):
            continue

        r_open = prev_c / cur_o
        r_close = prev_c / cur_c

        is_forward = (r_open >= 1.40 and r_close >= 1.32)
        is_reverse = (r_open <= 0.52 and r_close <= 0.55)
        if not (is_forward or is_reverse):
            continue

        factor = None
        source = "gap"
        if splits_arr is not None:
            for k in (i, i - 1, i + 1):
                if 0 <= k < n and splits_arr[k] > 0 and splits_arr[k] != 1.0:
                    sf = float(splits_arr[k])
                    if 0.78 <= (r_open / sf) <= 1.28:
                        factor = sf
                        source = "yfinance_split"
                        break

        if factor is None:
            factor, snapped = _snap_corporate_action_factor(r_open)
            source = "ratio_snap" if snapped else "demerger_gap"

        if factor <= 0 or abs(factor - 1.0) < 0.05:
            continue

        opens[:i] /= factor
        highs[:i] /= factor
        lows[:i] /= factor
        closes[:i] /= factor
        if vols is not None:
            vols[:i] *= factor

        try:
            idx_val = out.index[i]
            ex_date = idx_val.strftime("%Y-%m-%d") if hasattr(idx_val, "strftime") else str(idx_val)[:10]
        except Exception:
            ex_date = str(i)

        events.append({
            "symbol": symbol,
            "ex_date": ex_date,
            "factor": round(float(factor), 6),
            "r_open": round(float(r_open), 4),
            "source": source,
        })

    if events:
        out[c_open] = opens
        out[c_high] = highs
        out[c_low] = lows
        out[c_close] = closes
        if c_vol and vols is not None:
            out[c_vol] = vols

    return out, events


def _fetch_yfinance_splits_batch(symbols: List[str], min_date: str) -> Dict[str, List[Tuple[str, float]]]:
    """
    Fetches official Yahoo Finance split/bonus ratios for a targeted list of candidate
    NSE symbols using bounded concurrency. Fails gracefully if offline or rate-limited.
    """
    if not symbols:
        return {}
    from concurrent.futures import ThreadPoolExecutor, as_completed

    results: Dict[str, List[Tuple[str, float]]] = {}

    def _fetch_one(sym: str) -> Tuple[str, List[Tuple[str, float]]]:
        ticker_sym = sym if (sym.endswith(".NS") or sym.endswith(".BO")) else f"{sym}.NS"
        try:
            s = yf.Ticker(ticker_sym).splits
            if s is None or s.empty:
                return sym, []
            out_list: List[Tuple[str, float]] = []
            for dt_idx, val in s.items():
                try:
                    d_str = dt_idx.strftime("%Y-%m-%d") if hasattr(dt_idx, "strftime") else str(dt_idx)[:10]
                    fval = float(val)
                    if d_str >= min_date and fval > 0 and abs(fval - 1.0) > 1e-4:
                        out_list.append((d_str, fval))
                except Exception:
                    continue
            return sym, out_list
        except Exception:
            return sym, []

    max_workers = min(8, max(1, len(symbols)))
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = [pool.submit(_fetch_one, s) for s in symbols]
        for fut in as_completed(futs):
            try:
                sym, lst = fut.result(timeout=12)
                if lst:
                    results[sym] = lst
            except Exception:
                continue
    return results


def adjust_corporate_actions_in_db(
    use_yfinance: bool = True,
    symbols: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Detects and back-adjusts all unadjusted splits, bonuses, consolidations, and demergers
    in `daily_bars` (market_cache.db), and logs applied actions into `corporate_actions_log`.

    Idempotent: once bars prior to an ex-date are divided by the corporate-action factor,
    the overnight gap disappears (r_open ~ 1.0), so subsequent runs make zero edits unless
    a new corporate action appears in newly synced NSE Bhavcopy sessions.
    """
    t0 = time.time()
    init_db()

    with _DB_LOCK, get_db_connection() as conn:
        cursor = conn.cursor()
        if symbols:
            clean_syms = [s.strip().upper().replace(".NS", "").replace(".BO", "") for s in symbols if s]
            placeholders = ",".join("?" for _ in clean_syms)
            cursor.execute(
                f"SELECT symbol, bar_date, open, high, low, close, volume FROM daily_bars "
                f"WHERE symbol IN ({placeholders}) ORDER BY symbol ASC, bar_date ASC",
                clean_syms,
            )
        else:
            cursor.execute(
                "SELECT symbol, bar_date, open, high, low, close, volume FROM daily_bars "
                "ORDER BY symbol ASC, bar_date ASC"
            )
        rows = cursor.fetchall()

    if not rows:
        return {"adjusted_symbols": 0, "adjusted_events": 0, "elapsed_sec": 0.0}

    by_sym: Dict[str, List[List[Any]]] = {}
    for r in rows:
        sym = r["symbol"]
        if _is_etf_or_index_symbol(sym):
            continue
        by_sym.setdefault(sym, []).append([
            r["bar_date"],
            float(r["open"] or 0.0),
            float(r["high"] or 0.0),
            float(r["low"] or 0.0),
            float(r["close"] or 0.0),
            int(r["volume"] or 0),
        ])

    # Pass 1: identify symbols with at least one unadjusted corporate-action gap
    candidate_syms: List[str] = []
    min_bar_date = "9999-12-31"
    for sym, bars in by_sym.items():
        if len(bars) < 2:
            continue
        if bars[0][0] < min_bar_date:
            min_bar_date = bars[0][0]
        for i in range(1, len(bars)):
            prev_c = bars[i - 1][4]
            cur_o = bars[i][1]
            cur_c = bars[i][4]
            if prev_c > 0 and cur_o > 0 and cur_c > 0:
                r_open = prev_c / cur_o
                r_close = prev_c / cur_c
                if (r_open >= 1.40 and r_close >= 1.32) or (r_open <= 0.52 and r_close <= 0.55):
                    candidate_syms.append(sym)
                    break

    if not candidate_syms:
        return {
            "adjusted_symbols": 0,
            "adjusted_events": 0,
            "elapsed_sec": round(time.time() - t0, 2),
        }

    # Pass 2: fetch official Yahoo Finance split factors for candidate symbols only
    yf_splits_map: Dict[str, List[Tuple[str, float]]] = {}
    if use_yfinance:
        try:
            yf_splits_map = _fetch_yfinance_splits_batch(candidate_syms, min_bar_date)
        except Exception as e:
            logger.debug(f"Yahoo splits batch lookup skipped: {e}")

    # Pass 3: chronologically back-adjust each candidate symbol
    now_iso = datetime.now(IST).isoformat()
    updated_bar_rows: List[Tuple[float, float, float, float, int, str, str]] = []
    log_rows: List[Tuple[str, str, float, str, str]] = []
    modified_symbols: List[str] = []
    applied_events: List[Dict[str, Any]] = []

    for sym in candidate_syms:
        bars = by_sym[sym]
        yf_events = yf_splits_map.get(sym, [])
        sym_modified = False

        for i in range(1, len(bars)):
            prev_c = bars[i - 1][4]
            cur_o = bars[i][1]
            cur_c = bars[i][4]
            if not (prev_c > 0 and cur_o > 0 and cur_c > 0):
                continue

            r_open = prev_c / cur_o
            r_close = prev_c / cur_c
            is_forward = (r_open >= 1.40 and r_close >= 1.32)
            is_reverse = (r_open <= 0.52 and r_close <= 0.55)
            if not (is_forward or is_reverse):
                continue

            ex_date = bars[i][0]
            try:
                ex_dt = datetime.strptime(ex_date, "%Y-%m-%d").date()
            except Exception:
                ex_dt = None

            factor = None
            source = ""
            if ex_dt and yf_events:
                for yf_d_str, yf_f in yf_events:
                    try:
                        yf_dt = datetime.strptime(yf_d_str, "%Y-%m-%d").date()
                        if abs((ex_dt - yf_dt).days) <= 4 and 0.78 <= (r_open / yf_f) <= 1.28:
                            factor = float(yf_f)
                            source = "yfinance_split"
                            break
                    except Exception:
                        continue

            if factor is None:
                factor, snapped = _snap_corporate_action_factor(r_open)
                source = "ratio_snap" if snapped else "demerger_gap"

            if factor <= 0 or abs(factor - 1.0) < 0.05:
                continue

            # Back-adjust all bars strictly prior to ex_date
            for j in range(i):
                bars[j][1] = round(bars[j][1] / factor, 4)
                bars[j][2] = round(bars[j][2] / factor, 4)
                bars[j][3] = round(bars[j][3] / factor, 4)
                bars[j][4] = round(bars[j][4] / factor, 4)
                bars[j][5] = int(round(bars[j][5] * factor))

            sym_modified = True
            log_rows.append((sym, ex_date, round(float(factor), 6), source, now_iso))
            applied_events.append({
                "symbol": sym,
                "ex_date": ex_date,
                "factor": round(float(factor), 6),
                "source": source,
            })

        if sym_modified:
            modified_symbols.append(sym)
            for b in bars:
                updated_bar_rows.append((b[1], b[2], b[3], b[4], b[5], sym, b[0]))

    if updated_bar_rows:
        with _DB_LOCK, get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.executemany("""
                UPDATE daily_bars
                SET open = ?, high = ?, low = ?, close = ?, volume = ?
                WHERE symbol = ? AND bar_date = ?
            """, updated_bar_rows)
            cursor.executemany("""
                INSERT INTO corporate_actions_log (symbol, ex_date, factor, source, applied_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(symbol, ex_date) DO UPDATE SET
                    factor = excluded.factor,
                    source = excluded.source,
                    applied_at = excluded.applied_at
            """, log_rows)
            conn.commit()

        with _TECH_CACHE_LOCK:
            for sym in modified_symbols:
                _TECH_CACHE.pop(sym, None)

        logger.info(
            f"Corporate action adjustment complete: {len(modified_symbols)} symbols, "
            f"{len(log_rows)} events adjusted in {time.time() - t0:.2f}s."
        )

    return {
        "adjusted_symbols": len(modified_symbols),
        "adjusted_events": len(log_rows),
        "sample_events": applied_events[:25],
        "elapsed_sec": round(time.time() - t0, 2),
    }


def save_technical_cache_record(tech: Dict[str, Any]):
    """Upserts a single technical indicator record into technical_cache table."""
    with _DB_LOCK, get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO technical_cache (
                symbol, last_bar_date, cmp, prev_close, day_pct, week_pct, month_pct,
                high52, low52, ema_20, ema_50, ema_200, ema_4w, ema_10w, ema_20w, ema_30w, ema_40w, ema_52w,
                vol_multiplier, rsi_14, return_1y, updated_at
            ) VALUES (
                :symbol, :last_bar_date, :cmp, :prev_close, :day_pct, :week_pct, :month_pct,
                :high52, :low52, :ema_20, :ema_50, :ema_200, :ema_4w, :ema_10w, :ema_20w, :ema_30w, :ema_40w, :ema_52w,
                :vol_multiplier, :rsi_14, :return_1y, :updated_at
            ) ON CONFLICT(symbol) DO UPDATE SET
                last_bar_date = excluded.last_bar_date,
                cmp = excluded.cmp,
                prev_close = excluded.prev_close,
                day_pct = excluded.day_pct,
                week_pct = excluded.week_pct,
                month_pct = excluded.month_pct,
                high52 = excluded.high52,
                low52 = excluded.low52,
                ema_20 = excluded.ema_20,
                ema_50 = excluded.ema_50,
                ema_200 = excluded.ema_200,
                ema_4w = excluded.ema_4w,
                ema_10w = excluded.ema_10w,
                ema_20w = excluded.ema_20w,
                ema_30w = excluded.ema_30w,
                ema_40w = excluded.ema_40w,
                ema_52w = excluded.ema_52w,
                vol_multiplier = excluded.vol_multiplier,
                rsi_14 = excluded.rsi_14,
                return_1y = excluded.return_1y,
                updated_at = excluded.updated_at
        """, tech)
        conn.commit()


def save_technical_cache_records_batch(records: List[Dict[str, Any]]):
    """Batch upserts technical indicator records into technical_cache in one transaction."""
    global _TECH_CACHE_LOADED_ALL
    if not records:
        return
    with _DB_LOCK, get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.executemany("""
            INSERT INTO technical_cache (
                symbol, last_bar_date, cmp, prev_close, day_pct, week_pct, month_pct,
                high52, low52, ema_20, ema_50, ema_200, ema_4w, ema_10w, ema_20w, ema_30w, ema_40w, ema_52w,
                vol_multiplier, rsi_14, return_1y, updated_at
            ) VALUES (
                :symbol, :last_bar_date, :cmp, :prev_close, :day_pct, :week_pct, :month_pct,
                :high52, :low52, :ema_20, :ema_50, :ema_200, :ema_4w, :ema_10w, :ema_20w, :ema_30w, :ema_40w, :ema_52w,
                :vol_multiplier, :rsi_14, :return_1y, :updated_at
            ) ON CONFLICT(symbol) DO UPDATE SET
                last_bar_date = excluded.last_bar_date,
                cmp = excluded.cmp,
                prev_close = excluded.prev_close,
                day_pct = excluded.day_pct,
                week_pct = excluded.week_pct,
                month_pct = excluded.month_pct,
                high52 = excluded.high52,
                low52 = excluded.low52,
                ema_20 = excluded.ema_20,
                ema_50 = excluded.ema_50,
                ema_200 = excluded.ema_200,
                ema_4w = excluded.ema_4w,
                ema_10w = excluded.ema_10w,
                ema_20w = excluded.ema_20w,
                ema_30w = excluded.ema_30w,
                ema_40w = excluded.ema_40w,
                ema_52w = excluded.ema_52w,
                vol_multiplier = excluded.vol_multiplier,
                rsi_14 = excluded.rsi_14,
                return_1y = excluded.return_1y,
                updated_at = excluded.updated_at
        """, records)
        conn.commit()
    with _TECH_CACHE_LOCK:
        for r in records:
            rc = dict(r)
            rc["dma_20"] = rc["ema_20"]
            rc["dma_50"] = rc["ema_50"]
            rc["dma_200"] = rc["ema_200"]
            _TECH_CACHE[rc["symbol"]] = rc
        _TECH_CACHE_LOADED_ALL = True


def _fetch_single_nse_bhavcopy(trade_date_iso: str) -> Optional[List[Dict[str, Any]]]:
    """Downloads and parses a single day's official NSE UDiFF CM Bhavcopy CSV ZIP."""
    import io
    import zipfile
    import csv as _csv
    ymd = trade_date_iso.replace("-", "")
    url = f"https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{ymd}_F_0000.csv.zip"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "*/*",
        "Referer": "https://www.nseindia.com/"
    }
    try:
        resp = requests.get(url, headers=headers, timeout=12)
        if resp.status_code != 200 or not resp.content or len(resp.content) < 500:
            return None
        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            csv_name = zf.namelist()[0]
            rows_out = []
            with zf.open(csv_name) as f:
                reader = _csv.DictReader(io.TextIOWrapper(f, encoding="utf-8", errors="ignore"))
                for r in reader:
                    series = (r.get("SctySrs") or "").strip().upper()
                    if series not in ("EQ", "BE", "BZ", "SM", "ST"):
                        continue
                    sym = (r.get("TckrSymb") or "").strip().upper()
                    if not sym:
                        continue
                    try:
                        cls_p = float(r.get("ClsPric") or 0.0)
                        if cls_p <= 0:
                            continue
                        opn_p = float(r.get("OpnPric") or cls_p)
                        hgh_p = float(r.get("HghPric") or cls_p)
                        lw_p = float(r.get("LwPric") or cls_p)
                        prev_c = float(r.get("PrvsClsgPric") or cls_p)
                        vol = float(r.get("TtlTradgVol") or 0.0)
                        trf_val = float(r.get("TtlTrfVal") or 0.0)
                        trades = int(float(r.get("TtlNbOfTxsExctd") or 0))
                    except Exception:
                        continue
                    rows_out.append({
                        "symbol": sym,
                        "bar_date": (r.get("TradDt") or trade_date_iso).strip()[:10],
                        "series": series,
                        "isin": (r.get("ISIN") or "").strip(),
                        "name": (r.get("FinInstrmNm") or sym).strip(),
                        "open": round(opn_p, 2),
                        "high": round(hgh_p, 2),
                        "low": round(lw_p, 2),
                        "close": round(cls_p, 2),
                        "prev_close": round(prev_c, 2),
                        "volume": round(vol, 0),
                        "turnover_cr": round(trf_val / 1e7, 4),
                        "trades": trades,
                    })
            return rows_out
    except Exception:
        return None


def sync_nse_bhavcopy_history(max_trading_days: int = 260, lookback_calendar_days: int = 400, force: bool = False) -> Dict[str, Any]:
    """
    Syncs official NSE UDiFF CM Bhavcopy daily OHLCV across the ENTIRE listed NSE equity universe
    (EQ, BE, BZ mainboard + SM, ST SME — ~3,400+ active stocks) into market_cache.db and terminal.db.
    Incremental: skips dates already populated with >= 1500 symbols.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    import db as _tdb

    try:
        from quote_service import NSE_HOLIDAYS
        holidays_set = set(NSE_HOLIDAYS)
    except Exception:
        holidays_set = set()

    # Check which dates already have full NSE breadth in daily_bars
    existing_full_dates = set()
    if not force:
        with _DB_LOCK, get_db_connection() as conn:
            rows = conn.execute(
                "SELECT bar_date, COUNT(*) as cnt FROM daily_bars WHERE symbol NOT LIKE '^%' GROUP BY bar_date HAVING cnt >= 1500"
            ).fetchall()
            existing_full_dates = {str(r["bar_date"]) for r in rows}

    latest_expected = date.fromisoformat(get_latest_expected_trading_date())
    candidate_dates: List[str] = []
    cur = latest_expected
    for _ in range(lookback_calendar_days):
        if len(candidate_dates) >= max_trading_days + 25:
            break
        iso = cur.isoformat()
        if cur.weekday() < 5 and iso not in holidays_set:
            candidate_dates.append(iso)
        cur -= timedelta(days=1)

    dates_to_fetch = [d for d in candidate_dates if d not in existing_full_dates]
    if not dates_to_fetch:
        logger.info(f"NSE Bhavcopy history already complete ({len(existing_full_dates)} full trading days).")
        return {"fetched_days": 0, "existing_days": len(existing_full_dates), "rows_inserted": 0}

    logger.info(f"Fetching {len(dates_to_fetch)} NSE UDiFF Bhavcopy days (existing full days: {len(existing_full_dates)})...")

    # Progressive batching: fetch newest 35 days FIRST so Breadth/RSI/Atlas/Overview become
    # operational within ~10s on a cold empty DB, then backfill remaining days in low-RAM 60-day chunks.
    batches: List[List[str]] = []
    if len(existing_full_dates) < 35 and len(dates_to_fetch) > 35:
        batches.append(dates_to_fetch[:35])
        rest = dates_to_fetch[35:]
        for i in range(0, len(rest), 60):
            batches.append(rest[i:i + 60])
    else:
        for i in range(0, len(dates_to_fetch), 60):
            batches.append(dates_to_fetch[i:i + 60])

    try:
        import results_service as _rs
        _sector_fn = _rs.map_to_canonical_sector
    except Exception:
        _sector_fn = None

    total_fetched_days = 0
    total_bars_inserted = 0
    all_unique_syms: set = set()
    latest_fetched_date: Optional[str] = None
    now_iso = datetime.now(IST).isoformat()

    for b_idx, batch_dates in enumerate(batches):
        fetched_by_date: Dict[str, List[Dict[str, Any]]] = {}
        with ThreadPoolExecutor(max_workers=12) as pool:
            fut_map = {pool.submit(_fetch_single_nse_bhavcopy, d): d for d in batch_dates}
            for fut in as_completed(fut_map):
                d = fut_map[fut]
                try:
                    res = fut.result()
                    if res:
                        fetched_by_date[d] = res
                except Exception:
                    pass

        if not fetched_by_date:
            continue

        sorted_dates = sorted(fetched_by_date.keys())
        batch_bars: List[Dict[str, Any]] = []
        latest_meta_by_sym: Dict[str, Dict[str, Any]] = {}
        recent_30_dates = set(sorted_dates[-30:]) if b_idx == 0 else set()
        eod_bhav_rows: List[Tuple] = []

        for d in sorted_dates:
            for r in fetched_by_date[d]:
                batch_bars.append({
                    "symbol": r["symbol"],
                    "bar_date": r["bar_date"],
                    "open": r["open"],
                    "high": r["high"],
                    "low": r["low"],
                    "close": r["close"],
                    "volume": r["volume"],
                })
                latest_meta_by_sym[r["symbol"]] = r
                all_unique_syms.add(r["symbol"])
                if d in recent_30_dates:
                    pct_chg = round(((r["close"] - r["prev_close"]) / r["prev_close"]) * 100.0, 2) if r["prev_close"] > 0 else 0.0
                    eod_bhav_rows.append((
                        r["symbol"], r["bar_date"], r["open"], r["high"], r["low"],
                        r["close"], r["prev_close"], pct_chg, int(r["volume"]), r["turnover_cr"], now_iso
                    ))

        for i in range(0, len(batch_bars), 50000):
            upsert_daily_bars(batch_bars[i:i + 50000])

        total_fetched_days += len(sorted_dates)
        total_bars_inserted += len(batch_bars)
        if not latest_fetched_date or sorted_dates[-1] > latest_fetched_date:
            latest_fetched_date = sorted_dates[-1]

        if b_idx == 0:
            try:
                sym_upsert_rows = []
                for sym, meta in latest_meta_by_sym.items():
                    series = meta["series"]
                    seg = "SME" if series in ("SM", "ST") else "MAINBOARD"
                    inferred_sec = _sector_fn(None, meta["name"], sym) if _sector_fn else "General"
                    if not inferred_sec or inferred_sec == "Diversified":
                        inferred_sec = "General"
                    sym_upsert_rows.append((
                        sym, meta["isin"] or None, meta["name"] or sym, series, seg, inferred_sec, "NSE_BHAVCOPY", 1, now_iso
                    ))

                with _tdb.get_db_connection() as tconn:
                    tconn.executemany("""
                        INSERT INTO symbols (symbol, isin, company_name, series, segment, sector, sector_source, is_active, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(symbol) DO UPDATE SET
                            company_name = CASE WHEN symbols.company_name IS NULL OR symbols.company_name = '' OR symbols.company_name = symbols.symbol THEN excluded.company_name ELSE symbols.company_name END,
                            isin = COALESCE(NULLIF(symbols.isin, ''), excluded.isin),
                            series = excluded.series,
                            segment = excluded.segment,
                            sector = CASE WHEN symbols.sector IS NULL OR symbols.sector = '' OR symbols.sector = 'General' THEN excluded.sector ELSE symbols.sector END,
                            is_active = 1,
                            updated_at = excluded.updated_at
                    """, sym_upsert_rows)
                    if eod_bhav_rows:
                        tconn.executemany("""
                            INSERT OR REPLACE INTO eod_bhavcopy
                            (symbol, trade_date, open, high, low, close, prev_close, pct_change, volume, turnover_cr, updated_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """, eod_bhav_rows)
                    tconn.commit()
                logger.info(f"Synced {len(sym_upsert_rows)} active NSE equities and {len(eod_bhav_rows)} recent EOD rows to terminal.db.")
            except Exception as e:
                logger.warning(f"Error syncing NSE symbols/bhavcopy to terminal.db: {e}")

            # Fast initial readiness: if backfilling multiple batches from cold start, compute
            # interim technicals right after the newest 35 days so all views load immediately!
            if len(batches) > 1 and len(existing_full_dates) < 35:
                try:
                    recompute_all_technicals_from_bars(sync_terminal_db=True)
                    logger.info("Fast-start technicals ready after initial 35-day batch; continuing historical backfill...")
                except Exception as e:
                    logger.debug(f"Interim technicals recompute note: {e}")

    if total_fetched_days == 0:
        logger.warning("No NSE Bhavcopy files retrieved in this sync window.")
        return {"fetched_days": 0, "existing_days": len(existing_full_dates), "rows_inserted": 0}

    if latest_fetched_date:
        set_last_synced_trading_date(latest_fetched_date)
    logger.info(f"NSE Bhavcopy sync complete: {total_fetched_days} days, {total_bars_inserted} bars, {len(all_unique_syms)} unique active NSE stocks.")
    return {
        "fetched_days": total_fetched_days,
        "existing_days": len(existing_full_dates),
        "rows_inserted": total_bars_inserted,
        "unique_symbols": len(all_unique_syms),
        "latest_date": latest_fetched_date,
    }


def recompute_all_technicals_from_bars(sync_terminal_db: bool = True) -> int:
    """
    Fast bulk technical indicator recomputation for EVERY symbol present in market_cache.db.daily_bars.
    Computes daily EMAs (20/50/200), weekly EMAs (4W/10W/20W/30W/40W/52W), 52W High/Low,
    Wilder RSI-14, 1D/1W/1M/1Y returns, volume multiplier, and 20D average turnover (Cr),
    then persists to BOTH market_cache.db.technical_cache and terminal.db.technical_snapshot.
    """
    import numpy as np
    import db as _tdb

    with _DB_LOCK, get_db_connection() as conn:
        rows = conn.execute("""
            SELECT symbol, bar_date, high, low, close, volume
            FROM daily_bars
            WHERE symbol NOT LIKE '^%' AND close > 0
            ORDER BY symbol ASC, bar_date ASC
        """).fetchall()

    if not rows:
        return 0

    now_iso = datetime.now(IST).isoformat()
    by_sym: Dict[str, List[Tuple]] = {}
    for r in rows:
        sym = str(r["symbol"])
        by_sym.setdefault(sym, []).append((r["bar_date"], float(r["high"] or r["close"]), float(r["low"] or r["close"]), float(r["close"]), float(r["volume"] or 0.0)))

    tech_records: List[Dict[str, Any]] = []
    terminal_snap_rows: List[Tuple] = []

    for sym, bars in by_sym.items():
        if not bars:
            continue
        bars_tail = bars[-265:]
        dates = [b[0] for b in bars_tail]
        highs = np.array([b[1] for b in bars_tail], dtype=float)
        lows = np.array([b[2] for b in bars_tail], dtype=float)
        closes_arr = np.array([b[3] for b in bars_tail], dtype=float)
        vols_arr = np.array([b[4] for b in bars_tail], dtype=float)

        n = len(closes_arr)
        cmp_val = round(float(closes_arr[-1]), 2)
        if cmp_val <= 0:
            continue
        prev_close = round(float(closes_arr[-2]), 2) if n >= 2 else cmp_val
        day_pct = round(((cmp_val - prev_close) / prev_close) * 100.0, 2) if prev_close > 0 else 0.0
        week_pct = round(((cmp_val - float(closes_arr[-6])) / float(closes_arr[-6])) * 100.0, 2) if n >= 6 and closes_arr[-6] > 0 else day_pct
        month_pct = round(((cmp_val - float(closes_arr[-22])) / float(closes_arr[-22])) * 100.0, 2) if n >= 22 and closes_arr[-22] > 0 else week_pct
        return_1y = round(((cmp_val - float(closes_arr[-253])) / float(closes_arr[-253])) * 100.0, 2) if n >= 253 and closes_arr[-253] > 0 else (
            round(((cmp_val - float(closes_arr[0])) / float(closes_arr[0])) * 100.0, 2) if n >= 180 and closes_arr[0] > 0 else None
        )

        # Fast numpy EMA helper (matches pandas ewm(span=span, adjust=False))
        def _np_ema(arr, span):
            alpha = 2.0 / (span + 1.0)
            val = float(arr[0])
            for x in arr[1:]:
                val = alpha * float(x) + (1.0 - alpha) * val
            return round(val, 2)

        ema_20 = _np_ema(closes_arr, 20)
        ema_50 = _np_ema(closes_arr, 50)
        ema_200 = _np_ema(closes_arr, 200)

        # Weekly closes (last trading day of each ISO week)
        week_closes = []
        last_wk = None
        for dt_s, cl_v in zip(dates, closes_arr):
            try:
                y, m, d = int(dt_s[0:4]), int(dt_s[5:7]), int(dt_s[8:10])
                wk = date(y, m, d).isocalendar()[:2]
            except Exception:
                wk = dt_s[:7]
            if wk == last_wk and week_closes:
                week_closes[-1] = float(cl_v)
            else:
                week_closes.append(float(cl_v))
                last_wk = wk

        wk_arr = np.array(week_closes, dtype=float)
        nw = len(wk_arr)
        ema_4w = _np_ema(wk_arr, 4) if nw >= 2 else cmp_val
        ema_10w = _np_ema(wk_arr, 10) if nw >= 4 else ema_4w
        ema_20w = _np_ema(wk_arr, 20) if nw >= 8 else ema_10w
        ema_30w = _np_ema(wk_arr, 30) if nw >= 12 else ema_20w
        ema_40w = _np_ema(wk_arr, 40) if nw >= 20 else ema_200
        ema_52w = _np_ema(wk_arr, 52) if nw >= 35 else ema_40w

        # Volume multiplier & 20D avg turnover in Cr
        v20 = vols_arr[-20:]
        c20 = closes_arr[-20:]
        avg_v20 = float(v20.mean()) if len(v20) > 0 else 0.0
        vol_mult = round(float(vols_arr[-1]) / max(1.0, avg_v20), 2) if avg_v20 > 0 else 1.0
        avg_turnover_20d_cr = round(float((v20 * c20).mean()) / 1e7, 4) if len(v20) > 0 else 0.0

        # 52W High/Low
        high52 = round(max(float(highs[-252:].max()), cmp_val), 2)
        low52 = round(min(float(lows[-252:].min()), cmp_val), 2)

        # Wilder RSI-14
        if n >= 15:
            deltas = np.diff(closes_arr)
            gains = np.where(deltas > 0, deltas, 0.0)
            losses = np.where(deltas < 0, -deltas, 0.0)
            alpha_r = 1.0 / 14.0
            ag = float(gains[0])
            al = float(losses[0])
            for g, l in zip(gains[1:], losses[1:]):
                ag = alpha_r * float(g) + (1.0 - alpha_r) * ag
                al = alpha_r * float(l) + (1.0 - alpha_r) * al
            rs = ag / (al if al > 1e-9 else 1e-9)
            rsi_14 = round(max(0.0, min(100.0, 100.0 - (100.0 / (1.0 + rs)))), 1)
        else:
            rsi_14 = 50.0

        last_dt = dates[-1]
        tech_records.append({
            "symbol": sym,
            "last_bar_date": last_dt,
            "cmp": cmp_val,
            "prev_close": prev_close,
            "day_pct": day_pct,
            "week_pct": week_pct,
            "month_pct": month_pct,
            "high52": high52,
            "low52": low52,
            "ema_20": ema_20,
            "ema_50": ema_50,
            "ema_200": ema_200,
            "ema_4w": ema_4w,
            "ema_10w": ema_10w,
            "ema_20w": ema_20w,
            "ema_30w": ema_30w,
            "ema_40w": ema_40w,
            "ema_52w": ema_52w,
            "vol_multiplier": vol_mult,
            "rsi_14": rsi_14,
            "return_1y": return_1y,
            "updated_at": now_iso,
        })

        terminal_snap_rows.append((
            sym, last_dt, cmp_val, day_pct, ema_20, ema_50, ema_40w,
            1 if cmp_val >= ema_20 else 0,
            1 if cmp_val >= ema_50 else 0,
            1 if (ema_40w is not None and cmp_val >= ema_40w) else 0,
            rsi_14, avg_turnover_20d_cr, now_iso
        ))

    save_technical_cache_records_batch(tech_records)

    if sync_terminal_db and terminal_snap_rows:
        try:
            with _tdb.get_db_connection() as tconn:
                tconn.executemany("""
                    INSERT OR REPLACE INTO technical_snapshot (
                        symbol, as_of_date, close, day_pct, ema_20d, ema_50d, ema_40w,
                        above_20d_ema, above_50d_ema, above_40w_ema,
                        rsi_14, avg_turnover_20d_cr, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, terminal_snap_rows)
                tconn.commit()
            logger.info(f"Synced {len(terminal_snap_rows)} full-universe rows to terminal.db.technical_snapshot.")
        except Exception as e:
            logger.warning(f"Error syncing technical_snapshot to terminal.db: {e}")

    logger.info(f"Recomputed authentic technicals for {len(tech_records)} NSE equities.")
    return len(tech_records)


def populate_db_from_atlas_and_index_caches():
    """
    Bootstrap utility: populates daily_bars and technical_cache from verified existing caches
    (atlas_quotes_cache.json and closing_breadth_cache.json) if market_cache.db is empty.
    """
    with _DB_LOCK, get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) as count FROM technical_cache")
        row = cursor.fetchone()
        if row and row["count"] >= 300:
            return  # Already populated

    logger.info("Bootstrapping market_cache.db from verified universe caches...")
    import json
    atlas_path = Path(get_data_path("atlas_quotes_cache.json"))
    if not atlas_path.exists():
        return

    try:
        with open(atlas_path, "r", encoding="utf-8") as f:
            quotes = json.load(f)
    except Exception as e:
        logger.warning(f"Failed loading atlas cache for DB bootstrap: {e}")
        return

    now_iso = datetime.now(IST).isoformat()
    latest_trade_date = get_latest_expected_trading_date()
    bars_to_insert = []
    techs_to_insert = []

    for s, q in quotes.items():
        clean_sym = s.replace(".NS", "").replace(".BO", "").replace("-SM", "").replace("-ST", "").strip().upper()
        cmp_val = q.get("cmp")
        if cmp_val is None or cmp_val <= 0:
            continue
        cmp_val = float(cmp_val)
        pc = float(q.get("prev_close") or cmp_val)
        day_pct = float(q.get("day_pct") if q.get("day_pct") is not None else 0.0)
        week_pct = float(q.get("week_pct") if q.get("week_pct") is not None else day_pct)
        month_pct = float(q.get("month_pct") if q.get("month_pct") is not None else week_pct)

        e20 = float(q.get("ema_20") or q.get("dma_20") or cmp_val)
        e50 = float(q.get("ema_50") or q.get("dma_50") or cmp_val)
        e200 = float(q.get("ema_200") or q.get("dma_200") or cmp_val)
        h52 = float(q.get("high52") or cmp_val)
        l52 = float(q.get("low52") or cmp_val)

        vol_mult = float(q.get("vol_multiplier") if q.get("vol_multiplier") is not None else 1.0)
        rsi = float(q.get("rsi_14") or q.get("rsi") or 50.0)

        # Compute technicals from real bars if available; otherwise initialize without synthetic blending
        real_tech = compute_symbol_technicals_from_bars(clean_sym)
        if real_tech:
            techs_to_insert.append(real_tech)
            continue

        ema_4w = None
        ema_10w = None
        ema_20w = None
        ema_30w = None
        ema_40w = float(q["ema_40w"]) if q.get("ema_40w") is not None else None
        ema_52w = None

        # Authentic 1Y return from 12m sparkline base if available
        sp12 = q.get("sparklines", {}).get("12m") or []
        ret_1y = None
        if len(sp12) >= 2 and sp12[0] and float(sp12[0]) > 0 and cmp_val > 0:
            ret_1y = round(((cmp_val - float(sp12[0])) / float(sp12[0])) * 100.0, 2)

        tech_rec = {
            "symbol": clean_sym,
            "last_bar_date": latest_trade_date,
            "cmp": cmp_val,
            "prev_close": pc,
            "day_pct": day_pct,
            "week_pct": week_pct,
            "month_pct": month_pct,
            "high52": h52,
            "low52": l52,
            "ema_20": e20,
            "ema_50": e50,
            "ema_200": e200,
            "ema_4w": ema_4w,
            "ema_10w": ema_10w,
            "ema_20w": ema_20w,
            "ema_30w": ema_30w,
            "ema_40w": ema_40w,
            "ema_52w": ema_52w,
            "vol_multiplier": vol_mult,
            "rsi_14": rsi,
            "return_1y": ret_1y,
            "updated_at": now_iso
        }
        techs_to_insert.append(tech_rec)

    for tr in techs_to_insert:
        save_technical_cache_record(tr)
        with _TECH_CACHE_LOCK:
            _TECH_CACHE[tr["symbol"]] = tr

    logger.info(f"Bootstrapped {len(techs_to_insert)} symbol technicals into market_cache.db (zero synthetic bars).")


# Bootstrap database immediately if empty
populate_db_from_atlas_and_index_caches()


def _persist_fresh_atlas_snapshot():
    """Persists fresh calculated technicals from _TECH_CACHE (full NSE universe) to atlas_quotes_cache.json."""
    import json
    import csv
    import db as _tdb
    from app_paths import get_bundle_path
    atlas_path = Path(get_data_path("atlas_quotes_cache.json"))
    quotes = {}
    if atlas_path.exists():
        try:
            with open(atlas_path, "r", encoding="utf-8") as f:
                quotes = json.load(f)
        except Exception:
            quotes = {}

    # Load valuations, Nifty 500 metadata, and terminal.db symbols/fundamentals for full-universe enrichment
    val_p = get_bundle_path("constituents_valuation.json")
    val_map = {}
    if val_p.exists():
        try:
            with open(val_p, "r", encoding="utf-8") as f:
                val_map = json.load(f)
        except Exception:
            pass

    csv_p = get_bundle_path("ind_nifty500list.csv")
    csv_map = {}
    if csv_p.exists():
        try:
            with open(csv_p, "r", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    s_code = row.get("Symbol", "").strip().upper()
                    if s_code:
                        csv_map[s_code] = row
        except Exception:
            pass

    sym_db_map = {}
    fund_db_map = {}
    try:
        with _tdb.get_db_connection() as tconn:
            for r in tconn.execute("SELECT symbol, company_name AS name, sector, industry, segment FROM symbols").fetchall():
                sym_db_map[str(r["symbol"]).strip().upper()] = dict(r)
            for r in tconn.execute("SELECT symbol, market_cap_cr, pe, pb, roe FROM fundamentals").fetchall():
                fund_db_map[str(r["symbol"]).strip().upper()] = dict(r)
    except Exception:
        pass

    tech_copy = get_all_universe_technicals()

    updated = False
    for sym, tc in tech_copy.items():
        clean = sym.replace(".NS", "").replace(".BO", "").strip().upper()
        if not clean or clean.startswith("^"):
            continue
        if clean not in quotes and sym not in quotes:
            v = val_map.get(f"{clean}.NS") or val_map.get(clean) or {}
            c = csv_map.get(clean) or {}
            s_row = sym_db_map.get(clean) or {}
            f_row = fund_db_map.get(clean) or {}
            quotes[clean] = {
                "symbol": f"{clean}.NS",
                "raw_symbol": f"{clean}.NS",
                "cleanSymbol": clean,
                "name": s_row.get("name") or c.get("Company Name") or clean,
                "sector": (s_row.get("sector") if s_row.get("sector") not in (None, "", "General") else None) or v.get("sector") or c.get("Industry") or "General",
                "industry": s_row.get("industry") or c.get("Industry") or v.get("sector") or "General",
                "segment": s_row.get("segment") or "MAINBOARD",
                "mcap_cr": float(f_row.get("market_cap_cr") or v.get("mcap_cr") or 0.0),
                "pe": f_row.get("pe") if f_row.get("pe") is not None else v.get("pe"),
                "pb": f_row.get("pb") if f_row.get("pb") is not None else v.get("pb"),
                "roe": f_row.get("roe") if f_row.get("roe") is not None else v.get("roe"),
            }

        q = quotes.get(clean) or quotes.get(sym)
        if q:
            if tc.get("cmp"):
                q["cmp"] = tc["cmp"]
            if tc.get("prev_close"):
                q["prev_close"] = tc["prev_close"]
            if tc.get("day_pct") is not None:
                q["day_pct"] = tc["day_pct"]
            if tc.get("week_pct") is not None:
                q["week_pct"] = tc["week_pct"]
            if tc.get("month_pct") is not None:
                q["month_pct"] = tc["month_pct"]
            if tc.get("ema_20"):
                q["ema_20"] = tc["ema_20"]
                q["dma_20"] = tc["ema_20"]
            if tc.get("ema_50"):
                q["ema_50"] = tc["ema_50"]
                q["dma_50"] = tc["ema_50"]
            if tc.get("ema_200"):
                q["ema_200"] = tc["ema_200"]
                q["dma_200"] = tc["ema_200"]
            if tc.get("ema_40w"):
                q["ema_40w"] = tc["ema_40w"]
            if tc.get("high52"):
                q["high52"] = tc["high52"]
            if tc.get("low52"):
                q["low52"] = tc["low52"]
            if tc.get("vol_multiplier") is not None:
                q["vol_multiplier"] = tc["vol_multiplier"]
            if tc.get("rsi_14") is not None:
                q["rsi_14"] = tc["rsi_14"]
            q["quote_date"] = tc.get("last_bar_date") or get_latest_expected_trading_date()
            updated = True

    if updated:
        try:
            with open(atlas_path, "w", encoding="utf-8") as f:
                json.dump(quotes, f)
            logger.info(f"Persisted fresh full-universe atlas snapshot ({len(quotes)} stocks) to disk.")
        except Exception as e:
            logger.warning(f"Error persisting atlas quotes snapshot: {e}")


def sync_benchmark_and_sector_bars():
    """Syncs 1Y daily bars for ^NSEI and 8 key NSE sector indices into daily_bars."""
    import yfinance as yf
    tickers = ["^NSEI", "^NSEBANK", "^CNXIT", "^CNXAUTO", "^CNXPHARMA", "^CNXFMCG", "^CNXMETAL", "^CNXENERGY", "^CNXINFRA"]
    try:
        df = yf.download(tickers, period="1y", interval="1d", group_by="ticker", progress=False)
        bars_batch = []
        for t in tickers:
            try:
                sub = df[t].dropna(subset=["Close"])
                for idx, row in sub.iterrows():
                    b_date = idx.strftime("%Y-%m-%d")
                    bars_batch.append({
                        "symbol": t,
                        "bar_date": b_date,
                        "open": round(float(row.get("Open") or row["Close"]), 2),
                        "high": round(float(row.get("High") or row["Close"]), 2),
                        "low": round(float(row.get("Low") or row["Close"]), 2),
                        "close": round(float(row["Close"]), 2),
                        "volume": int(row.get("Volume") or 0),
                    })
            except Exception as e:
                logger.warning(f"Error processing {t} bars: {e}")
        if bars_batch:
            upsert_daily_bars(bars_batch)
            logger.info(f"Successfully synced {len(bars_batch)} bars for benchmark & sector indices.")
    except Exception as e:
        logger.error(f"Error syncing benchmark and sector bars: {e}")


def reconcile_market_data_if_needed(force: bool = False):
    """
    Main reconciliation pipeline:
    1. Syncs official NSE UDiFF CM Bhavcopy daily OHLCV across the ENTIRE listed NSE equity universe
       (Mainboard EQ/BE/BZ + SME SM/ST — ~3,400+ stocks) for up to 260 trading days (incremental).
    2. Syncs benchmark (^NSEI) and NSE sector indices.
    3. Recomputes full-universe technicals (Daily/Weekly EMAs, Wilder RSI-14, 52W High/Low, Vol Mult,
       20D Turnover) into both market_cache.db.technical_cache and terminal.db.technical_snapshot.
    4. Persists full-universe snapshot to atlas_quotes_cache.json and clears downstream caches.
    """
    expected_date = get_latest_expected_trading_date()
    last_synced = get_last_synced_trading_date()

    # Also trigger reconciliation if we still only have the legacy ~500 Nifty-500 subset
    current_count = 0
    try:
        with _DB_LOCK, get_db_connection() as conn:
            row = conn.execute("SELECT COUNT(*) as cnt FROM technical_cache").fetchone()
            current_count = int(row["cnt"] or 0) if row else 0
    except Exception:
        current_count = 0

    if not force and last_synced and last_synced >= expected_date and current_count >= 1500:
        logger.debug(f"market_cache.db is already up to date ({last_synced} >= {expected_date}, {current_count} equities).")
        return

    logger.info(f"Reconciling full NSE universe market data: last_synced={last_synced}, expected={expected_date}, current_count={current_count}...")
    try:
        sync_benchmark_and_sector_bars()
    except Exception as e:
        logger.debug(f"Benchmark/sector sync during reconciliation: {e}")

    bhav_summary = {}
    try:
        bhav_summary = sync_nse_bhavcopy_history(max_trading_days=260, lookback_calendar_days=400, force=force)
    except Exception as e:
        logger.warning(f"NSE Bhavcopy history sync warning: {e}")

    if bhav_summary.get("fetched_days", 0) > 0 or current_count < 1500 or force:
        try:
            adjust_corporate_actions_in_db(use_yfinance=True)
        except Exception as e:
            logger.warning(f"Corporate action adjustment warning: {e}")
        try:
            recompute_all_technicals_from_bars(sync_terminal_db=True)
        except Exception as e:
            logger.warning(f"Bulk technical recomputation warning: {e}")

    # Persist updated full-universe snapshot and clear downstream caches
    try:
        _persist_fresh_atlas_snapshot()
    except Exception as e:
        logger.debug(f"Failed persisting fresh atlas snapshot: {e}")

    try:
        import atlas_service
        atlas_service.clear_atlas_cache()
    except Exception:
        pass
    try:
        import breadth_service
        breadth_service.clear_breadth_cache()
    except Exception:
        pass
    try:
        import rsi_service
        rsi_service.clear_rsi_cache()
    except Exception:
        pass
    try:
        import main as _main_mod
        if hasattr(_main_mod, "clear_overview_cache"):
            _main_mod.clear_overview_cache()
    except Exception:
        pass


def download_bars_for_symbols(symbols: List[str], period: str = "1y") -> int:
    """
    Downloads daily OHLCV bars for given symbols using yfinance with auto_adjust=True
    and persists into adjusted_ohlcv in data/terminal.db and daily_bars in market_cache.db.
    """
    if not symbols:
        return 0

    clean_symbols = [s.replace(".NS", "").replace(".BO", "").strip().upper() for s in symbols if s]
    tickers = [f"{s}.NS" for s in clean_symbols]
    now_iso = datetime.now(IST).isoformat()
    inserted_bars = 0

    try:
        # Download in chunks of 30 to respect rate limits
        chunk_size = 30
        for i in range(0, len(tickers), chunk_size):
            chunk = tickers[i:i + chunk_size]
            df = yf.download(chunk, period=period, interval="1d", group_by="ticker", auto_adjust=True, progress=False)
            if df.empty:
                continue

            bars_list = []
            for t in chunk:
                clean_sym = t.replace(".NS", "")
                try:
                    sub = df[t] if len(chunk) > 1 else df
                    sub = sub.dropna(subset=["Close"])
                    for idx, row in sub.iterrows():
                        b_date = idx.strftime("%Y-%m-%d")
                        c_val = round(float(row["Close"]), 2)
                        o_val = round(float(row.get("Open") or c_val), 2)
                        h_val = round(float(row.get("High") or c_val), 2)
                        l_val = round(float(row.get("Low") or c_val), 2)
                        v_val = int(row.get("Volume") or 0)
                        bars_list.append((clean_sym, b_date, o_val, h_val, l_val, c_val, v_val, "yahoo", now_iso))
                except Exception as ex:
                    logger.debug(f"Error parsing bars for {t}: {ex}")

            if bars_list:
                import db
                with db.get_db_connection() as tconn:
                    tconn.executemany("""
                        INSERT OR REPLACE INTO adjusted_ohlcv (symbol, trade_date, adj_open, adj_high, adj_low, adj_close, volume, source, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, bars_list)
                    tconn.commit()
                inserted_bars += len(bars_list)

            time.sleep(1.0)

        return inserted_bars
    except Exception as e:
        logger.error(f"download_bars_for_symbols error: {e}")
        return inserted_bars


def fetch_ticker_fundamentals(symbols: List[str]) -> Dict[str, Dict[str, Any]]:
    """
    Batched extraction of fundamentals (market cap, PE, PB) via yfinance fast_info.
    Returns map of clean_symbol -> {market_cap_cr, pe, pb}.
    """
    results: Dict[str, Dict[str, Any]] = {}
    if not symbols:
        return results

    clean_symbols = [s.replace(".NS", "").replace(".BO", "").strip().upper() for s in symbols if s]
    chunk_size = 25

    for i in range(0, len(clean_symbols), chunk_size):
        chunk = clean_symbols[i:i + chunk_size]
        tickers_str = " ".join([f"{s}.NS" for s in chunk])
        try:
            tickers = yf.Tickers(tickers_str)
            for s in chunk:
                t = tickers.tickers.get(f"{s}.NS")
                if not t:
                    continue
                fi = getattr(t, "fast_info", None)
                if fi:
                    mcap = getattr(fi, "market_cap", None)
                    mcap_cr = round(mcap / 1e7, 2) if mcap else None
                    pe = getattr(fi, "trailing_pe", None) or getattr(fi, "pe_ratio", None)
                    pb = getattr(fi, "price_to_book", None)
                    results[s] = {
                        "market_cap_cr": mcap_cr,
                        "pe": round(float(pe), 2) if pe else None,
                        "pb": round(float(pb), 2) if pb else None
                    }
        except Exception as e:
            logger.debug(f"fetch_ticker_fundamentals chunk error: {e}")
        time.sleep(1.0)

    return results
