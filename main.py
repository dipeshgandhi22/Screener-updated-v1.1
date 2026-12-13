
"""
Indian Stock Screener - FastAPI Web Server
Serves REST API and modern open-source financial terminal for Indian equities.
"""

import os
import sys
import json
import time
import signal
import logging
import threading
from datetime import datetime
from typing import Optional, List, Dict, Any
from fastapi import FastAPI, Query, HTTPException, BackgroundTasks, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
import network_trust
network_trust.configure_corporate_network()
import yfinance as yf
import system_service
import user_prefs
from response_cache import response_cache

logger = logging.getLogger("main")


def build_freshness_meta(
    source: str,
    as_of: Optional[str] = None,
    freshness: str = "unknown",
    warnings: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Builds a standardized API freshness & provenance metadata block."""
    return {
        "source": source,
        "as_of": as_of,
        "fetched_at": datetime.now().isoformat(),
        "freshness": freshness,
        "warnings": list(warnings or []),
    }

from aliases import POPULAR_INDIAN_STOCKS
from search_service import search_stocks
from data_service import (
    get_stock_details,
    get_chart_data,
    get_peer_comparison_data,
    normalize_symbol,
    resolve_peer_symbol,
    flush_data_cache,
)
from watchlist_service import (
    get_all_watchlists_meta,
    create_watchlist,
    update_watchlist,
    delete_watchlist,
    add_symbol_to_watchlist,
    remove_symbol_from_watchlist,
    fetch_watchlist_quotes,
    load_watchlists,
    compute_watchlist_index,
    get_all_watchlists_comparison,
    reorder_watchlists,
    bulk_add_symbols_to_watchlist,
    extract_symbols_from_upload,
    get_custom_indexes_intelligence,
)
import portfolio_service
from filings_service import (
    get_all_filings,
    get_watchlist_filings,
    get_symbol_filings,
)
from deals_service import (
    get_deals_for_symbol,
    get_recent_market_deals,
    get_market_deals_filtered,
    get_tracked_entity_trades,
    get_tracked_entities,
    add_tracked_entity,
    remove_tracked_entity,
    sync_exchange_deals,
    get_deals_summary_stats,
    backfill_historical_exchange_deals,
    get_deal_coverage_summary,
)
from results_service import (
    get_recent_results_widgets,
    extract_widget_for_stock,
    query_results_screener,
    init_results_db,
    get_all_listed_quarterly_results,
)
import breadth_service
import rsi_service
import ready_scanners_service
import custom_sector_service
from index_service import (
    get_index_ticker_data,
    get_all_indices_tracker_data,
    get_index_detail_page_data,
    get_index_breadth_summary,
)
from quote_service import (
    get_market_status,
    is_indian_market_open,
    get_live_quote,
    get_live_quotes_batch,
    flush_quote_cache,
    set_special_session_override,
    get_snapshot_version,
    get_all_cached_quotes_dict,
    get_index_snapshot,
    get_exchange_movers_snapshot,
    refresh_exchange_universe_snapshot,
)
from pydantic import BaseModel
from contextlib import asynccontextmanager
from fastapi.responses import StreamingResponse
import asyncio

class AddEntityRequest(BaseModel):
    name: str
    category: Optional[str] = "Super Investor"
    description: Optional[str] = ""

from app_paths import get_bundle_path, get_data_path

BASE_DIR = str(get_bundle_path(""))
STATIC_DIR = str(get_bundle_path("static"))

_MARKET_LOOP_RUNNING = True

async def _realtime_market_loop():
    logger.info("Starting investor market synchronization background loop (15-minute interval + 30-minute quarterly results sync).")
    eod_done_date = None
    last_results_sync_ts = 0.0
    loop = asyncio.get_running_loop()

    # Register hook so whenever quarterly results ingest new filings, downstream Overview & analytics refresh cleanly
    try:
        import results_service
        def _on_results_updated(new_count: int = 0):
            if new_count > 0:
                logger.info(f"Quarterly results updated (+{new_count} items); scheduling background Overview snapshot refresh.")
                try:
                    _queue_overview_refresh(force_refresh=False)
                except Exception:
                    pass
        results_service.register_results_updated_hook(_on_results_updated)
    except Exception as e:
        logger.debug(f"Results hook registration warning: {e}")

    # Initial snapshot warmup & market data reconciliation if behind
    try:
        import sync_pipeline
        if sync_pipeline.get_bootstrap_status().get("state") == "running":
            logger.info("Skipping startup reconciliation while first-run bootstrap is running.")
        else:
            import market_data_engine
            last_sync = market_data_engine.get_last_synced_trading_date()
            expected = market_data_engine.get_latest_expected_trading_date()
            if not last_sync or last_sync < expected:
                logger.info(f"Startup reconciliation needed: {last_sync} < {expected}")
                await loop.run_in_executor(None, market_data_engine.reconcile_market_data_if_needed)
    except Exception as e:
        logger.debug(f"Initial market data reconciliation: {e}")

    try:
        import overview_visuals_service
        await loop.run_in_executor(None, overview_visuals_service.sync_eod_sector_movements, False)
    except Exception as e:
        logger.debug(f"Initial sector movement sync: {e}")

    try:
        await loop.run_in_executor(None, refresh_exchange_universe_snapshot)
    except Exception as e:
        logger.debug(f"Initial universe snapshot refresh: {e}")

    # Kick off initial non-blocking quarterly results auto-sync so freshly announced earnings populate immediately
    try:
        import sync_pipeline
        if sync_pipeline.get_bootstrap_status().get("state") != "running":
            import results_service
            results_service.trigger_background_results_refresh(force=True)
            last_results_sync_ts = time.time()
    except Exception as e:
        logger.debug(f"Initial quarterly results auto-sync: {e}")

    while _MARKET_LOOP_RUNNING:
        try:
            from zoneinfo import ZoneInfo
            mkt_status = get_market_status()
            now_dt = datetime.now(ZoneInfo("Asia/Kolkata"))
            today_str = now_dt.strftime("%Y-%m-%d")

            # Auto-refresh quarterly results every 30 minutes during active IST market & post-market filing hours (08:00-23:00 IST)
            now_epoch = time.time()
            if 8 <= now_dt.hour <= 23 and (now_epoch - last_results_sync_ts) >= 1800:
                try:
                    import sync_pipeline
                    if sync_pipeline.get_bootstrap_status().get("state") != "running":
                        import results_service
                        if results_service.trigger_background_results_refresh():
                            logger.info("Scheduled 30-minute background quarterly results auto-refresh triggered.")
                        last_results_sync_ts = now_epoch
                except Exception as e:
                    logger.debug(f"Scheduled quarterly results auto-sync warning: {e}")

            if mkt_status["is_open"]:
                eod_done_date = None
                await loop.run_in_executor(None, refresh_exchange_universe_snapshot)
                # Investor-grade 15-minute cadence during active market hours
                await asyncio.sleep(900.0)
            else:
                # EOD pass executes once per day strictly after 16:00 IST
                if now_dt.hour >= 16 and eod_done_date != today_str:
                    logger.info("Executing EOD reconciliation pass (post-16:00 IST).")
                    await loop.run_in_executor(None, refresh_exchange_universe_snapshot)
                    try:
                        import sync_pipeline
                        if sync_pipeline.get_bootstrap_status().get("state") != "running":
                            import market_data_engine
                            await loop.run_in_executor(None, market_data_engine.reconcile_market_data_if_needed)
                    except Exception as e:
                        logger.debug(f"EOD market data reconciliation: {e}")
                    try:
                        import overview_visuals_service
                        await loop.run_in_executor(None, overview_visuals_service.sync_eod_sector_movements, True)
                    except Exception as e:
                        logger.debug(f"EOD sector movement sync: {e}")
                    try:
                        import results_service
                        results_service.trigger_background_results_refresh(force=True)
                        last_results_sync_ts = time.time()
                    except Exception as e:
                        logger.debug(f"EOD quarterly results sync: {e}")
                    response_cache.invalidate()
                    eod_done_date = today_str
                await asyncio.sleep(60.0)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.debug(f"Error in _realtime_market_loop: {e}")
            await asyncio.sleep(30.0)


def _startup_warmup_worker():
    """
    Non-blocking background RAM pre-warmer executed immediately after uvicorn binds port 3000.
    Loads persisted disk snapshots into RAM and pre-serializes/pre-gzips heavy tab payloads
    so the very first browser request hits warm memory instead of cold disk/pandas compute.
    """
    try:
        # 1. Restore persisted overview snapshot into RAM first (<10ms)
        restored = _restore_overview_snapshot()

        # 1b. Immediately warm Custom Sector Taxonomy, Sector Tracker, and Quarterly Results (<0.1s from disk)
        try:
            custom_sector_service.ensure_custom_sector_map()
            response_cache.warm_key(
                "custom_sectors:taxonomy",
                lambda: custom_sector_service.get_taxonomy_payload(force_refresh=False),
            )
            response_cache.warm_key(
                "custom_sectors:tracker:equal",
                lambda: custom_sector_service.compute_sector_tracker(weighting="equal", force_refresh=False),
            )
            response_cache.warm_key(
                "custom_sectors:tracker:mcap",
                lambda: custom_sector_service.compute_sector_tracker(weighting="mcap", force_refresh=False),
            )
        except Exception as cs_exc:
            logger.warning(f"Custom sector warmup warning: {cs_exc}")

        response_cache.warm_key(
            "results:recent:5000",
            lambda: get_recent_results_widgets(limit=5000, force_refresh=False),
        )

        # 2. Pre-warm heavy analytical endpoints into pre-serialized gzip byte cache
        import atlas_service

        def _warm_atlas():
            data = atlas_service.get_atlas_analytics_data(force_refresh=False, universe="ALL_NSE_PLUS_SME")
            try:
                import market_data_engine
                last_sync_date = market_data_engine.get_last_synced_trading_date()
            except Exception:
                last_sync_date = None
            data["quotes_updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S IST")
            data["last_synced_at"] = last_sync_date or datetime.now().strftime("%Y-%m-%d")
            return data

        response_cache.warm_key(
            "breadth:ALL_NSE_PLUS_SME",
            lambda: _build_enriched_breadth_payload(universe="ALL_NSE_PLUS_SME", force_refresh=False),
        )
        response_cache.warm_key("atlas:ALL_NSE_PLUS_SME", _warm_atlas)
        response_cache.warm_key(
            "sector_ema_ts:40w:52",
            lambda: breadth_service.get_sector_ema_breadth_timeseries(ema_period="40w", weeks=52),
        )
        response_cache.warm_key(
            "rsi:ALL_NSE_PLUS_SME",
            lambda: _build_enriched_rsi_payload(universe="ALL_NSE_PLUS_SME", force_refresh=False),
        )
        response_cache.warm_key(
            "indices:tracker",
            lambda: get_all_indices_tracker_data(force_refresh=False),
        )
        response_cache.warm_key(
            "ready_scanners:ALL_NSE_PLUS_SME",
            lambda: ready_scanners_service.compute_ready_scanners(universe="ALL_NSE_PLUS_SME", force_refresh=False),
        )
        # Pre-warm multi-timeframe return leaderboards into RAM + disk cache
        try:
            overview_visuals_service.get_multi_timeframe_return_leaderboards(force_refresh=False)
        except Exception:
            pass

        # 3. Build overview snapshot if no persisted disk snapshot existed yet
        if not restored:
            _build_overview_summary(force_refresh=False)
        # 4. Gently backfill remaining uncached NSE Mainboard + SME shareholding patterns in background
        try:
            shareholding_service.trigger_background_shareholding_backfill(max_symbols=120)
        except Exception:
            pass
        logger.info("Startup RAM & gzip byte-cache warmup complete.")
    except Exception as e:
        logger.warning(f"Startup warmup worker warning: {e}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _MARKET_LOOP_RUNNING
    try:
        system_service.configure_file_logging()
        system_service.install_excepthook()
    except Exception as e:
        logger.warning(f"Startup logging initialization warning: {e}")

    try:
        import db
        db.init_db()
        import market_data_engine
        market_data_engine.init_db()
        import sync_pipeline
        if sync_pipeline.is_database_empty():
            sync_pipeline.start_bootstrap_async()
        else:
            sync_pipeline.mark_bootstrap_ready()
    except Exception as e:
        logger.warning(f"Startup DB/bootstrap initialization warning: {e}")

    # Launch non-blocking warmup thread so port 3000 opens immediately while RAM caches pre-load
    threading.Thread(target=_startup_warmup_worker, name="startup-ram-warmup", daemon=True).start()

    _MARKET_LOOP_RUNNING = True
    bg_task = asyncio.create_task(_realtime_market_loop())
    yield
    _MARKET_LOOP_RUNNING = False
    bg_task.cancel()
    try:
        await bg_task
    except asyncio.CancelledError:
        pass

app = FastAPI(
    title="Indian Stock Screener",
    description="Stock market screener application for Indian Equities powered directly by yfinance",
    version=system_service.get_version(),
    lifespan=lifespan
)


@app.exception_handler(Exception)
async def global_unhandled_exception_handler(request: Request, exc: Exception):
    """Log unhandled route exceptions safely without leaking user home paths."""
    system_service.record_crash(exc, context=f"{request.method} {request.url.path}")
    return JSONResponse(
        status_code=500,
        content={
            "detail": "Internal server error",
            "diagnostics_available": True,
        },
    )

# CORS middleware for personal/local access
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(GZipMiddleware, minimum_size=1000)


@app.api_route("/api/health", methods=["GET", "HEAD"])
def health_check():
    return {"status": "ok", "service": "Indian Stock Screener"}


@app.get("/api/popular")
def get_popular():
    """Returns curated popular Indian stocks across key sectors."""
    return POPULAR_INDIAN_STOCKS


@app.get("/api/index-ticker")
def get_index_ticker(index: str = Query("NIFTY", description="NIFTY or SENSEX")):
    """
    Returns live benchmark index quote and constituent stocks for real-time header ticker.
    """
    return get_index_ticker_data(index)


@app.get("/api/indices")
@app.get("/api/indices/tracker")
def get_indices_tracker(request: Request, force_refresh: bool = Query(False, description="Bypass cache and fetch latest")):
    """
    Returns comprehensive index tracker across all NSE & BSE indices:
    CMP, Day Change %, 1-Week %, 1-Month %, 1-Year %, Index P/E, Total Market Cap.
    """
    ttl = 60.0 if is_indian_market_open() else 300.0
    return response_cache.serve(
        request,
        "indices:tracker",
        lambda: get_all_indices_tracker_data(force_refresh=force_refresh),
        ttl_seconds=ttl,
        force_refresh=force_refresh,
    )


@app.get("/api/indices/{index_sym}/detail")
def get_index_detail(index_sym: str, force_refresh: bool = Query(False, description="Bypass cache")):
    """
    Returns complete dataset for dedicated Index Detail Page:
    - Index level, points move, 1W %, 1M %, 1Y %, 52W Range, multi-period sparklines
    - Advance / Decline market breadth
    - Composite fundamental multiples (Harmonic P/E, P/B, weighted EV/EBITDA, D/E, ROE, Mcap)
    - Full constituent stocks screener table with multi-period sparklines
    """
    clean = index_sym
    if not clean.startswith("^") and clean in ["NSEI", "BSESN", "NSEBANK", "CNXIT", "CNXPHARMA", "CNXAUTO"]:
        clean = f"^{clean}"
    return get_index_detail_page_data(clean, force_refresh=force_refresh)


@app.get("/api/index/{index_sym}")
@app.get("/api/index/{index_sym}/detail")
def get_index_alias(index_sym: str, force_refresh: bool = Query(False, description="Bypass cache")):
    clean = index_sym
    if not clean.startswith("^") and clean in ["NSEI", "BSESN", "NSEBANK", "CNXIT", "CNXPHARMA", "CNXAUTO"]:
        clean = f"^{clean}"
    return get_index_detail_page_data(clean, force_refresh=force_refresh)


@app.get("/api/search")
def search(q: str = Query("", description="Company name, brand, or NSE/BSE ticker")):
    """
    Autocomplete search endpoint:
    Searches 2,618+ NSE stocks + Indian aliases + live Yahoo Finance Indian equities.
    """
    results = search_stocks(q, limit=10)
    return results


@app.get("/api/market-status")
def api_market_status():
    """
    Returns live Indian stock market session status (NSE & BSE) in IST:
    is_open, session, label, time_ist, date_ist, and next event.
    """
    return get_market_status()


@app.post("/api/market-status/override")
def api_set_market_override(enabled: Optional[bool] = Query(None)):
    """
    Allows setting manual override for market open status (e.g. for Muhurat trading sessions).
    Pass enabled=true to force OPEN, false to force CLOSED, or omit to revert to schedule.
    """
    set_special_session_override(enabled)
    return get_market_status()


@app.get("/api/quote/{symbol}")
def api_live_quote(symbol: str, force: bool = Query(False, description="Bypass in-memory cache")):
    """
    Ultra-fast real-time quote for single stock/index (CMP, Change, %, High/Low, Volume).
    """
    try:
        res = get_live_quote(symbol, force_refresh=force)
        if isinstance(res, dict) and "meta" not in res:
            res["meta"] = build_freshness_meta(
                source="quote_service",
                as_of=res.get("timestamp") or res.get("as_of"),
                freshness=res.get("freshness", "live" if res.get("cmp") else "unavailable"),
            )
        return res
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


class BatchQuotesPayload(BaseModel):
    symbols: List[str]
    force: bool = False


@app.get("/api/quotes/batch")
def api_live_quotes_batch(
    symbols: str = Query(..., description="Comma-separated list of symbols (up to 100)"),
    force: bool = Query(False, description="Bypass in-memory cache")
):
    """
    High-efficiency batch quote endpoint for watchlists, portfolio, and active screener views.
    """
    sym_list = [s.strip() for s in symbols.split(",") if s.strip()]
    if not sym_list:
        return {"quotes": {}, "count": 0, "market_status": get_market_status()}
    try:
        return get_live_quotes_batch(sym_list, force_refresh=force)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/quotes/batch")
def api_live_quotes_batch_post(payload: BatchQuotesPayload):
    """
    High-efficiency POST batch quote endpoint for lazy quotes fetching (up to 100 symbols).
    """
    sym_list = [s.strip() for s in payload.symbols if s.strip()]
    if not sym_list:
        return {"quotes": {}, "count": 0, "market_status": get_market_status()}
    try:
        return get_live_quotes_batch(sym_list, force_refresh=payload.force)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/quotes/flush")
@app.get("/api/quotes/flush")
def flush_quotes_endpoint(symbol: Optional[str] = Query(None, description="Optional single symbol to flush, or all if omitted")):
    """
    Auto-flushes procurement caches for stock prices and details to guarantee zero stale price quotes.
    """
    try:
        q_count = flush_quote_cache(symbol)
        d_count = flush_data_cache(symbol)
        return {
            "status": "success",
            "message": f"Successfully flushed {q_count} quote entries and {d_count} stock details entries",
            "flushed_quotes": q_count,
            "flushed_details": d_count,
            "symbol": symbol or "ALL"
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/stock/{symbol}")
def get_stock(symbol: str, force_refresh: bool = Query(False, description="Bypass cache and fetch fresh live quotes")):
    """
    Fetches full Screener dataset for the specified Indian stock symbol.
    """
    try:
        data = get_stock_details(symbol, force_refresh=force_refresh)
        return data
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch stock details: {str(e)}")


@app.get("/api/chart/{symbol}")
def get_chart(symbol: str, period: str = Query("1y", description="Timeframe: 1mo, 3mo, 6mo, 1y, 3y, 5y, max")):
    """
    Returns historical price chart data with 50-DMA, 200-DMA, and Volume.
    """
    try:
        chart_data = get_chart_data(symbol, period=period)
        return chart_data
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch chart data: {str(e)}")


@app.get("/api/peers/{symbol}")
def get_peers(symbol: str, peers: Optional[str] = Query(None, description="Comma-separated peer symbols")):
    """
    Returns comparative table metrics for peers.
    """
    try:
        norm = resolve_peer_symbol(symbol)
        if peers:
            peer_list = [resolve_peer_symbol(p.strip()) for p in peers.split(",") if p.strip()]
        else:
            stock_data = get_stock_details(norm)
            peer_list = stock_data.get("peer_symbols", [])

        # Include the current stock in comparison as first row
        full_list = [norm] + [p for p in peer_list if p.upper() != norm.upper()]
        peers_data = get_peer_comparison_data(full_list)
        return peers_data
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch peers: {str(e)}")


@app.get("/api/resolve-peer")
def resolve_peer(q: str = Query("", description="Company name or ticker")):
    """Resolves any typed peer to an Indian ticker."""
    resolved = resolve_peer_symbol(q)
    return {"symbol": resolved, "query": q}


# ==========================================
# WATCHLIST API ENDPOINTS
# ==========================================

class CreateWatchlistRequest(BaseModel):
    name: str
    category: Optional[str] = "Custom"
    description: Optional[str] = ""
    symbols: Optional[List[str]] = []


class UpdateWatchlistRequest(BaseModel):
    name: Optional[str] = None
    category: Optional[str] = None
    description: Optional[str] = None
    symbols: Optional[List[str]] = None


class AddSymbolRequest(BaseModel):
    symbol: str
    qty: Optional[float] = 10.0
    avg_price: Optional[float] = None


class UpdateHoldingRequest(BaseModel):
    symbol: str
    qty: float
    avg_price: float


class AddTransactionRequest(BaseModel):
    symbol: str
    type: str = "BUY"
    qty: float
    price: float
    date: Optional[str] = None
    notes: Optional[str] = ""


class ReorderWatchlistsRequest(BaseModel):
    order: List[str]


@app.get("/api/watchlists")
def list_watchlists():
    """Returns list of user watchlists metadata."""
    return get_all_watchlists_meta()


@app.put("/api/watchlists/reorder")
def reorder_all_watchlists(payload: ReorderWatchlistsRequest):
    """Reorders user watchlists according to provided list of IDs."""
    success = reorder_watchlists(payload.order)
    if not success:
        raise HTTPException(status_code=500, detail="Failed to reorder watchlists")
    return {"status": "ok", "order": payload.order}


@app.post("/api/watchlists")
def new_watchlist(payload: CreateWatchlistRequest):
    """Creates a new user watchlist."""
    try:
        created = create_watchlist(
            name=payload.name,
            category=payload.category or "Custom",
            description=payload.description or "",
            symbols=payload.symbols or []
        )
        return created
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))


@app.put("/api/watchlists/{wl_id}")
def edit_watchlist(wl_id: str, payload: UpdateWatchlistRequest):
    """Updates a watchlist name, category, or symbols."""
    try:
        updated = update_watchlist(
            wl_id=wl_id,
            name=payload.name,
            category=payload.category,
            description=payload.description,
            symbols=payload.symbols
        )
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    if not updated:
        raise HTTPException(status_code=404, detail="Watchlist not found")
    return updated


@app.delete("/api/watchlists/{wl_id}")
def remove_watchlist(wl_id: str):
    """Deletes a watchlist."""
    success = delete_watchlist(wl_id)
    if not success:
        raise HTTPException(status_code=404, detail="Watchlist not found")
    return {"status": "deleted", "id": wl_id}


@app.get("/api/watchlists/comparison")
def get_watchlists_comparison_data(force_refresh: bool = Query(False, description="Bypass cache and recalculate")):
    """Returns comparative metrics, synthetic index levels, and sparklines across all saved watchlists."""
    return get_all_watchlists_comparison(force_refresh=force_refresh)


class BulkAddSymbolsRequest(BaseModel):
    symbols: Optional[List[str]] = None
    raw_text: Optional[str] = ""


class ExtractUploadRequest(BaseModel):
    filename: str
    content_base64: str


@app.post("/api/watchlists/{wl_id}/symbols/bulk")
def add_symbols_bulk_to_wl(wl_id: str, payload: BulkAddSymbolsRequest):
    """Adds multiple stocks to a watchlist in a single call (explicit list or comma/newline text)."""
    res = bulk_add_symbols_to_watchlist(
        wl_id=wl_id,
        symbols=payload.symbols or [],
        raw_text=payload.raw_text or "",
    )
    if res.get("error") == "Watchlist not found":
        raise HTTPException(status_code=404, detail="Watchlist not found")
    return res


@app.post("/api/watchlists/extract-upload")
def extract_stocks_from_file(payload: ExtractUploadRequest):
    """Extracts NSE stock symbols from an uploaded CSV, TXT, or PDF file (base64 encoded)."""
    import base64 as _b64
    try:
        raw_b64 = payload.content_base64.split(",")[-1]
        content_bytes = _b64.b64decode(raw_b64)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid base64 payload: {e}")
    if len(content_bytes) > 15 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="File exceeds 15 MB limit")
    return extract_symbols_from_upload(payload.filename, content_bytes)


@app.get("/api/custom-indexes")
def get_custom_indexes(
    kind: str = Query("all", description="all | watchlists | portfolios"),
    force_refresh: bool = Query(False, description="Bypass cache and recalculate"),
):
    """Returns Watchlists and Portfolios as Custom Institutional Indexes with ratios, QoQ/YoY growth, CWIP & breadth."""
    return get_custom_indexes_intelligence(kind=kind, force_refresh=force_refresh)


# ==========================================
# PORTFOLIOS MANAGEMENT ENDPOINTS
# ==========================================
@app.get("/api/portfolios")
def list_portfolios():
    """Returns list of user portfolios metadata."""
    return portfolio_service.get_all_portfolios_meta()


@app.put("/api/portfolios/reorder")
def reorder_all_portfolios(payload: ReorderWatchlistsRequest):
    """Reorders user portfolios according to provided list of IDs."""
    reordered = portfolio_service.reorder_portfolios(payload.order)
    return {"status": "ok", "order": payload.order}


@app.post("/api/portfolios")
def new_portfolio(payload: CreateWatchlistRequest):
    """Creates a new user portfolio."""
    try:
        created = portfolio_service.create_portfolio(
            name=payload.name,
            category=payload.category or "Portfolio",
            description=payload.description or "",
            symbols=payload.symbols or []
        )
        return created
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))


@app.put("/api/portfolios/{port_id}")
def edit_portfolio(port_id: str, payload: UpdateWatchlistRequest):
    """Updates a portfolio name, category, or symbols."""
    try:
        updated = portfolio_service.update_portfolio(
            port_id=port_id,
            name=payload.name,
            category=payload.category,
            description=payload.description,
            symbols=payload.symbols
        )
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    if not updated:
        raise HTTPException(status_code=404, detail="Portfolio not found")
    return updated


@app.delete("/api/portfolios/{port_id}")
def remove_portfolio(port_id: str):
    """Deletes a portfolio."""
    success = portfolio_service.delete_portfolio(port_id)
    if not success:
        raise HTTPException(status_code=404, detail="Portfolio not found")
    return {"status": "deleted", "id": port_id}


@app.get("/api/portfolios/comparison")
def get_portfolios_comparison_data(force_refresh: bool = Query(False, description="Bypass cache and recalculate")):
    """Returns comparative metrics, synthetic index levels, and sparklines across all saved portfolios."""
    return portfolio_service.get_all_portfolios_comparison(force_refresh=force_refresh)


@app.get("/api/portfolios/{port_id}/quotes")
def get_portfolio_quotes_endpoint(port_id: str, force_refresh: bool = Query(False, description="Bypass cache and fetch fresh quotes")):
    """Fetches real-time price quotes and fundamental metrics for all stocks in this portfolio."""
    data = portfolio_service.get_portfolio_quotes(port_id, force_refresh=force_refresh)
    if not data or not data.get("portfolio"):
        raise HTTPException(status_code=404, detail="Portfolio not found")
    return {
        "id": data["portfolio"]["id"],
        "name": data["portfolio"]["name"],
        "category": data["portfolio"]["category"],
        "description": data["portfolio"]["description"],
        "symbols": data["portfolio"]["symbols"],
        "holdings": data["portfolio"].get("holdings", []),
        "quotes": data["quotes"],
        "index": data["index"],
        "summary": data.get("summary"),
        "meta": build_freshness_meta(
            source="portfolio_service",
            as_of=(data.get("index") or {}).get("asOf"),
            freshness="eod" if data["quotes"] else "unavailable",
        ),
    }


@app.put("/api/portfolios/{port_id}/holdings")
def update_portfolio_holding_route(port_id: str, payload: UpdateHoldingRequest):
    """Updates quantity and average price for a portfolio holding."""
    updated = portfolio_service.update_portfolio_holding(
        port_id, payload.symbol, payload.qty, payload.avg_price
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Portfolio or holding not found")
    return updated


@app.post("/api/portfolios/{port_id}/symbols")
def add_portfolio_symbol(port_id: str, payload: AddSymbolRequest):
    """Adds a single stock ticker with optional quantity and average price to a portfolio."""
    updated = portfolio_service.add_symbol_to_portfolio(
        port_id, payload.symbol, qty=payload.qty or 10.0, avg_price=payload.avg_price
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Portfolio not found")
    return updated


@app.post("/api/portfolios/{port_id}/transactions")
def record_portfolio_transaction(port_id: str, payload: AddTransactionRequest):
    """Records a BUY or SELL transaction with FIFO tax-lot matching and cost basis update."""
    res = portfolio_service.add_portfolio_transaction(
        port_id=port_id,
        symbol=payload.symbol,
        tx_type=payload.type,
        qty=payload.qty,
        price=payload.price,
        date_str=payload.date,
        notes=payload.notes or ""
    )
    if not res:
        raise HTTPException(status_code=404, detail="Portfolio not found")
    return res


@app.get("/api/portfolios/{port_id}/tax-summary")
def get_portfolio_tax_summary_endpoint(port_id: str):
    """Returns FIFO tax-lots, holding periods, realized/unrealized STCG & LTCG, and tax liabilities."""
    summary = portfolio_service.get_portfolio_tax_summary(port_id)
    if not summary:
        raise HTTPException(status_code=404, detail="Portfolio not found")
    return summary


@app.get("/api/atlas/data")
def get_atlas_analytics_route(request: Request, force_refresh: bool = False, universe: str = Query("ALL_NSE_PLUS_SME")):
    """Returns complete Atlas Analytics quantitative breadth and multi-timeframe screener data."""
    try:
        import atlas_service

        def _build_atlas():
            data = atlas_service.get_atlas_analytics_data(force_refresh=force_refresh, universe=universe)
            try:
                import market_data_engine
                last_sync_date = market_data_engine.get_last_synced_trading_date()
            except Exception:
                last_sync_date = None
            data["quotes_updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S IST")
            data["last_synced_at"] = last_sync_date or datetime.now().strftime("%Y-%m-%d")
            return data

        ttl = 120.0 if is_indian_market_open() else 600.0
        return response_cache.serve(
            request,
            f"atlas:{universe}",
            _build_atlas,
            ttl_seconds=ttl,
            force_refresh=force_refresh,
        )
    except Exception as e:
        logger.error(f"Error fetching atlas analytics: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/atlas/sync-quotes")
def sync_atlas_quotes_endpoint(background_tasks: BackgroundTasks):
    """Triggers background sync of Atlas quotes with today's live/closing market prices."""
    from refresh_atlas_quotes import sync_atlas_quotes, get_sync_status
    import atlas_service

    status = get_sync_status()
    if status.get("is_syncing"):
        return {"status": "in_progress", "message": "Quote synchronization is already running in background", **status}

    def _run_sync():
        try:
            sync_atlas_quotes()
            atlas_service.clear_atlas_cache()
        except Exception as e:
            logger.error(f"Background quote sync failed: {e}")

    background_tasks.add_task(_run_sync)
    return {"status": "started", "message": "Background quote synchronization started"}


@app.get("/api/atlas/sync-status")
def get_atlas_sync_status_endpoint():
    """Returns live status of the Atlas quote synchronization background job."""
    from refresh_atlas_quotes import get_sync_status
    return get_sync_status()


@app.delete("/api/portfolios/{port_id}/symbols/{symbol}")
def remove_portfolio_symbol(port_id: str, symbol: str):
    """Removes a stock ticker from a portfolio."""
    updated = portfolio_service.remove_symbol_from_portfolio(port_id, symbol)
    if not updated:
        raise HTTPException(status_code=404, detail="Portfolio not found")
    return updated


@app.get("/api/results/recent")
def get_recent_results(request: Request, limit: int = Query(5000, ge=1, le=5000), force_refresh: bool = Query(False)):
    """Returns structured quarterly results announcements as short widget cards with pre-serialized ETag caching."""
    return response_cache.serve(
        request,
        f"results:recent:{limit}",
        lambda: get_recent_results_widgets(limit=limit, force_refresh=force_refresh),
        ttl_seconds=90.0,
        force_refresh=force_refresh,
    )


@app.get("/api/results/coverage")
def get_results_coverage():
    """Returns transparent quarterly results ingestion coverage vs NSE Mainboard+SME and Screener universe."""
    import results_service
    return results_service.get_results_coverage_stats()


@app.post("/api/results/sync-quarter")
def sync_full_quarter_results(days_back: int = Query(45, ge=7, le=90), batch_size: int = Query(40, ge=5, le=100)):
    """Triggers full-quarter/half-year exchange announcement discovery and persists results locally."""
    import results_service
    items = results_service.refresh_results_sync(batch_size=batch_size, days_back=days_back)
    return {"status": "ok", "total_persisted": len(items), "days_back": days_back}


@app.get("/api/results/disclosures")
def get_results_disclosures_endpoint(
    quarter: Optional[str] = Query(None),
    sector: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    min_sales_yoy: Optional[float] = Query(None),
    min_pat_yoy: Optional[float] = Query(None),
    sort_by: str = Query("filing_date"),
    sort_order: str = Query("desc"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    universe: str = Query("ALL_NSE_PLUS_SME")
):
    """Returns paginated, multi-filter quarterly results disclosures with inline CMP & % Change."""
    return get_all_listed_quarterly_results(
        quarter=quarter, sector=sector, search=search,
        min_sales_yoy=min_sales_yoy, min_pat_yoy=min_pat_yoy,
        sort_by=sort_by, sort_order=sort_order,
        page=page, page_size=page_size, universe=universe
    )


@app.get("/api/results/screener")
def run_results_screener(
    min_rev_yoy: Optional[float] = Query(None, description="Minimum Revenue YoY Growth %"),
    min_pat_yoy: Optional[float] = Query(None, description="Minimum PAT YoY Growth %"),
    min_ebitda_yoy: Optional[float] = Query(None, description="Minimum EBITDA YoY Growth %"),
    min_opm: Optional[float] = Query(None, description="Minimum Operating Margin %"),
    min_roe: Optional[float] = Query(None, description="Minimum Return on Equity %"),
    min_roce: Optional[float] = Query(None, description="Minimum Return on Capital Employed %"),
    max_pe: Optional[float] = Query(None, description="Maximum P/E Ratio"),
    min_mcap: Optional[float] = Query(None, description="Minimum Market Cap in ₹ Crores"),
    min_cfo: Optional[float] = Query(None, description="Minimum Operating Cash Flow in ₹ Crores"),
    quarter: Optional[str] = Query(None, description="Filter specific quarter e.g. Q2 FY27"),
    only_study: bool = Query(False, description="Filter only Study Focus stocks"),
    only_turnaround: bool = Query(False, description="Filter turnaround stocks"),
    only_margin_exp: bool = Query(False, description="Filter margin expansion stocks"),
    only_op_leverage: bool = Query(False, description="Filter operating leverage stocks"),
    only_high_growth: bool = Query(False, description="Filter high growth stocks"),
    min_score: Optional[float] = Query(None, description="Minimum Study Rating Score (0-100)"),
    sort_by: str = Query("filing_date", description="Sort order: filing_date, score, pat_yoy, rev_yoy, margin_exp"),
    limit: int = Query(200, ge=1, le=2000)
):
    """Executes high-performance screening queries on the persistent SQLite quarterly results dataset with full valuation ratios and study indicators."""
    return query_results_screener(
        min_rev_yoy=min_rev_yoy,
        min_pat_yoy=min_pat_yoy,
        min_ebitda_yoy=min_ebitda_yoy,
        min_opm=min_opm,
        min_roe=min_roe,
        min_roce=min_roce,
        max_pe=max_pe,
        min_mcap=min_mcap,
        min_cfo=min_cfo,
        quarter=quarter,
        only_study=only_study,
        only_turnaround=only_turnaround,
        only_margin_exp=only_margin_exp,
        only_op_leverage=only_op_leverage,
        only_high_growth=only_high_growth,
        min_score=min_score,
        sort_by=sort_by,
        limit=limit
    )


@app.get("/api/results/{symbol}")
def get_stock_result_highlight(symbol: str):
    """Returns structured quarterly result highlight widget for an individual stock."""
    w = extract_widget_for_stock(symbol)
    if not w:
        raise HTTPException(status_code=404, detail="Results data not available for this stock")
    return w


# ==========================================
# MARKET BREADTH API (Chartink TheWrap Inspired)
# ==========================================

def _build_enriched_breadth_payload(universe: str = "ALL_NSE_PLUS_SME", force_refresh: bool = False) -> Dict[str, Any]:
    payload = breadth_service.get_market_breadth_data(force_refresh=force_refresh, universe=universe)
    try:
        import custom_sector_service
        cs_sum = custom_sector_service.get_cached_sector_tracker_leaders(top_n=6)
        if cs_sum.get("available"):
            payload["custom_sector_breadth"] = cs_sum
    except Exception as e:
        logger.debug(f"Breadth custom sector enrichment warning: {e}")
    return payload


@app.get("/api/breadth/summary")
def get_breadth_summary(
    request: Request,
    force_refresh: bool = Query(False, description="Bypass cache and recalculate"),
    universe: str = Query("ALL_NSE_PLUS_SME", description="Universe scope: ALL_NSE_PLUS_SME, ALL_NSE_EQ, LIQUID_1CR, NIFTY_500")
):
    """
    Returns comprehensive market breadth dashboard payload inspired by Chartink Atlas TheWrap (#163999):
    - % Above 20 DMA, 50 DMA, 200 DMA
    - Advance / Decline ratio and distribution
    - 52W Highs vs 52W Lows net barometer
    - Market cap breadth (Large, Mid, Small)
    - Sectoral breadth rankings & heatmap
    - Curated TheWrap scanners (Above 50/200 DMA, Minervini, 52W Highs, DII buying)
    """
    ttl = 120.0 if is_indian_market_open() else 600.0
    return response_cache.serve(
        request,
        f"breadth:{universe}",
        lambda: _build_enriched_breadth_payload(universe=universe, force_refresh=force_refresh),
        ttl_seconds=ttl,
        force_refresh=force_refresh,
    )


@app.get("/api/breadth/scanner/{scanner_id}")
def get_breadth_scanner(scanner_id: str):
    """Returns constituents for a specific TheWrap market breadth scanner."""
    data = breadth_service.get_market_breadth_data(force_refresh=False)
    scanners = data.get("scanners", {})
    if scanner_id not in scanners:
        raise HTTPException(status_code=404, detail="Scanner not found")
    return scanners[scanner_id]


@app.get("/api/scanners")
def get_scanners_alias(force_refresh: bool = Query(False)):
    """Returns all curated market breadth scanners."""
    data = breadth_service.get_market_breadth_data(force_refresh=force_refresh)
    return data.get("scanners", {})


# ==========================================
# RSI RELATIVE STRENGTH & MOMENTUM API
# ==========================================

def _build_enriched_rsi_payload(universe: str = "ALL_NSE_PLUS_SME", force_refresh: bool = False) -> Dict[str, Any]:
    payload = rsi_service.get_rsi_summary(force_refresh=force_refresh, universe=universe)
    try:
        import custom_sector_service
        import ready_scanners_service
        cs_map = custom_sector_service.get_symbol_custom_sector_lookup()
        rs_payload = ready_scanners_service._get_cached_payload_readonly() or {}
        rs_idx = rs_payload.get("stocks_index") or {}
        cs_set = set()
        for st in payload.get("stocks") or []:
            sym = str(st.get("symbol") or "").replace(".NS", "").replace(".BO", "").strip().upper()
            if sym in cs_map and cs_map[sym][0]:
                st["custom_sector"] = cs_map[sym][0]
                if not cs_map[sym][0].startswith("Not Classified") and cs_map[sym][0] != "Unclassified":
                    cs_set.add(cs_map[sym][0])
            elif not st.get("custom_sector"):
                st["custom_sector"] = st.get("sector") or "Unclassified"
            if sym in rs_idx:
                st["weinstein_stage"] = rs_idx[sym].get("stage")
        payload["custom_sectors"] = sorted(cs_set)
    except Exception as e:
        logger.debug(f"RSI enrichment warning: {e}")
    return payload


@app.get("/api/rsi/summary")
def get_rsi_summary_endpoint(
    request: Request,
    force_refresh: bool = Query(False, description="Bypass cache and recalculate"),
    universe: str = Query("ALL_NSE_PLUS_SME", description="Universe scope: ALL_NSE_PLUS_SME, ALL_NSE_EQ, LIQUID_1CR, NIFTY_500")
):
    """
    Returns comprehensive 14-period RSI relative strength analytics:
    - Benchmark broader market (NIFTY 50) RSI vs Broad Market Median
    - Sector RSI rankings, average RSI, and spread vs benchmark
    - Stock RSI rankings, momentum tiers, and relative spread vs broader market
    - Top RSI leaders (> 70), bullish momentum (60-70), and oversold (< 40)
    """
    ttl = 180.0 if is_indian_market_open() else 600.0
    return response_cache.serve(
        request,
        f"rsi:{universe}",
        lambda: _build_enriched_rsi_payload(universe=universe, force_refresh=force_refresh),
        ttl_seconds=ttl,
        force_refresh=force_refresh,
    )


@app.get("/api/rsi/sectors")
def get_rsi_sectors_alias(request: Request, force_refresh: bool = Query(False), universe: str = Query("ALL_NSE_PLUS_SME")):
    """Returns sectoral RSI rankings and momentum analytics."""
    return get_rsi_summary_endpoint(request=request, force_refresh=force_refresh, universe=universe)


@app.get("/api/rsi/data")
def get_rsi_data_alias(request: Request, force_refresh: bool = Query(False), universe: str = Query("ALL_NSE_PLUS_SME")):
    """Unified RSI analytics endpoint alias for sector momentum and rankings."""
    return get_rsi_summary_endpoint(request=request, force_refresh=force_refresh, universe=universe)


# ==========================================
# READY SCANNERS HUB API (115+ INSTITUTIONAL SCANS)
# ==========================================

@app.get("/api/ready-scanners")
def get_ready_scanners_endpoint(
    request: Request,
    force_refresh: bool = Query(False, description="Bypass cache and recompute all scans"),
    universe: str = Query("ALL_NSE_PLUS_SME", description="Universe scope: ALL_NSE_PLUS_SME, ALL_NSE_EQ, LIQUID_1CR, NIFTY_500"),
):
    """
    Computes and returns the full Ready Scanners catalog (115+ scans across Core,
    Convergence & Divergence Pivots, Stan Weinstein Stages & Recent Transitions,
    Strength & Momentum, Chart Patterns like VCP / Blue Sky / Bases, Volume & Delivery,
    Results & Quality, Smart Money / Deals, and Warnings) along with a compact stock index
    for instant client-side Combine (multi-scan intersection) and sorting.
    """
    ttl = 300.0 if is_indian_market_open() else 900.0
    return response_cache.serve(
        request,
        f"ready_scanners:{universe}",
        lambda: ready_scanners_service.compute_ready_scanners(universe=universe, force_refresh=force_refresh),
        ttl_seconds=ttl,
        force_refresh=force_refresh,
    )


# ==========================================
# CUSTOM SECTOR TAXONOMY, TRACKER & CROSS-FILTERS API
# ==========================================

@app.get("/api/custom-sectors/taxonomy")
def get_custom_sectors_taxonomy(
    request: Request,
    force_refresh: bool = Query(False),
):
    """Returns zero-overlap Custom Sector & Sub-Sector hierarchy, Index memberships, and symbol cross-filter metadata."""
    return response_cache.serve(
        request,
        "custom_sectors:taxonomy",
        lambda: custom_sector_service.get_taxonomy_payload(force_refresh=force_refresh),
        ttl_seconds=600.0,
        force_refresh=force_refresh,
    )


@app.get("/api/custom-sectors/tracker")
def get_custom_sectors_tracker(
    request: Request,
    weighting: str = Query("equal", description="Composite weighting: equal (default) or mcap"),
    force_refresh: bool = Query(False),
):
    """Returns Equal-Weighted (or MCap-Weighted) Custom Sector & Sub-Sector Tracker with 60D trend sparklines, MCap, guarded P/E & D/E."""
    w = "mcap" if str(weighting).lower() == "mcap" else "equal"
    ttl = 300.0 if is_indian_market_open() else 900.0
    return response_cache.serve(
        request,
        f"custom_sectors:tracker:{w}",
        lambda: custom_sector_service.compute_sector_tracker(weighting=w, force_refresh=force_refresh),
        ttl_seconds=ttl,
        force_refresh=force_refresh,
    )


@app.get("/api/custom-sectors/constituents")
def get_custom_sector_constituents(
    sector: str = Query(..., description="Custom Sector name"),
    subsector: Optional[str] = Query(None, description="Optional Sub-Sector filter"),
):
    """Returns sortable constituent stocks with individual sparklines and valuation metrics for a Custom Sector/Sub-Sector."""
    return custom_sector_service.get_sector_constituents(sector_name=sector, subsector_name=subsector)


@app.post("/api/custom-sectors/sync-fundamentals")
def trigger_custom_sector_fundamentals_sync(
    batch_limit: int = Query(400, ge=25, le=2500),
):
    """Starts a non-blocking fresh yfinance fundamentals enrichment pass for stocks missing P/E or D/E."""
    return custom_sector_service.start_fundamentals_sync(batch_limit=batch_limit)


@app.get("/api/custom-sectors/sync-status")
def get_custom_sector_fundamentals_sync_status():
    """Returns live progress and coverage percentages of fresh fundamentals enrichment."""
    return custom_sector_service.get_fundamentals_sync_status()


@app.get("/api/rsi/transition")
@app.get("/api/rsi/transition/{symbol}")
def get_rsi_transition_endpoint(
    symbol: str = "NIFTY",
    lookback: int = Query(45, ge=30, le=60, description="Trailing trading sessions (30-60)")
):
    """
    Returns authentic rolling 14-day Welles Wilder RSI transition line series over trailing 30-60 sessions.
    - For Stock: dates, stock_rsi, sector_rsi (mapped NSE sector index), nifty_rsi, and spread_vs_nifty.
    - For Sector: dates, sector_rsi, nifty_rsi, and spread_vs_nifty.
    """
    target = "^NSEI" if symbol.upper() in ("NIFTY", "NIFTY 50", "NSEI") else symbol
    return rsi_service.get_rsi_transition_series(target, lookback=lookback)


@app.get("/api/rsi/stock-rrg/{symbol}")
def get_rsi_stock_rrg_endpoint(
    symbol: str,
    model: str = Query("jdk_rrg", description="RRG analytical model: jdk_rrg, vol_adjusted, breadth_momentum"),
    timeframe: str = Query("10W", description="Lookback timeframe: 5D, 10D, 10W, 20W, 40W")
):
    """Computes authentic RRG scatter coordinates & 6-period trail for any listed NSE equity on demand."""
    return rsi_service.get_stock_rrg_point(symbol, model=model, timeframe=timeframe)


_OVERVIEW_SUMMARY_CACHE: Dict[str, Any] = {"data": None, "time": 0, "version": 0}
_OVERVIEW_REFRESH_LOCK = threading.Lock()
_OVERVIEW_COLD_BUILD_LOCK = threading.Lock()
_OVERVIEW_REFRESH_IN_FLIGHT = False
_OVERVIEW_REFRESH_ERROR: Optional[str] = None
_OVERVIEW_REFRESH_EXECUTOR = None


_OVERVIEW_SCHEMA_VERSION = 4


def clear_overview_cache():
    """Clears in-memory, byte-cache, and on-disk overview summary snapshots."""
    _OVERVIEW_SUMMARY_CACHE["data"] = None
    _OVERVIEW_SUMMARY_CACHE["time"] = 0
    _OVERVIEW_SUMMARY_CACHE["version"] = 0
    response_cache.invalidate()
    try:
        path = get_data_path("overview_summary_cache.json")
        if path.exists():
            path.unlink(missing_ok=True)
    except Exception:
        pass


def _restore_overview_snapshot() -> Optional[Dict[str, Any]]:
    """Load the last completed snapshot so a server restart does not cause a cold wait."""
    path = get_data_path("overview_summary_cache.json")
    try:
        if not path.exists():
            return None
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not data:
            return None
        if data.get("_schema_version") != _OVERVIEW_SCHEMA_VERSION:
            return None
        mb_total = (data.get("marketBreadth") or {}).get("total", 0)
        if not mb_total or mb_total < 100:
            return None
        generated_at = data.get("_snapshot_generated_at")
        if not generated_at:
            generated_at = datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat()
            data["_snapshot_generated_at"] = generated_at
        data["_refreshing"] = False
        _OVERVIEW_SUMMARY_CACHE["data"] = data
        _OVERVIEW_SUMMARY_CACHE["time"] = path.stat().st_mtime
        _OVERVIEW_SUMMARY_CACHE["version"] = data.get("snapshotVersion", 0)
        return data
    except Exception as e:
        logger.warning("Could not restore overview snapshot: %s", e)
        return None


def _persist_overview_snapshot(data: Dict[str, Any]):
    """Persist a completed overview atomically; never persist an empty startup snapshot."""
    mb_total = (data.get("marketBreadth") or {}).get("total", 0)
    if not mb_total or mb_total < 100:
        return
    path = get_data_path("overview_summary_cache.json")
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    try:
        with tmp_path.open("w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, allow_nan=False)
        os.replace(tmp_path, path)
    except Exception as e:
        logger.warning("Could not persist overview snapshot: %s", e)
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass


def _run_overview_refresh(force_refresh: bool = False):
    """Refresh the overview snapshot off-request; only one refresh may run at once."""
    global _OVERVIEW_REFRESH_IN_FLIGHT, _OVERVIEW_REFRESH_ERROR
    try:
        _build_overview_summary(force_refresh=force_refresh)
        _OVERVIEW_REFRESH_ERROR = None
    except Exception:
        _OVERVIEW_REFRESH_ERROR = "Refresh failed; showing the last completed snapshot."
        logger.exception("Background overview refresh failed")
    finally:
        with _OVERVIEW_REFRESH_LOCK:
            _OVERVIEW_REFRESH_IN_FLIGHT = False


def _queue_overview_refresh(force_refresh: bool = False) -> bool:
    """Schedule one bounded background refresh and coalesce concurrent requests."""
    global _OVERVIEW_REFRESH_IN_FLIGHT, _OVERVIEW_REFRESH_ERROR, _OVERVIEW_REFRESH_EXECUTOR
    with _OVERVIEW_REFRESH_LOCK:
        if _OVERVIEW_REFRESH_IN_FLIGHT:
            return False
        _OVERVIEW_REFRESH_IN_FLIGHT = True
        _OVERVIEW_REFRESH_ERROR = None
        if _OVERVIEW_REFRESH_EXECUTOR is None:
            from concurrent.futures import ThreadPoolExecutor
            _OVERVIEW_REFRESH_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="overview-refresh")
        try:
            _OVERVIEW_REFRESH_EXECUTOR.submit(_run_overview_refresh, force_refresh)
        except Exception:
            _OVERVIEW_REFRESH_IN_FLIGHT = False
            logger.exception("Could not queue overview refresh")
            return False
        return True

def _overlay_fresh_live_quotes(overview: Dict[str, Any], force_live: bool = False, timeout_sec: float = 3.0) -> str:
    """
    Fast Live-Quote Lane: fetches fresh benchmark + India VIX quotes in a single parallel batch
    capped at `timeout_sec` when Indian markets are open (or `force_live=True`), overlaying fresh
    live numbers onto the pre-warmed Overview payload.
    When markets are closed and a verified EOD closing snapshot exists, returns immediately as
    `verified_eod` without stalling on unchanging upstream feeds.
    """
    import quote_service
    from concurrent.futures import ThreadPoolExecutor

    is_open = quote_service.is_indian_market_open()
    if not is_open and not force_live:
        return "verified_eod"

    live_syms = ["^NSEI", "^BSESN", "^NSEBANK", "^CNXIT", "^INDIAVIX"]
    fresh_quotes: Dict[str, Dict[str, Any]] = {}
    status = "live"
    pool = ThreadPoolExecutor(max_workers=2)
    try:
        fut = pool.submit(quote_service.get_live_quotes_batch, live_syms, True)
        fresh_quotes = fut.result(timeout=timeout_sec) or {}
    except Exception as e:
        logger.debug("Fast live-quote batch timed out or delayed (%.1fs cap): %s", timeout_sec, e)
        status = "delayed_fallback"
    finally:
        pool.shutdown(wait=False)

    if not fresh_quotes:
        return "delayed_fallback" if is_open else "verified_eod"

    # Overlay fresh quotes onto benchmarks in-place (copy list to avoid mutating shared cache dict)
    benchmarks = [dict(b) for b in (overview.get("benchmarks") or [])]
    updated_any = False
    for b in benchmarks:
        sym = b.get("symbol")
        lq = fresh_quotes.get(sym) if sym else None
        if lq and lq.get("cmp"):
            b["cmp"] = float(lq["cmp"])
            if lq.get("change") is not None:
                b["change"] = float(lq["change"])
            if lq.get("change_pct") is not None:
                b["pct"] = float(lq["change_pct"])
            if lq.get("prev_close") is not None:
                b["prev_close"] = float(lq["prev_close"])
            updated_any = True
    if updated_any:
        overview["benchmarks"] = benchmarks

    vix_lq = fresh_quotes.get("^INDIAVIX")
    if vix_lq and vix_lq.get("cmp"):
        vix_val = float(vix_lq["cmp"])
        vix_chg = float(vix_lq["change_pct"]) if vix_lq.get("change_pct") is not None else None
        vix_regime = (
            "Low Volatility / Complacency" if vix_val < 15.0
            else ("Normal / Orderly Range" if vix_val <= 20.0
                  else ("Elevated Risk / Hedging" if vix_val <= 26.0 else "High Volatility / Risk-Off"))
        )
        vix_color = "emerald" if vix_val < 15.0 else ("blue" if vix_val <= 20.0 else ("amber" if vix_val <= 26.0 else "rose"))
        overview["marketPulse"] = {
            "vix": {
                "val": vix_val,
                "change_pct": vix_chg,
                "change_formatted": f"{vix_chg:+.2f}%" if vix_chg is not None else None,
                "regime": vix_regime,
                "color": vix_color,
            }
        }
        updated_any = True

    if updated_any:
        overview["quotes_updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S IST")
        overview["updatedAt"] = datetime.now().strftime("%H:%M:%S")
        return "live"
    return status


@app.get("/api/bootstrap/overview")
def get_bootstrap_overview(
    live: bool = Query(True, description="Fetch fresh live benchmark quotes before returning"),
    force_refresh: bool = Query(False, description="Force fresh live quotes & queue overview refresh"),
    index: str = Query("NIFTY", description="Initial header ticker index (NIFTY or SENSEX)"),
):
    """
    Unified single-request bootstrap endpoint replacing 5 redundant startup API calls
    (overview, watchlists, portfolios, index ticker, market status).
    Honors live-quotes-first: overlays fresh batch quotes onto pre-warmed analytical summaries
    within a strict 3s latency budget.
    """
    import quote_service
    from concurrent.futures import ThreadPoolExecutor

    overview = dict(get_overview_summary(force_refresh=force_refresh))

    deadline = time.monotonic() + 3.5

    def _remaining(cap: float) -> float:
        rem = deadline - time.monotonic()
        return max(0.05, min(cap, rem))

    pool = ThreadPoolExecutor(max_workers=4)
    try:
        f_live = pool.submit(_overlay_fresh_live_quotes, overview, force_refresh, 3.0) if live else None
        f_wl = pool.submit(get_all_watchlists_meta)
        f_port = pool.submit(portfolio_service.get_all_portfolios_meta)
        f_ticker = pool.submit(get_index_ticker_data, index)

        live_status = "verified_eod"
        if f_live is not None:
            try:
                live_status = f_live.result(timeout=_remaining(3.0))
            except Exception:
                live_status = "delayed_fallback"

        try:
            watchlists_meta = f_wl.result(timeout=_remaining(2.0))
        except Exception:
            watchlists_meta = []
        try:
            portfolios_meta = f_port.result(timeout=_remaining(2.0))
        except Exception:
            portfolios_meta = []
        try:
            ticker_data = f_ticker.result(timeout=_remaining(2.0))
        except Exception:
            ticker_data = None
    finally:
        pool.shutdown(wait=False)

    return {
        "overview": overview,
        "watchlists": watchlists_meta,
        "portfolios": portfolios_meta,
        "indexTicker": ticker_data,
        "marketStatus": overview.get("marketStatus") or quote_service.get_market_status(),
        "liveQuoteStatus": live_status,
        "snapshotVersion": overview.get("snapshotVersion", quote_service.get_snapshot_version()),
        "cacheStats": response_cache.stats(),
    }


@app.get("/api/cache/stats")
def get_server_cache_stats():
    """Returns pre-serialized byte cache metadata for diagnostics."""
    return {"entries": response_cache.stats()}


@app.get("/api/overview/summary")
def get_overview_summary(force_refresh: bool = Query(False, description="Bypass cache and recalculate")):
    """Serve cached overview immediately and refresh stale snapshots in the background."""
    import quote_service
    cache_data = _OVERVIEW_SUMMARY_CACHE.get("data")
    if not cache_data:
        with _OVERVIEW_COLD_BUILD_LOCK:
            cache_data = _OVERVIEW_SUMMARY_CACHE.get("data") or _restore_overview_snapshot()
            if not cache_data:
                return _build_overview_summary(force_refresh=force_refresh)
    now = datetime.now().timestamp()
    overview_ttl = 30.0 if quote_service.is_indian_market_open() else 120.0

    if cache_data:
        is_stale = force_refresh or (now - _OVERVIEW_SUMMARY_CACHE.get("time", 0)) >= overview_ttl
        if is_stale:
            _queue_overview_refresh(force_refresh=force_refresh)
        with _OVERVIEW_REFRESH_LOCK:
            refreshing = _OVERVIEW_REFRESH_IN_FLIGHT
        response = dict(cache_data)
        response["_refreshing"] = refreshing
        response["_snapshot_generated_at"] = cache_data.get("_snapshot_generated_at")
        response["_refresh_error"] = _OVERVIEW_REFRESH_ERROR
        return response

    # A snapshot was restored between the first cache check and this point.
    return dict(cache_data)


def _build_overview_summary(force_refresh: bool = False):
    """
    Returns an executive snapshot across all terminal sections:
      - Benchmarks: Key indices with CMP, day change %, 1W change %
      - Watchlists Snippet: Comparative watchlist indices & sparklines
      - Market Breadth: Advances vs Declines across tracked universe
      - Top Movers: Top 5 gainers & losers
      - Recent Deals: 5 latest large institutional block/bulk trades
      - Recent Filings: 5 latest corporate exchange announcements
      - Sector Leaders: Top outperforming vs lagging sectors
    """
    now = datetime.now().timestamp()
    import quote_service
    current_version = quote_service.get_snapshot_version()

    # Run ALL overview subsystems in parallel with bounded external-feed timeouts so
    # an unresponsive external exchange endpoint can never block Overview for 30+ seconds.
    from concurrent.futures import ThreadPoolExecutor
    import overview_visuals_service
    import atlas_service

    def _safe_call(fn, *args, default=None, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            logger.warning(f"Overview parallel task {getattr(fn, '__name__', fn)} error: {e}")
            return default

    overall_deadline = time.monotonic() + 12.0

    def _get_res(fut, timeout_s, default):
        remaining = overall_deadline - time.monotonic()
        if remaining <= 0.05:
            if fut.done():
                try:
                    res = fut.result(timeout=0)
                    return default if res is None else res
                except Exception:
                    return default
            return default
        try:
            res = fut.result(timeout=min(timeout_s, remaining))
            return default if res is None else res
        except Exception as e:
            logger.debug(f"Overview task timed out after {min(timeout_s, remaining):.1f}s: {e}")
            return default

    pool = ThreadPoolExecutor(max_workers=12)
    try:
        f_wl = pool.submit(_safe_call, get_all_watchlists_comparison, force_refresh=force_refresh, default={})
        f_movers = pool.submit(_safe_call, overview_visuals_service.get_canonical_market_movers, force_refresh=force_refresh, default={})
        f_indices = pool.submit(_safe_call, get_all_indices_tracker_data, force_refresh=force_refresh, default=[])
        f_port = pool.submit(_safe_call, portfolio_service.get_all_portfolios_comparison, force_refresh=False, default={})
        f_rsi = pool.submit(_safe_call, rsi_service.get_rsi_summary, force_refresh=force_refresh, default={})
        f_breadth = pool.submit(_safe_call, breadth_service.get_market_breadth_data, force_refresh=force_refresh, default={})
        f_lead = pool.submit(_safe_call, overview_visuals_service.get_multi_timeframe_return_leaderboards, default={})
        f_sec30 = pool.submit(_safe_call, overview_visuals_service.get_sector_30d_movement, force_refresh=False, default={})
        f_atlas = pool.submit(_safe_call, atlas_service.get_atlas_analytics_data, force_refresh=force_refresh, default={})
        f_deals = pool.submit(_safe_call, get_recent_market_deals, deal_type="ALL", limit=5, default=[])
        f_filings = pool.submit(_safe_call, get_all_filings, days_back=7, default=[])
        f_idx_br = pool.submit(_safe_call, get_index_breadth_summary, default={})
        f_flows = pool.submit(_safe_call, breadth_service.get_institutional_flows, default={})
        f_results = pool.submit(_safe_call, get_recent_results_widgets, limit=6, default=[])

        wl_comp = _get_res(f_wl, 6.0, {})
        movers = _get_res(f_movers, 6.0, {})
        all_indices = _get_res(f_indices, 8.0, [])
        port_comp = _get_res(f_port, 6.0, {})
        rsi_data = _get_res(f_rsi, 7.0, {})
        b_summary = _get_res(f_breadth, 7.0, {})
        return_lead = _get_res(f_lead, 8.0, {})
        sector_30d_hist = _get_res(f_sec30, 6.0, {})
        atlas_data = _get_res(f_atlas, 7.0, {})
        deals_raw = _get_res(f_deals, 4.0, [])
        filings_raw = _get_res(f_filings, 4.0, [])
        index_breadths = _get_res(f_idx_br, 4.0, {})
        inst_flows = _get_res(f_flows, 4.0, {})
        recent_results = _get_res(f_results, 5.0, [])
    finally:
        pool.shutdown(wait=False)

    # Preserve last known good non-empty sub-payloads on transient timeout
    prev_ov = _OVERVIEW_SUMMARY_CACHE.get("data") or {}
    if (not return_lead or not return_lead.get("yearly")) and isinstance(prev_ov.get("returnLeaderboards"), dict) and prev_ov["returnLeaderboards"].get("yearly"):
        return_lead = prev_ov["returnLeaderboards"]
    if not recent_results and prev_ov.get("recentResults"):
        recent_results = prev_ov["recentResults"]

    watchlists = wl_comp.get("watchlists", [])
    breadth = wl_comp.get("marketBreadth", {})
    top_gainers_vis = movers.get("gainers", [])
    top_losers_vis = movers.get("losers", [])

    # Market Outperformers: strictly aggregate Watchlists + Portfolios combined (never leak random market movers!)
    combined_items_by_sym: Dict[str, Dict[str, Any]] = {}

    def _register_holding_mover(raw_item: Dict[str, Any]):
        if not isinstance(raw_item, dict):
            return
        sym_raw = raw_item.get("symbol") or raw_item.get("cleanSymbol") or raw_item.get("rawSymbol") or ""
        clean_s = str(sym_raw).replace(".NS", "").replace(".BO", "").strip().upper()
        if not clean_s:
            return
        cmp_v = raw_item.get("cmp") or raw_item.get("currentPrice") or raw_item.get("ltp")
        day_pct_v = raw_item.get("dayPct")
        if day_pct_v is None:
            day_pct_v = raw_item.get("day_pct")
        if day_pct_v is None:
            day_pct_v = raw_item.get("changePct")
        if day_pct_v is None:
            day_pct_v = raw_item.get("pct_change")
        day_chg_v = raw_item.get("dayChange")
        if day_chg_v is None:
            day_chg_v = raw_item.get("day_change")
        if day_chg_v is None:
            day_chg_v = raw_item.get("change")

        if cmp_v is None or float(cmp_v or 0) <= 0 or day_pct_v is None:
            try:
                canon = quote_service.get_canonical_price_info(sym_raw, fetch_network=False) or {}
                if canon.get("cmp") and float(canon["cmp"]) > 0:
                    cmp_v = float(canon["cmp"])
                    day_chg_v = float(canon.get("change") or 0.0)
                    day_pct_v = float(canon.get("change_pct") or 0.0)
            except Exception:
                pass

        if cmp_v is None or float(cmp_v or 0) <= 0:
            return
        if clean_s not in combined_items_by_sym:
            combined_items_by_sym[clean_s] = {
                "symbol": raw_item.get("symbol") or f"{clean_s}.NS",
                "cleanSymbol": clean_s,
                "rawSymbol": raw_item.get("rawSymbol") or raw_item.get("symbol") or f"{clean_s}.NS",
                "name": raw_item.get("name") or raw_item.get("company_name") or clean_s,
                "cmp": round(float(cmp_v), 2),
                "dayChange": round(float(day_chg_v or 0.0), 2),
                "dayPct": round(float(day_pct_v or 0.0), 2),
                "weekPct": raw_item.get("weekPct"),
                "volume": raw_item.get("volume"),
                "sector": raw_item.get("sector") or "-",
                "sparklines": raw_item.get("sparklines") or {},
                "sparkline": raw_item.get("sparkline") or [],
            }

    # 1) Add all stocks from watchlists comparison + raw watchlists
    for item in (wl_comp.get("topGainers") or []) + (wl_comp.get("topLosers") or []):
        _register_holding_mover(item)
    for wl_obj in (watchlists or []):
        for st in (wl_obj.get("stocks") or []):
            if isinstance(st, dict):
                _register_holding_mover(st)
    try:
        for wl_raw in (watchlist_service.load_watchlists() or []):
            for s_sym in (wl_raw.get("symbols") or []):
                clean_s = str(s_sym).replace(".NS", "").replace(".BO", "").strip().upper()
                if clean_s and clean_s not in combined_items_by_sym:
                    _register_holding_mover({"symbol": s_sym, "cleanSymbol": clean_s})
    except Exception:
        pass

    # 2) Add all holdings from portfolios comparison + raw portfolios
    for p_obj in (port_comp.get("portfolios") or []):
        for h in (p_obj.get("holdings") or p_obj.get("stocks") or []):
            if isinstance(h, dict):
                _register_holding_mover(h)
    try:
        for p_raw in (portfolio_service.load_portfolios() or []):
            for h in (p_raw.get("holdings") or []):
                if isinstance(h, dict) and h.get("symbol"):
                    clean_s = str(h["symbol"]).replace(".NS", "").replace(".BO", "").strip().upper()
                    if clean_s and clean_s not in combined_items_by_sym:
                        _register_holding_mover({"symbol": h["symbol"], "cleanSymbol": clean_s, "name": h.get("name") or clean_s})
    except Exception:
        pass

    combined_list = list(combined_items_by_sym.values())
    top_gainers = sorted(combined_list, key=lambda x: float(x.get("dayPct") or 0.0), reverse=True)[:8]
    top_losers = sorted(combined_list, key=lambda x: float(x.get("dayPct") or 0.0))[:8]

    # 2. Benchmarks: Nifty 50, Sensex, Bank Nifty, Nifty IT (already fetched in parallel)
    benchmark_keys = ["^NSEI", "^BSESN", "^NSEBANK", "^CNXIT"]

    # Use cached benchmark sparklines from index_service without blocking synchronous yf.download
    intraday_map = {}
    for idx in all_indices:
        b_sym = idx.get("symbol")
        if b_sym in benchmark_keys:
            sp = idx.get("sparklines", {}).get("1m") or idx.get("sparkline") or []
            if sp:
                intraday_map[b_sym] = [round(float(c), 2) for c in sp]

    benchmarks = []
    idx_snap = quote_service.get_index_snapshot()
    is_mkt_now = quote_service.is_indian_market_open()
    for idx in all_indices:
        if idx.get("symbol") in benchmark_keys or idx.get("name") in ["NIFTY 50", "BSE SENSEX", "NIFTY BANK", "NIFTY IT"]:
            cmp_val = idx.get("cmp")
            chg_val = idx.get("day_change")
            pct_val = idx.get("day_pct")
            prev_close = round(cmp_val - chg_val, 2) if (cmp_val is not None and chg_val is not None) else None
            b_sym = idx.get("symbol")
            b_name = idx.get("name") or b_sym

            # Overlay live NSE/BSE index snapshot ONLY when Indian market is actively open
            if is_mkt_now:
                snap_lq = idx_snap.get(b_sym) or idx_snap.get(b_name)
                if snap_lq and snap_lq.get("cmp") and snap_lq.get("prev_close"):
                    cmp_val = float(snap_lq["cmp"])
                    prev_close = float(snap_lq["prev_close"])
                    chg_val = round(cmp_val - prev_close, 2)
                    pct_val = round((chg_val / prev_close) * 100.0, 2) if prev_close > 0 else 0.0

            benchmarks.append({
                "symbol": b_sym,
                "name": b_name,
                "exchange": idx.get("exchange", "NSE"),
                "cmp": cmp_val,
                "change": chg_val,
                "pct": pct_val,
                "prev_close": prev_close,
                "intraday_pts": intraday_map.get(b_sym) or [],
                "weekPct": idx.get("week_pct"),
                "monthPct": idx.get("month_pct"),
                "yearPct": idx.get("year_pct"),
                "pe": idx.get("pe"),
                "high52": idx.get("high_52w"),
                "low52": idx.get("low_52w"),
                "sparklines": idx.get("sparklines", {}),
                "sparkline": idx.get("sparkline", [])
            })

    if not benchmarks and prev_ov.get("benchmarks"):
        benchmarks = prev_ov["benchmarks"]

    # Sector leaders: strictly authentic sectoral indices with valid CMP (exclude broad benchmarks & zero-priced items)
    sector_indices = [
        idx for idx in all_indices
        if float(idx.get("cmp") or 0.0) > 0.0
        and idx.get("category") not in ("Broad Benchmark", "Midcap Leaders", "Large Cap 100", "Broad Market 500")
        and idx.get("name") not in ("NIFTY 50", "BSE SENSEX", "BSE 100", "BSE 500", "NIFTY MIDCAP 100", "BSE METAL", "BSE FMCG")
        and (idx.get("category") in ("Automotive", "Information Technology", "Healthcare & Pharma", "Consumer Goods", "Metals & Mining", "Energy & Power", "Infrastructure", "Banking & Financials", "Financial Services", "Real Estate", "Power & Utilities", "Industrial Capital Goods", "Public Sector Units", "Sectoral") or "AUTO" in idx.get("name", "") or "IT" in idx.get("name", "") or "PHARMA" in idx.get("name", "") or "FMCG" in idx.get("name", "") or "METAL" in idx.get("name", "") or "BANK" in idx.get("name", "") or "ENERGY" in idx.get("name", "") or "INFRA" in idx.get("name", ""))
    ]
    seen_sec_names = set()
    deduped_sectors = []
    # Deduplicate sectors preferring primary NSE benchmark over BSE duplicate
    for idx in sorted(sector_indices, key=lambda x: (0 if "NIFTY" in x.get("name", "") else 1)):
        canonical_key = idx.get("name", "").replace("BSE ", "").replace("NIFTY ", "").strip().upper()
        if canonical_key and canonical_key not in seen_sec_names:
            seen_sec_names.add(canonical_key)
            deduped_sectors.append(idx)

    sorted_sectors = sorted(deduped_sectors, key=lambda x: float(x.get("day_pct") or 0.0), reverse=True)
    sector_leaders = {
        "top": sorted_sectors[:4],
        "bottom": sorted_sectors[-4:][::-1]
    }
    if not sector_leaders["top"] and isinstance(prev_ov.get("sectorLeaders"), dict) and prev_ov["sectorLeaders"].get("top"):
        sector_leaders = prev_ov["sectorLeaders"]

    # 3. Recent Institutional Deals (already fetched in parallel above)
    try:
        recent_deals = [
            {
                "date": d.get("date"),
                "symbol": d.get("symbol"),
                "cleanSymbol": d.get("cleanSymbol") or d.get("symbol", "").replace(".NS", "").replace(".BO", ""),
                "companyName": d.get("security_name") or d.get("companyName") or d.get("symbol"),
                "clientName": d.get("client_name") or d.get("clientName") or "-",
                "dealType": d.get("deal_type") or d.get("dealType") or "BULK",
                "buySell": (d.get("buy_sell") or d.get("buySell") or "BUY").upper(),
                "valueCr": round(float(d.get("value_cr") if d.get("value_cr") is not None else (d.get("valueCr") or 0.0)), 2),
                "price": d.get("price"),
                "quantity": d.get("quantity"),
                "isTracked": bool(d.get("is_tracked") or d.get("isTrackedEntity"))
            }
            for d in (deals_raw or [])[:5]
        ]
    except Exception:
        recent_deals = []

    # 4. Recent Filings (Market and Watchlist Announcements — already fetched in parallel above)
    try:
        recent_filings = [
            {
                "symbol": f.get("symbol"),
                "companyName": f.get("companyName") or f.get("symbol"),
                "exchange": f.get("exchange", "NSE & BSE"),
                "category": f.get("category"),
                "headline": f.get("headline") or f.get("description"),
                "date": f.get("dateTime") or f.get("date"),
                "time": f.get("dateTime") or f.get("date"),
                "link": f.get("attachmentUrl") or f.get("pdf_url") or "#"
            }
            for f in (filings_raw or [])[:6]
        ]

        # Extract symbols across all user's watchlists
        all_wl_syms = set()
        for w in load_watchlists():
            for s in w.get("symbols", []):
                all_wl_syms.add(s.upper().replace(".NS", "").replace(".BO", "").strip())

        recent_wl_filings = [
            f for f in recent_filings if f.get("symbol", "").upper() in all_wl_syms
        ]
        if not recent_wl_filings and all_wl_syms:
            raw_wl = get_watchlist_filings(list(all_wl_syms))
            recent_wl_filings = [
                {
                    "symbol": f.get("symbol"),
                    "companyName": f.get("companyName") or f.get("symbol"),
                    "exchange": f.get("exchange", "NSE & BSE"),
                    "category": f.get("category"),
                    "headline": f.get("headline") or f.get("description"),
                    "date": f.get("dateTime") or f.get("date"),
                    "time": f.get("dateTime") or f.get("date"),
                    "link": f.get("attachmentUrl") or f.get("pdf_url") or "#"
                }
                for f in (raw_wl or [])[:6]
            ]
    except Exception:
        recent_filings = []
        recent_wl_filings = []

    if not isinstance(index_breadths, dict):
        index_breadths = {}

    # Universe-wide Advance/Decline alignment with breadth_service (already fetched in parallel)
    try:
        m_conditions = b_summary.get("summary", {}).get("conditions")
        m_trin = b_summary.get("summary", {}).get("trin")
        part_matrix = b_summary.get("participation_matrix")
        ad_info = b_summary.get("summary", {}).get("advance_decline") or b_summary.get("advance_decline", {})
        universe_breadth = {
            "name": "All Tracked Equities",
            "symbol": "ALL",
            "advances": int(ad_info.get("advances") or breadth.get("advances", 0)),
            "declines": int(ad_info.get("declines") or breadth.get("declines", 0)),
            "unchanged": int(ad_info.get("unchanged") or breadth.get("unchanged", 0)),
            "total": int(ad_info.get("total") or breadth.get("totalTracked", 0)),
            "totalTracked": int(ad_info.get("total") or breadth.get("totalTracked", 0)),
            "ratio": float(ad_info.get("ratio") or breadth.get("ratio", 1.0))
        }
    except Exception:
        m_conditions = {}
        m_trin = 1.0
        part_matrix = {}
        universe_breadth = {
            "name": "All Tracked Equities",
            "symbol": "ALL",
            "advances": breadth.get("advances", 0),
            "declines": breadth.get("declines", 0),
            "unchanged": breadth.get("unchanged", 0),
            "total": breadth.get("totalTracked", 0),
            "totalTracked": breadth.get("totalTracked", 0),
            "ratio": breadth.get("ratio", 1.0)
        }

    index_breadths["ALL"] = universe_breadth

    portfolios_list = port_comp.get("portfolios", [])

    # Real-time RSI Relative Strength & Broader Market Outperformance (safe field mapping)
    try:
        rsi_summary_widget = {
            "benchmark_rsi": rsi_data.get("summary", {}).get("benchmark_rsi", 66.8),
            "median_stock_rsi": rsi_data.get("summary", {}).get("median_stock_rsi", 54.2),
            "pct_bullish": rsi_data.get("summary", {}).get("pct_bullish", 33.4),
            "pct_outperforming": rsi_data.get("summary", {}).get("pct_outperforming", 19.9),
            "leaders_count": rsi_data.get("summary", {}).get("leaders_count", 0),
            "top_outperformers": rsi_data.get("top_outperformers", [])[:5],
            "top_sectors": [
                {
                    "sector": s.get("sector") or s.get("name"),
                    "avg_rsi": s.get("avg_rsi") if s.get("avg_rsi") is not None else round(float(s.get("x") or 50.0), 1),
                    "rsi_spread": s.get("rsi_spread", 0.0),
                    "rsi_spread_formatted": s.get("rsi_spread_formatted") or f"{float(s.get('rsi_spread') or 0.0):+.2f}",
                    "status": s.get("status") or s.get("quadrant_label") or s.get("quadrant") or "Leading",
                    "status_color": s.get("status_color") or s.get("quadrant_color") or "emerald",
                    "pct_above_60": s.get("pct_above_60", 0)
                }
                for s in rsi_data.get("sectors", [])[:4]
            ],
            "distribution": rsi_data.get("distribution", [])
        }
    except Exception as e:
        logger.warning(f"RSI summary widget mapping error: {e}")
        rsi_summary_widget = {}

    # India VIX & Volatility Pulse
    try:
        is_mkt = quote_service.is_indian_market_open()
        vix_snap = idx_snap.get("INDIA VIX") or idx_snap.get("^INDIAVIX")
        if vix_snap and vix_snap.get("cmp"):
            vix_val = float(vix_snap["cmp"])
            raw_vix_change = vix_snap.get("change_pct")
            vix_chg = float(raw_vix_change) if raw_vix_change is not None else None
            vix_quote = {"cmp": vix_val, "change_pct": vix_chg, "change_pct_formatted": f"{vix_chg:+.2f}%" if vix_chg is not None else None}
        else:
            vix_quote = quote_service.get_live_quote("^INDIAVIX", force_refresh=is_mkt) if is_mkt else (quote_service.get_canonical_price_info("^INDIAVIX", fetch_network=False) or {})
            vix_val = vix_quote.get("cmp")
            vix_chg = vix_quote.get("change_pct")

        if vix_val is None:
            vix_regime = "Unavailable"
            vix_color = "slate"
        elif vix_val < 15.0:
            vix_regime = "Low Volatility / Complacency"
            vix_color = "emerald"
        elif vix_val <= 20.0:
            vix_regime = "Normal / Orderly Range"
            vix_color = "blue"
        elif vix_val <= 26.0:
            vix_regime = "Elevated Risk / Hedging"
            vix_color = "amber"
        else:
            vix_regime = "High Volatility / Risk-Off"
            vix_color = "rose"

        market_pulse = {
            "vix": {
                "val": vix_val,
                "change_pct": vix_chg,
                "change_formatted": vix_quote.get("change_pct_formatted") or (f"{vix_chg:+.2f}%" if vix_chg is not None else None),
                "regime": vix_regime,
                "color": vix_color
            }
        }
    except Exception:
        market_pulse = {"vix": {"val": None, "change_pct": None, "change_formatted": None, "regime": "Unavailable", "color": "slate"}}

    # High-Conviction Consensus Signal Leaders (Top 12) for Overview (atlas_data already fetched in parallel)
    confluence_leaders = (atlas_data.get("quant_models", {}).get("max_matched_stocks") or atlas_data.get("kpi_stocks", {}).get("max_matched_stocks") or [])[:12]

    last_synced_date = None
    try:
        import market_data_engine
        last_synced_date = market_data_engine.get_last_synced_trading_date()
    except Exception:
        pass

    # Terminal Pulse strip: non-blocking cached highlights from Ready Scanners, Custom Sector Tracker & Watchlist Beats
    terminal_pulse: Dict[str, Any] = {}
    try:
        import ready_scanners_service
        import custom_sector_service
        import results_service
        scanner_hi = ready_scanners_service.get_cached_scanner_overview_highlights()
        sector_hi = custom_sector_service.get_cached_sector_tracker_leaders(top_n=4)
        cov_stats = results_service.get_results_coverage_stats()

        # Find recent quarterly results matching user watchlist symbols (sorted by Study Score / PAT YoY)
        wl_beats: List[Dict[str, Any]] = []
        wl_all = set()
        for w in (watchlists or []):
            for st in (w.get("stocks") or []):
                cs = str(st.get("cleanSymbol") or st.get("symbol") or "").replace(".NS", "").replace(".BO", "").strip().upper()
                if cs:
                    wl_all.add(cs)
        if not wl_all:
            raw_wls = load_watchlists()
            wl_iter = raw_wls.values() if isinstance(raw_wls, dict) else (raw_wls or [])
            for wl_raw in wl_iter:
                if not isinstance(wl_raw, dict):
                    continue
                for s_sym in (wl_raw.get("symbols") or wl_raw.get("stocks") or []):
                    raw_s = s_sym.get("symbol") if isinstance(s_sym, dict) else s_sym
                    cs = str(raw_s or "").replace(".NS", "").replace(".BO", "").strip().upper()
                    if cs:
                        wl_all.add(cs)

        if wl_all:
            all_res_pool = results_service.get_recent_results_widgets(limit=5000) or recent_results or []
            for r in all_res_pool:
                rsym = str(r.get("symbol") or "").replace(".NS", "").replace(".BO", "").strip().upper()
                if rsym and rsym in wl_all:
                    hi = r.get("highlights") or {}
                    st = r.get("study") or {}
                    rev_blk = hi.get("revenue") or {}
                    pat_blk = hi.get("pat") or {}
                    s_yoy = results_service._clean_num(rev_blk.get("yoy_pct")) if isinstance(rev_blk, dict) else None
                    p_yoy = results_service._clean_num(pat_blk.get("yoy_pct")) if isinstance(pat_blk, dict) else None
                    if s_yoy is None and hi.get("sales_yoy") is not None:
                        s_yoy = results_service._clean_num(hi.get("sales_yoy"))
                    if p_yoy is None and hi.get("pat_yoy") is not None:
                        p_yoy = results_service._clean_num(hi.get("pat_yoy"))
                    wl_beats.append({
                        "symbol": rsym,
                        "company_name": r.get("company") or r.get("company_name") or rsym,
                        "quarter": r.get("quarter") or r.get("quarter_label") or "-",
                        "filing_date": r.get("filing_date") or r.get("date") or "-",
                        "sales_yoy": s_yoy,
                        "pat_yoy": p_yoy,
                        "score": st.get("score"),
                        "grade": st.get("grade"),
                        "verdict": st.get("verdict"),
                    })
            wl_beats.sort(key=lambda x: (float(x.get("score") or 0.0), float(x.get("pat_yoy") or -999.0)), reverse=True)

        terminal_pulse = {
            "scannerHighlights": scanner_hi,
            "topCustomSectors": sector_hi,
            "watchlistBeats": wl_beats[:5],
            "watchlistResultsCount": len(wl_beats),
            "resultsCoverage": cov_stats,
        }
    except Exception as tp_err:
        logger.warning(f"Terminal Pulse build note: {tp_err}")
        terminal_pulse = {}

    result = {
        "snapshotVersion": current_version,
        "marketStatus": quote_service.get_market_status(),
        "benchmarks": benchmarks,
        "marketBreadth": universe_breadth,
        "watchlistBreadth": breadth,
        "indexBreadths": index_breadths,
        "institutionalFlows": inst_flows,
        "marketCondition": m_conditions,
        "trin": m_trin,
        "participationMatrix": part_matrix,
        "rsiSummary": rsi_summary_widget,
        "marketPulse": market_pulse,
        "portfolios": portfolios_list,
        "watchlists": watchlists,
        "topGainers": top_gainers,
        "topLosers": top_losers,
        "topGainersVisuals": top_gainers_vis,
        "topLosersVisuals": top_losers_vis,
        "sector30dHistory": sector_30d_hist,
        "confluenceLeaders": confluence_leaders,
        "returnLeaderboards": return_lead,
        "sectorLeaders": sector_leaders,
        "recentDeals": recent_deals,
        "recentFilings": recent_filings,
        "watchlistFilings": recent_wl_filings,
        "recentResults": recent_results,
        "terminalPulse": terminal_pulse,
        "quotes_updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S IST"),
        "last_synced_at": last_synced_date or datetime.now().strftime("%Y-%m-%d"),
        "updatedAt": datetime.now().strftime("%H:%M:%S"),
        "_schema_version": _OVERVIEW_SCHEMA_VERSION,
        "_snapshot_generated_at": datetime.now().isoformat(),
        "_refreshing": False
    }
    if universe_breadth.get("total", 0) >= 100:
        _OVERVIEW_SUMMARY_CACHE["data"] = result
        _OVERVIEW_SUMMARY_CACHE["time"] = datetime.now().timestamp()
        _OVERVIEW_SUMMARY_CACHE["version"] = current_version
        _persist_overview_snapshot(result)
    elif not _OVERVIEW_SUMMARY_CACHE.get("data"):
        # Cache cold-start partial snapshot in memory with stale timestamp (0) so
        # subsequent requests respond immediately and refresh asynchronously in background.
        _OVERVIEW_SUMMARY_CACHE["data"] = result
        _OVERVIEW_SUMMARY_CACHE["time"] = 0
        _OVERVIEW_SUMMARY_CACHE["version"] = current_version
    return result


@app.get("/api/overview/stream")
async def overview_stream(client_version: int = Query(-1, description="Client's already-rendered snapshotVersion")):
    """
    Server-Sent Events (SSE) endpoint streaming real-time Overview updates
    whenever quote_service snapshotVersion advances or market updates.
    Emits each snapshot ONCE and skips redundant initial push when client already holds current version.
    """
    async def event_generator():
        yield "event: connected\ndata: {\"status\": \"connected\"}\n\n"
        last_version = client_version
        while True:
            try:
                import quote_service
                curr_version = quote_service.get_snapshot_version()
                if curr_version != last_version:
                    data = await asyncio.to_thread(get_overview_summary, False)
                    last_version = curr_version
                    payload = json.dumps(data, separators=(",", ":"), default=str)
                    yield f"event: overview\ndata: {payload}\n\n"
                else:
                    yield ": ping\n\n"
                await asyncio.sleep(6.0 if quote_service.is_indian_market_open() else 20.0)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.debug(f"Error in overview_stream: {e}")
                await asyncio.sleep(5.0)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"
        }
    )


@app.post("/api/maintenance/housekeeping")
def trigger_housekeeping(force: bool = Query(True, description="Force complete maintenance cleanup")):
    """
    Executes anti-bloat disk compaction, WAL checkpoints, and off-market cache pruning.
    """
    import housekeeping_service
    return housekeeping_service.perform_housekeeping(force=force)


@app.get("/api/institutional-flows")
def get_flows(force_refresh: bool = Query(False, description="Bypass cache and poll exchange")):
    """
    Returns real-time NSE FII & DII daily cash market institutional flows.
    """
    return breadth_service.get_institutional_flows(force_refresh=force_refresh)


@app.get("/api/watchlists/{wl_id}/quotes")
def get_watchlist_data(wl_id: str, force_refresh: bool = Query(False, description="Bypass cache and fetch fresh quotes")):
    """Fetches real-time price quotes and fundamental metrics for all stocks in this watchlist."""
    lists = load_watchlists()
    target = next((w for w in lists if w.get("id") == wl_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Watchlist not found")
    
    symbols = target.get("symbols", [])
    quotes = fetch_watchlist_quotes(symbols, force_refresh=force_refresh)
    index_meta = compute_watchlist_index(target, quotes)
    return {
        "id": target.get("id"),
        "name": target.get("name"),
        "category": target.get("category"),
        "description": target.get("description"),
        "symbols": symbols,
        "quotes": quotes,
        "index": index_meta,
        "meta": build_freshness_meta(
            source="watchlist_service",
            as_of=(index_meta or {}).get("asOf"),
            freshness=(index_meta or {}).get("freshness") or ("eod" if quotes else "unavailable"),
        ),
    }


@app.post("/api/watchlists/{wl_id}/symbols")
def add_symbol(wl_id: str, payload: AddSymbolRequest):
    """Adds a single stock ticker to a watchlist."""
    updated = add_symbol_to_watchlist(wl_id, payload.symbol, notes=getattr(payload, "notes", None))
    if not updated:
        raise HTTPException(status_code=404, detail="Watchlist not found")
    return updated


@app.delete("/api/watchlists/{wl_id}/symbols/{symbol}")
def remove_symbol(wl_id: str, symbol: str):
    """Removes a stock ticker from a watchlist."""
    updated = remove_symbol_from_watchlist(wl_id, symbol)
    if not updated:
        raise HTTPException(status_code=404, detail="Watchlist not found")
    return updated


# ==========================================
# REGULATORY FILINGS & ANNOUNCEMENTS API
# ==========================================

@app.get("/api/filings")
@app.get("/api/filings/general")
def general_filings(
    force_refresh: bool = Query(False, description="Bypass cache and fetch latest from exchanges"),
    category: Optional[str] = Query(None, description="Filter by category"),
    exchange: Optional[str] = Query(None, description="Filter by exchange (ALL, NSE, BSE, NSE & BSE)"),
    search: Optional[str] = Query(None, description="Search keyword in headline/details/symbol")
):
    """
    Returns live corporate announcements across NSE and BSE equities, deduplicated.
    """
    filings = get_all_filings(force_refresh=force_refresh, exchange=exchange)
    if category and category.lower() != "all":
        filings = [f for f in filings if f.get("category", "").lower() == category.lower()]
    if search:
        s_low = search.lower().strip()
        filings = [
            f for f in filings
            if s_low in f.get("symbol", "").lower()
            or s_low in f.get("companyName", "").lower()
            or s_low in f.get("headline", "").lower()
            or s_low in f.get("details", "").lower()
        ]
    return filings[:150]


@app.get("/api/filings/watchlist")
def watchlist_filings(
    wl_id: Optional[str] = Query(None, description="Specific watchlist ID or null for all watchlists"),
    category: Optional[str] = Query(None, description="Filter by category"),
    exchange: Optional[str] = Query(None, description="Filter by exchange"),
    search: Optional[str] = Query(None, description="Search keyword")
):
    """
    Returns corporate filings filtered exclusively to stocks present in user watchlists.
    """
    lists = load_watchlists()
    symbols_to_check = []
    if wl_id and wl_id.lower() != "all":
        target = next((w for w in lists if w.get("id") == wl_id), None)
        if target:
            symbols_to_check = target.get("symbols", [])
    else:
        # Collect symbols across all watchlists
        all_syms = set()
        for w in lists:
            for s in w.get("symbols", []):
                all_syms.add(s)
        symbols_to_check = list(all_syms)

    filings = get_watchlist_filings(symbols_to_check, exchange=exchange)
    if category and category.lower() != "all":
        filings = [f for f in filings if f.get("category", "").lower() == category.lower()]
    if search:
        s_low = search.lower().strip()
        filings = [
            f for f in filings
            if s_low in f.get("symbol", "").lower()
            or s_low in f.get("companyName", "").lower()
            or s_low in f.get("headline", "").lower()
            or s_low in f.get("details", "").lower()
        ]
    return filings[:150]


@app.get("/api/filings/symbol/{symbol}")
def symbol_filings(symbol: str):
    """Fetches announcements for a single stock."""
    return get_symbol_filings(symbol)


# ==========================================
# BULK, BLOCK, SAST & INSIDER TRADING DEALS API
# ==========================================

@app.get("/api/deals/stock/{symbol}")
def stock_deals(symbol: str):
    """
    Returns Bulk Deals, Block Deals, SAST Takeover filings, and PIT Insider Trading filings
    for a single stock.
    """
    try:
        return get_deals_for_symbol(symbol)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch stock deals: {str(e)}")


@app.get("/api/deals/market")
def market_deals(
    request: Request,
    exchange: str = Query("ALL", description="ALL, NSE, or BSE"),
    type: str = Query("ALL", description="ALL, BULK, or BLOCK"),
    year: str = Query("ALL", description="ALL, 2026, 2025, 2024, 2023"),
    category: str = Query("ALL", description="ALL, Market Titans, Deep Value & Special Situations, SME & Microcap High-Alpha, Institutional / Funds"),
    trade_nature: str = Query("ALL", description="ALL, INTRADAY, or DELIVERY"),
    is_intraday: Optional[bool] = Query(None, description="Filter for intraday deals"),
    tracked_only: bool = Query(False, description="Filter for tracked super investors and institutions"),
    search: Optional[str] = Query(None, description="Search by symbol, company, or client name"),
    limit: int = Query(500, description="Max records to return"),
    offset: int = Query(0, description="Pagination offset")
):
    """
    Returns filtered Bulk and Block deals executed across NSE & BSE with multi-year historical archives.
    """
    def _fetch_deals():
        return get_market_deals_filtered(
            exchange=exchange,
            deal_type=type,
            year=year,
            category=category,
            trade_nature=trade_nature,
            is_intraday=is_intraday,
            tracked_only=tracked_only,
            search=search or "",
            limit=limit,
            offset=offset
        )

    # Cache unfiltered default queries via pre-serialized ETag byte cache for instant tab switches
    if not search and offset == 0 and is_intraday is None and exchange == "ALL" and type == "ALL" and year == "ALL" and category == "ALL" and trade_nature == "ALL":
        return response_cache.serve(
            request,
            f"deals:market:tracked={int(tracked_only)}:limit={limit}",
            _fetch_deals,
            ttl_seconds=120.0,
        )
    return _fetch_deals()


@app.get("/api/deals/stats")
def deals_stats():
    """Returns aggregate summary statistics for Bulk & Block deals across NSE & BSE."""
    return get_deals_summary_stats()


@app.get("/api/deals/archive/coverage")
def deals_coverage():
    """Returns verified historical deal archive coverage intervals (Ledger model)."""
    return get_deal_coverage_summary()


@app.post("/api/deals/archive/backfill")
def deals_archive_backfill(
    from_date: str = Query(..., description="Start date (YYYY-MM-DD or DD-MM-YYYY)"),
    to_date: str = Query(..., description="End date (YYYY-MM-DD or DD-MM-YYYY)"),
    deal_type: str = Query("ALL", description="ALL, BULK, or BLOCK")
):
    """
    Backfills historical deals directly from official NSE archive CSVs from 2020 to present.
    """
    return backfill_historical_exchange_deals(from_date, to_date, deal_type=deal_type)


@app.get("/api/deals/tracked")
def tracked_deals(limit: int = Query(100, description="Max records to return")):
    """Returns all deals executed by tracked marquee investors, HNIs, and institutions."""
    return get_tracked_entity_trades(limit=limit)


@app.get("/api/deals/insider")
def market_insider_deals(
    search: Optional[str] = Query(None, description="Filter by symbol, company, or disclosure title"),
    limit: int = Query(200, ge=10, le=500),
):
    """Returns market-wide SEBI PIT Insider Trading (Reg 7(2)) and SAST (Reg 29) disclosures."""
    import deals_service
    res = deals_service.get_market_insider_and_sast_filings(search=search, limit=limit)
    res["meta"] = build_freshness_meta(
        source="NSE Announcements + terminal.db",
        as_of=datetime.now().strftime("%Y-%m-%d"),
        freshness="live" if res.get("items") else "unavailable",
    )
    return res


@app.get("/api/deals/entities")
def list_entities():
    """Returns list of tracked investors & institutions with deal counts."""
    return get_tracked_entities()


@app.post("/api/deals/entities")
def add_entity(payload: AddEntityRequest):
    """Adds a new entity or super investor to track across bulk/block deals."""
    success = add_tracked_entity(payload.name, payload.category or "Super Investor", payload.description or "")
    if not success:
        raise HTTPException(status_code=400, detail="Entity name cannot be blank")
    return {"status": "success", "name": payload.name.upper()}


@app.delete("/api/deals/entities/{name}")
def delete_entity(name: str):
    """Removes an entity from tracking."""
    remove_tracked_entity(name)
    return {"status": "deleted", "name": name}


@app.post("/api/deals/sync")
def force_sync_deals():
    """Manually triggers sync of today's exchange bulk and block deals."""
    stats = sync_exchange_deals()
    return {"status": "synced", "stats": stats}


# ============================================================================
# SYSTEM HEALTH & BACKGROUND SYNC ENDPOINTS (STAGE 3)
# ============================================================================

@app.get("/api/breadth/sector-ema-timeseries")
def get_sector_ema_breadth_timeseries_endpoint(
    request: Request,
    ema: str = Query("40w", description="Weekly EMA period: 4w, 20w, 30w, 40w, 52w, high52, low52, early"),
    weeks: int = Query(52, ge=8, le=104, description="Number of weeks to return"),
):
    """Returns weekly historical % of stocks above the selected weekly EMA for all sectors."""
    import breadth_service
    ttl = 180.0 if is_indian_market_open() else 900.0
    return response_cache.serve(
        request,
        f"sector_ema_ts:{ema}:{weeks}",
        lambda: breadth_service.get_sector_ema_breadth_timeseries(ema_period=ema, weeks=weeks),
        ttl_seconds=ttl,
    )


@app.get("/api/system/health")
def get_system_health():
    """
    Returns IST market hours state, table row counts from data/terminal.db,
    recent sync_log jobs, and upstream feed freshness status.
    """
    import db
    from zoneinfo import ZoneInfo
    IST = ZoneInfo("Asia/Kolkata")
    now_ist = datetime.now(IST)

    # Check IST Market Open (Mon-Fri 09:15-15:45 IST, excluding holidays)
    from quote_service import NSE_HOLIDAYS
    is_weekday = now_ist.weekday() < 5
    not_holiday = now_ist.date().isoformat() not in NSE_HOLIDAYS
    market_open_time = now_ist.replace(hour=9, minute=15, second=0, microsecond=0)
    market_close_time = now_ist.replace(hour=15, minute=45, second=0, microsecond=0)
    market_open = is_weekday and not_holiday and (market_open_time <= now_ist <= market_close_time)

    # Query table counts and recent sync logs
    table_counts = {}
    recent_jobs = []
    source_health = {}
    try:
        with db.get_db_connection() as conn:
            cursor = conn.cursor()
            tables = [
                "symbols", "index_constituents", "eod_bhavcopy", "adjusted_ohlcv",
                "fundamentals", "corporate_deals", "filings", "watchlists",
                "watchlist_items", "portfolios", "portfolio_holdings", "cache_kv", "sync_log"
            ]
            for t in tables:
                cursor.execute(f"SELECT count(*) as cnt FROM {t};")
                table_counts[t] = cursor.fetchone()["cnt"]

            cursor.execute("SELECT id, job_name, started_at, finished_at, status, rows_updated, error_message FROM sync_log ORDER BY id DESC LIMIT 10;")
            recent_jobs = [dict(r) for r in cursor.fetchall()]

            cursor.execute("""
                SELECT job_name,
                       MAX(CASE WHEN status = 'SUCCESS' THEN COALESCE(finished_at, started_at) END) AS last_success_at,
                       MAX(CASE WHEN status = 'FAILED' THEN COALESCE(finished_at, started_at) END) AS last_failure_at
                FROM sync_log
                GROUP BY job_name;
            """)
            for r in cursor.fetchall():
                jn = r["job_name"]
                latest_for_job = next((j for j in recent_jobs if j.get("job_name") == jn), None)
                source_health[jn] = {
                    "latest_status": latest_for_job.get("status") if latest_for_job else "unknown",
                    "last_success_at": r["last_success_at"],
                    "last_failure_at": r["last_failure_at"],
                    "latest_error": latest_for_job.get("error_message") if latest_for_job else None,
                }
    except Exception as e:
        logger.error(f"Error querying system health: {e}")

    # Determine NSE/source sync freshness from the latest relevant sync job (not any of last 10)
    nse_status = "seeded_local"
    relevant_jobs = [j for j in recent_jobs if j.get("job_name") in ("eod", "masters", "fundamentals", "filings", "full_pipeline")]
    if relevant_jobs:
        latest_rel = relevant_jobs[0]
        if latest_rel.get("status") == "FAILED":
            nse_status = "error"
        elif latest_rel.get("status") == "SUCCESS":
            ts_str = latest_rel.get("finished_at") or latest_rel.get("started_at")
            try:
                dt = datetime.fromisoformat(str(ts_str).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=IST)
                age_hours = (now_ist - dt).total_seconds() / 3600.0
                nse_status = "synced" if age_hours <= 36.0 else "stale"
            except Exception:
                nse_status = "synced"
        else:
            nse_status = "running"

    db_ok = table_counts.get("symbols", 0) > 0 and table_counts.get("adjusted_ohlcv", 0) > 0

    return {
        "data": {
            "status": "healthy" if db_ok else "degraded",
            "market_open": market_open,
            "timestamp_ist": now_ist.isoformat(),
            "active_session": now_ist.strftime("%Y-%m-%d"),
            "table_row_counts": table_counts,
            "last_sync_jobs": recent_jobs,
            "source_health": source_health,
            "upstream_status": {
                "nse_archives": nse_status,
                "yahoo_finance_v8": "active" if db_ok else "unavailable",
                "local_sqlite": "WAL_mode_active" if db_ok else "empty"
            }
        },
        "meta": {
            "source": "system health check",
            "as_of": None,
            "freshness": "unknown",
            "warnings": (["Health check time is not a market-data timestamp."] + ([] if db_ok else ["Database tables are empty; run sync."]))
        }
    }


_SHUTDOWN_CALLBACK = None


def register_shutdown_callback(callback) -> None:
    """Register a callable invoked asynchronously by /api/system/shutdown."""
    global _SHUTDOWN_CALLBACK
    _SHUTDOWN_CALLBACK = callback


def _trigger_process_shutdown() -> None:
    """Invoke the registered shutdown callback or stop the standalone process."""
    time.sleep(0.25)
    if _SHUTDOWN_CALLBACK is not None:
        _SHUTDOWN_CALLBACK()
        return
    if sys.platform == "win32":
        os._exit(0)
    try:
        os.kill(os.getpid(), signal.SIGINT)
    except Exception:
        os._exit(0)


class SystemPrefsUpdate(BaseModel):
    disclaimer_accepted: Optional[bool] = None
    auto_check_updates: Optional[bool] = None
    skipped_version: Optional[str] = None


@app.get("/api/system/info")
def get_system_info_endpoint():
    """Return runtime version, OS/arch, DATA_DIR, and MCP launch metadata."""
    return system_service.get_system_info()


@app.get("/api/system/prefs")
def get_system_prefs():
    """Return persisted user preferences."""
    return user_prefs.load_prefs()


@app.post("/api/system/prefs")
def update_system_prefs(payload: SystemPrefsUpdate):
    """Merge provided preference fields and persist atomically."""
    updates = payload.model_dump(exclude_unset=True, exclude_none=True)
    return user_prefs.save_prefs(updates)


class CodeUpdateApplyRequest(BaseModel):
    branch: Optional[str] = None
    restart: bool = True
    auto_install_deps: bool = True


def _is_local_client_request(request: Request) -> bool:
    """Allow privileged local code-update mutations only from loopback addresses."""
    host = (request.client.host if request.client else "") or ""
    if host in ("127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1"):
        return True
    return False


def _trigger_process_restart() -> None:
    """Cleanly spawn a fresh replacement server instance after releasing port 3000."""
    import subprocess
    time.sleep(0.9)
    try:
        launcher_code = (
            "import time, subprocess, sys; "
            "time.sleep(1.2); "
            "subprocess.Popen(sys.argv[1:])"
        )
        cmd = [sys.executable, "-c", launcher_code, sys.executable, *sys.argv]
        kwargs: Dict[str, Any] = {"cwd": os.getcwd()}
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen(cmd, **kwargs)
    except Exception as exc:
        logger.warning("Could not spawn replacement server process during restart: %s", exc)
    _trigger_process_shutdown()


@app.get("/api/system/update-check")
def check_system_updates(force: bool = Query(False, description="Bypass 24h update check cache")):
    """Check GitHub Releases API for newer versions with 24h cache and offline fallback."""
    return system_service.check_github_update(force=force)


@app.get("/api/system/code-update/status")
def get_code_update_status_endpoint(branch: Optional[str] = Query(None, max_length=64)):
    """Check whether newer application code is available on the configured GitHub repository."""
    try:
        return system_service.get_code_update_status(branch=branch)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _is_trusted_local_origin(request: Request) -> bool:
    """Verify Origin/Referer (when present) matches localhost/loopback or the request Host."""
    from urllib.parse import urlparse
    allowed_hosts = {"127.0.0.1", "::1", "localhost"}
    req_host = (request.headers.get("host") or "").split(":")[0].strip().lower()
    if req_host:
        allowed_hosts.add(req_host)
    for hdr in ("origin", "referer"):
        val = (request.headers.get(hdr) or "").strip()
        if not val:
            continue
        parsed = urlparse(val)
        hdr_host = (parsed.hostname or "").strip().lower()
        if hdr_host not in allowed_hosts:
            return False
    return True


@app.post("/api/system/code-update/apply")
def apply_code_update_endpoint(request: Request, payload: Optional[CodeUpdateApplyRequest] = None):
    """
    Pull the latest code directly from the configured official GitHub repository.
    Restricted strictly to loopback clients with same-origin verification and X-IST-Action header.
    """
    if not _is_local_client_request(request) or not _is_trusted_local_origin(request):
        raise HTTPException(status_code=403, detail="In-app code updates are only allowed from localhost.")
    if (request.headers.get("x-ist-action") or "").strip().lower() != "update":
        raise HTTPException(status_code=400, detail="Missing required update confirmation header.")

    body = payload or CodeUpdateApplyRequest()
    try:
        result = system_service.apply_github_code_update(
            branch=body.branch,
            auto_install_deps=body.auto_install_deps,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if result.get("ok") and result.get("updated") and body.restart:
        result["restarting"] = True
        threading.Thread(target=_trigger_process_restart, daemon=True).start()
    else:
        result["restarting"] = False
    return result


@app.get("/api/system/diagnostics")
def get_system_diagnostics(tail_lines: int = Query(80, ge=10, le=200)):
    """Return sanitized system summary, recent log tail, crash marker, and GitHub issue URL."""
    return system_service.get_diagnostics_bundle(tail_lines=tail_lines)


@app.post("/api/system/diagnostics/ack")
def ack_system_diagnostics():
    """Clear the persisted crash marker after user acknowledgment."""
    cleared = system_service.clear_crash_marker()
    return {"cleared": cleared}


@app.post("/api/system/shutdown")
def shutdown_system():
    """Initiate a clean shutdown of the local server."""
    threading.Thread(target=_trigger_process_shutdown, daemon=True).start()
    return {"status": "shutting_down"}


@app.get("/api/system/bootstrap-status")
def get_system_bootstrap_status():
    """Returns first-run database bootstrap progress and status."""
    import sync_pipeline
    return sync_pipeline.get_bootstrap_status()


@app.post("/api/system/bootstrap")
def trigger_system_bootstrap():
    """Triggers non-blocking first-run market data bootstrap."""
    import sync_pipeline
    sync_pipeline.start_bootstrap_async(force=True)
    return sync_pipeline.get_bootstrap_status()


@app.post("/api/system/sync")
def trigger_system_sync(payload: Optional[Dict[str, Any]] = None):
    """
    Triggers asynchronous synchronization pipeline job:
    job = 'masters' | 'eod' | 'fundamentals' | 'all'
    """
    job = (payload or {}).get("job", "all")
    import sync_pipeline
    import threading
    
    t = threading.Thread(target=sync_pipeline.run_sync_pipeline, args=(job,), daemon=True)
    t.start()
    
    return {
        "data": {
            "status": "queued",
            "job": job,
            "message": f"Synchronization job '{job}' started asynchronously."
        },
        "meta": {
            "source": "sync_pipeline",
            "as_of": datetime.now().isoformat(),
            "freshness": "live",
            "warnings": []
        }
    }


# ============================================================================
# IDEA CONVERGENCE DISCOVERY ENGINE (STAGE 4)
# ============================================================================

@app.get("/api/discovery/convergence")
def get_idea_convergence(
    sector: Optional[str] = Query(None, description="Filter by canonical sector"),
    segment: Optional[str] = Query(None, description="Filter by segment: MAINBOARD or SME"),
    mcap_bucket: Optional[str] = Query(None, description="Filter by Mcap: LARGE, MID, SMALL, MICRO"),
    min_score: float = Query(0.0, description="Minimum total convergence score (0-100)")
):
    """
    Exposes Idea Convergence screener rankings backed 100% by SQLite queries on data/terminal.db.
    Transparent 4-pillar multi-factor model (25% weight each):
    1. Sector Momentum (25%)
    2. Price & Delivery Confirmation (25%)
    3. Smart Money & Catalysts (25%)
    4. Valuation Guardrail (25%)
    """
    import convergence_service
    res = convergence_service.get_idea_convergence_data(
        sector=sector,
        segment=segment,
        mcap_bucket=mcap_bucket,
        min_score=min_score
    )
    return {
        "data": {
            "sector_heatmap": res.get("sector_heatmap", []),
            "custom_sectors": res.get("custom_sectors", []),
            "stocks": res.get("stocks", []),
            "total_count": res.get("total_count", 0)
        },
        "meta": res.get("meta", {
            "source": "NSE Bhavcopy + Corporate Deals + Fundamentals (data/terminal.db)",
            "as_of": datetime.now().isoformat(),
            "freshness": "eod",
            "warnings": []
        })
    }


@app.middleware("http")
async def add_cache_control_header(request, call_next):
    response = await call_next(request)
    path = request.url.path
    has_version_qs = bool(request.query_params.get("v"))
    if path.startswith("/static/") and has_version_qs and path != "/static/sw.js":
        if path.endswith(".js") or path.endswith(".css"):
            # Revalidate JS/CSS bundles on every load so frontend fixes take effect immediately without stale cache traps
            response.headers["Cache-Control"] = "no-cache, must-revalidate"
        else:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    elif path.startswith("/api/"):
        # Preserve ETag / 304 conditional revalidation headers when set by response_cache
        if "etag" in response.headers:
            response.headers["Cache-Control"] = "no-cache"
        elif "cache-control" not in response.headers:
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    elif path in ("/", "/static/index.html", "/static/sw.js", "/sw.js"):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


# Mount static directory for frontend assets
os.makedirs(STATIC_DIR, exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/sw.js")
def serve_root_service_worker():
    sw_path = os.path.join(STATIC_DIR, "sw.js")
    if os.path.exists(sw_path):
        return FileResponse(
            sw_path,
            media_type="application/javascript",
            headers={
                "Service-Worker-Allowed": "/",
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )
    return JSONResponse({"error": "Service worker not found"}, status_code=404)


@app.get("/manifest.webmanifest")
def serve_root_manifest():
    manifest_path = os.path.join(STATIC_DIR, "manifest.webmanifest")
    if os.path.exists(manifest_path):
        return FileResponse(
            manifest_path,
            media_type="application/manifest+json",
            headers={"Cache-Control": "no-cache"},
        )
    return JSONResponse({"error": "Manifest not found"}, status_code=404)


def _serve_static_icon(filename: str, media_type: str):
    icon_path = os.path.join(STATIC_DIR, filename)
    if os.path.exists(icon_path):
        return FileResponse(
            icon_path,
            media_type=media_type,
            headers={"Cache-Control": "public, max-age=86400"},
        )
    return JSONResponse({"error": f"Icon {filename} not found"}, status_code=404)


@app.get("/favicon.ico")
def serve_root_favicon():
    return _serve_static_icon("favicon.ico", "image/x-icon")


@app.get("/apple-touch-icon.png")
def serve_root_apple_touch_icon():
    return _serve_static_icon("apple-touch-icon.png", "image/png")


@app.get("/icon-192.png")
def serve_root_icon_192():
    return _serve_static_icon("icon-192.png", "image/png")


@app.get("/icon-512.png")
def serve_root_icon_512():
    return _serve_static_icon("icon-512.png", "image/png")


@app.get("/icon-maskable-512.png")
def serve_root_icon_maskable_512():
    return _serve_static_icon("icon-maskable-512.png", "image/png")


@app.api_route("/", methods=["GET", "HEAD"])
def serve_index():
    index_path = os.path.join(STATIC_DIR, "index.html")
    if os.path.exists(index_path):
        return FileResponse(
            index_path,
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
                "Expires": "0"
            }
        )
    return JSONResponse({"message": "Frontend static files are being initialized."})
