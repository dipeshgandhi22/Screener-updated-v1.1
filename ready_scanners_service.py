"""
Ready Scanners Engine (`ready_scanners_service.py`)
Institutional-grade quantitative screening engine across the full NSE Mainboard + SME universe.

Computes 115+ authentic, zero-synthetic ready scans across 9 categories:
  1. Core (Stage 2 leaders, New Stage 2, Cheat entry, 40W pullback, Minervini Trend Template, Near pivot, Smart money convergence, Growth with margins)
  2. Convergence & Divergence Pivots (Daily/Weekly Bullish & Bearish RSI Divergence, Bullish MACD Divergence, Hidden Bullish Convergence, EMA Pinch)
  3. Trend & Stage (Stan Weinstein Stages 1-4, Recent Base/Stage Transitions, Golden Cross, Above All Key MAs, MACD, Supertrend)
  4. Strength & Momentum (Top 10% Momentum, Beating Nifty 500/Sector, Buying Pressure, RSI Regimes, Sector Rotation, Shallow Falls, Defensive Gainers)
  5. Breakouts & Chart Patterns (VCP, Blue Sky, Flat Base, Cup with Handle, High Tight Flag, Double Bottom, 3 Weeks Tight, Bollinger Squeeze, NR7, Inside Day, Gap Up)
  6. Volume & Delivery (5W Volume Surge, Stage 2 Rising Volume, Stage 1 Dry-Up, Delivery Spike, 52W Volume High, Unusual 3x Volume, Accumulation)
  7. Results, Growth & Quality (Turnarounds, Margin Expansion, Explosive Growth, Quality at Fair Price, High ROCE/ROE, Low PE/EV-EBITDA, CAN SLIM)
  8. Who's Buying (Promoters, FIIs, DIIs, 2Q Institutional Accumulation, Quiet Accumulation, Fewer Shareholders Rising Price, Heavy Bulk/Block Deal Buying)
  9. Warnings (Stage 3/4 Entries, Distribution Warning, Death Cross, Failed Breakout, Overheated, Promoters Selling, Heavy Deal Selling, Near 52W Low)

Also supports:
  - Day-over-day membership diff (`joined_today`, `left_today`) persisted in `data/ready_scanners_prev_membership.json`
  - Multi-scan intersection (`Combine` mode — exact AND across any 2+ scans)
  - Full constituent table with CMP, 1D%, 1W%, 1M%, RS Rank, Stage, Stage Transition, RSI(14), Vol Ratio, Sector, and Setup Reason.
"""

from __future__ import annotations

import json
import logging
import math
import sqlite3
import threading
import time
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

import numpy as np
import pandas as pd

import db
from app_paths import get_data_path

logger = logging.getLogger("ready_scanners_service")

_SCAN_CACHE_LOCK = threading.Lock()
_SCAN_MEMORY_CACHE: Dict[str, Any] = {"universe": None, "ts": 0.0, "payload": None}
_SYMBOL_SCANS_CACHE: Dict[str, Any] = {"payload_id": None, "by_sym": {}}
_CACHE_TTL_SECONDS = 900  # 15 min in-memory TTL

PREV_MEMBERSHIP_FILE = get_data_path("ready_scanners_prev_membership.json")
READY_SCANNERS_CACHE_FILE = get_data_path("ready_scanners_cache.json")


# ============================================================================
# SCANNER CATALOG METADATA (Order, Categories, Sentiment, Rules)
# ============================================================================

CATEGORY_ORDER: List[Tuple[str, str, str]] = [
    ("core", "Core Alpha Radar", "Primary high-conviction setups uniting Stage 2 leadership, stacked trend averages, pivot readiness, and institutional sponsorship."),
    ("pivots", "Turning-Point Pivots", "Early reversal and continuation inflections detected via RSI/MACD divergences, hidden trend convergence, and EMA coiling."),
    ("trend_stage", "Cycle Stage & Moving Averages", "Full-market Stan Weinstein Stage 1–4 cycle classifications, fresh base inflections, and moving-average crossovers."),
    ("strength_momentum", "Relative Strength & Alpha", "Benchmark-beating momentum deciles, sector-rotation leaders, RSI reset pockets, and low-drawdown compounders."),
    ("patterns_breakouts", "Base Formations & Price Squeezes", "Constructive volatility contractions (VCP), uncharted-high shelves, flat/cup bases, price squeezes, and fresh breakouts."),
    ("volume_delivery", "Footprint & Delivery Flow", "Participation surges across 5-week volume baselines, NSE delivery jumps, stealth base dry-ups, and accumulation."),
    ("results_quality", "Earnings & Capital Quality", "Authentic quarterly earnings accelerations, margin expansions, profit turnarounds, high-ROCE franchises, and value screens."),
    ("whos_buying", "Sponsorship & Ownership Shifts", "Multi-quarter promoter, FII, and DII stake increases paired with exchange bulk/block inflows and float tightening."),
    ("warnings", "Structural Risk & Exit Alerts", "Downside stage breakdowns, failed breakouts, parabolic extensions, and institutional or promoter distribution warnings."),
]


def _scan_meta(
    scan_id: str,
    category: str,
    name: str,
    sentiment: str,
    description: str,
    formula: str,
) -> Dict[str, Any]:
    return {
        "id": scan_id,
        "category": category,
        "name": name,
        "sentiment": sentiment,  # "Bullish" | "Neutral" | "Bearish"
        "description": description,
        "formula": formula,
    }


SCAN_DEFINITIONS: List[Dict[str, Any]] = [
    # --- 1. CORE ALPHA RADAR (12 scans) ---
    _scan_meta("stage2_leaders", "core", "Advancing Cycle Leaders (S2 + RS 80+)", "Bullish",
               "Sustained Stage 2 uptrending leaders ranking in the top 20% of the market with positive monthly drift.",
               "Weinstein Stage 2 & Composite RS ≥ 80 & 1M Return > 0%"),
    _scan_meta("new_stage2", "core", "Fresh Stage 2 Breakout Transition", "Bullish",
               "Entered a confirmed Stage 2 markup on the latest weekly reading after graduating from a prior base.",
               "Current Stage = 2 & Prior 1–4W Stage ≠ 2 & Breakout Vol ≥ 1.2×"),
    _scan_meta("cheat_entry", "core", "Early Mid-Base Coil Entry", "Bullish",
               "Tight 10-day range compression sitting in the upper third of a Stage 1/2A base ahead of the primary breakout pivot.",
               "Stage 1/2A Base & 10D Range < 8% & Close in Upper 35% of Base & Vol Dry-Up"),
    _scan_meta("pullback_40w_stage2", "core", "40W Trend-Support Retest (Stage 2)", "Bullish",
               "Active Stage 2 compounder pulling back calmly to within 5% of its 40-week structural moving average.",
               "Weinstein Stage 2 & Close ≥ Long Trend MA & Within 5% Above 40W/30W MA"),
    _scan_meta("top_10_rs", "core", "Market Top-Decile Strength (RS 90+)", "Bullish",
               "Top 10% strongest listed equities across NSE Mainboard & SME ranked by multi-window relative strength.",
               "Composite RS Percentile Rank ≥ 90"),
    _scan_meta("new_rs_leaders", "core", "Emerging Relative-Strength Surgers", "Bullish",
               "Relative strength rank jumped 20+ percentile points over the past month and now sits at 80 or higher.",
               "RS Rank ≥ 80 & 21D RS Rank Gain ≥ +20 pts"),
    _scan_meta("minervini_trend_template", "core", "Stacked Institutional Uptrend Alignment", "Bullish",
               "Price stacked cleanly above rising 50D, 150D, and 200D averages near 52-week highs with RS 70+.",
               "Close > SMA50 > SMA150 > SMA200 (Rising) & Within 25% of 52W High & RS ≥ 70"),
    _scan_meta("new_52w_high", "core", "Fresh 52-Week Closing Peak", "Bullish",
               "Closed today at a new 52-week closing high with positive session momentum.",
               "Close ≥ 99.5% of 52W Closing High & Day Return > 0%"),
    _scan_meta("breakout_5d", "core", "5-Session Volume-Backed Range Breakout", "Bullish",
               "Cleared its prior 20D/55D resistance shelf within the past 5 sessions on ≥ 1.4× volume.",
               "Breakout Above Prior 20D/55D High (Last 5D) & Vol ≥ 1.4× 20D Avg"),
    _scan_meta("near_pivot", "core", "Tight-At-Pivot Pre-Breakout Watch", "Bullish",
               "Coiling within 3% directly beneath its base pivot with compressed volatility and RS 70+.",
               "Within 3% Below Base Pivot & Stage 1/2 & RS ≥ 70 & Tight Volatility"),
    _scan_meta("smart_money_convergence", "core", "Sponsorship + Stage 2 Alignment", "Bullish",
               "Confirmed Stage 2 uptrend reinforced by rising institutional/promoter stakes or net bulk-deal buying.",
               "Weinstein Stage 2 & (Promoter/FII/DII Holding Up QoQ OR 30D Net Deal Inflow > 0)"),
    _scan_meta("growth_with_margins", "core", "Operating-Margin + Earnings Compounders", "Bullish",
               "Quarterly sales and net profit both up 25%+ YoY alongside year-over-year operating margin expansion.",
               "Rev YoY ≥ 25% & PAT YoY ≥ 25% & OPM YoY Expansion > 0 bps"),

    # --- 2. TURNING-POINT PIVOTS (6 scans) ---
    _scan_meta("bullish_rsi_div_daily", "pivots", "Daily Bullish RSI Reversal Pivot", "Bullish",
               "Price printed a lower swing low while Daily RSI(14) carved a higher low — early downside exhaustion pivot.",
               "Price Swing Low₂ < Low₁ & Daily RSI(14) Low₂ > Low₁ + 2 (within 35D)"),
    _scan_meta("bearish_rsi_div_daily", "pivots", "Daily Bearish RSI Exhaustion Pivot", "Bearish",
               "Price pushed to a higher swing high while Daily RSI(14) printed a lower high — warning of momentum fade.",
               "Price Swing High₂ > High₁ & Daily RSI(14) High₂ < High₁ − 2 (within 35D)"),
    _scan_meta("bullish_rsi_div_weekly", "pivots", "Weekly Structural RSI Bottom Pivot", "Bullish",
               "Higher-timeframe bottoming inflection: Weekly price lower low diverging against higher Weekly RSI(14).",
               "Weekly Swing Low₂ < Low₁ & Weekly RSI(14) Low₂ > Low₁ + 2"),
    _scan_meta("bullish_macd_div", "pivots", "Bullish MACD Impulse Divergence", "Bullish",
               "Undercut prior price swing low while MACD histogram carved a higher trough and turned upward.",
               "Price Swing Low₂ < Low₁ & MACD Histogram₂ > Histogram₁ & Turning Up"),
    _scan_meta("hidden_bullish_conv", "pivots", "Hidden Trend Continuation Convergence", "Bullish",
               "Stage 2 stock formed a higher price trough while RSI reset lower — constructive trend-reload pivot.",
               "Stage 2 & Price Swing Low₂ > Low₁ & Daily RSI(14) Low₂ < Low₁ − 2"),
    _scan_meta("ema_pinch_convergence", "pivots", "Triple-EMA Compression Pinch", "Neutral",
               "10D, 20D, and 50D EMAs coiled inside a ≤ 2.5% band — stored kinetic energy poised for expansion.",
               "(Max(EMA10,20,50) − Min(EMA10,20,50)) / Close ≤ 2.5% & Stage in (1, 2)"),

    # --- 3. CYCLE STAGE & MOVING AVERAGES (18 scans) ---
    _scan_meta("weinstein_stage1_all", "trend_stage", "Cycle Stage 1 · Equilibrium Base", "Neutral",
               "Equities trading sideways around a flattening 30-week average while overhead supply is absorbed.",
               "Weinstein Stage = 1 (Flat 30W SMA & Sideways Base)"),
    _scan_meta("weinstein_stage2_all", "trend_stage", "Cycle Stage 2 · Structural Uptrend", "Bullish",
               "Equities in confirmed Stage 2 markup trading above a rising 30-week trend average.",
               "Weinstein Stage = 2 (Close > Rising 30W SMA)"),
    _scan_meta("weinstein_stage3_all", "trend_stage", "Cycle Stage 3 · Distribution Top", "Neutral",
               "Stocks losing trend velocity after an extended advance and churning near a flattening 30W average.",
               "Weinstein Stage = 3 (Flattening 30W SMA after Advance & High Churn)"),
    _scan_meta("weinstein_stage4_all", "trend_stage", "Cycle Stage 4 · Structural Downtrend", "Bearish",
               "Stocks trading beneath a declining 30-week moving average in an active Stage 4 markdown.",
               "Weinstein Stage = 4 (Close < Falling 30W SMA)"),
    _scan_meta("stage4_to_stage1_base", "trend_stage", "Cycle Flip · Stage 4 → Stage 1 Basing", "Bullish",
               "Former Stage 4 decliners that stabilized over recent weeks and rotated into a Stage 1 floor.",
               "Current Stage = 1 & Stage 2–6 Weeks Ago = 4"),
    _scan_meta("long_stage2_runs", "trend_stage", "Multi-Quarter Stage 2 Compounders (20W+)", "Bullish",
               "Sustained Stage 2 leadership held for 20+ consecutive weeks above the 30W/40W structural anchor.",
               "Weinstein Stage = 2 & Consecutive Stage 2 Weeks ≥ 20 & Above 40W/30W MA"),
    _scan_meta("pullback_50d_uptrend", "trend_stage", "50-Day EMA Retrace Inside Stage 2", "Bullish",
               "Healthy Stage 2 trend resting within 2% of its 50-day EMA while staying above its 200-day average.",
               "Stage 2 & Close > Long MA & |Close − EMA50| / EMA50 ≤ 2%"),
    _scan_meta("back_in_stage2", "trend_stage", "Stage 2 Re-Entry Reclaim", "Bullish",
               "Reclaimed Stage 2 this week after a temporary shakeout dip out of Stage 2 earlier in the past year.",
               "Current Stage = 2 & Prior Week ≠ 2 & Was Stage 2 Earlier in Past 52W"),
    _scan_meta("established_uptrends", "trend_stage", "Seasoned 10W+ Stage 2 Trends", "Bullish",
               "Held an uninterrupted weekly Stage 2 trend structure for at least 10 consecutive weeks.",
               "Weinstein Stage = 2 & Consecutive Stage 2 Weeks ≥ 10"),
    _scan_meta("back_above_50d", "trend_stage", "Fresh 50-Day Average Reclaim", "Bullish",
               "Regained the 50-day average within the last 5 trading days while remaining above the 200-day trend.",
               "Crossed Above 50D MA in Last 5 Sessions & Close > 200D/Long MA"),
    _scan_meta("basing_rs_rising", "trend_stage", "Stage 1 Floor With Rising RS", "Bullish",
               "Still consolidating inside a Stage 1 base while relative strength climbs above the 50th percentile.",
               "Weinstein Stage = 1 & RS Rank ≥ 50 & RS Rank > RS Rank 21D Ago"),
    _scan_meta("stage2_losing_momentum", "trend_stage", "Stage 2 Short-Term Cooling Pause", "Neutral",
               "Core Stage 2 leader (RS 60+) pausing below its 20-day EMA with a mild 1-month pullback.",
               "Stage 2 & RS ≥ 60 & Close < EMA20 & 1M Return < 0%"),
    _scan_meta("golden_cross", "trend_stage", "50D / 200D Bullish Crossover", "Bullish",
               "50-day SMA crossed above the 200-day SMA within the trailing 10 trading sessions.",
               "SMA50 Crossed Above SMA200 Within Last 10 Sessions"),
    _scan_meta("crossed_above_200d", "trend_stage", "Fresh 200-Day Average Reclaim", "Bullish",
               "Closed back above its long-term 200-day moving average within the past 5 sessions.",
               "Close Crossed Above SMA200 (or 30W MA) Within Last 5 Sessions"),
    _scan_meta("above_all_key_mas", "trend_stage", "Full Moving-Average Fan Alignment", "Bullish",
               "Trading above 20D, 50D, 200D, and 40W trend averages with every moving average sloping upward.",
               "Close > EMA20 > EMA50 > SMA200 & All Trend Slopes Positive"),
    _scan_meta("monthly_trend_up", "trend_stage", "10-Month Secular Trend Trigger", "Bullish",
               "Crossed above its 10-month trend average (~200D EMA) within the last 10 sessions.",
               "Close Crossed Above 10-Month (200D) EMA Within Last 10 Sessions"),
    _scan_meta("macd_turned_up", "trend_stage", "Fresh Daily MACD Bullish Cross", "Bullish",
               "Daily MACD(12,26,9) crossed above its signal line within the last 3 trading sessions.",
               "MACD Line Crossed Above Signal Line Within Last 3 Sessions"),
    _scan_meta("supertrend_turned_up", "trend_stage", "Supertrend(10,3) Bullish Flip", "Bullish",
               "Daily Supertrend(10,3) flipped from negative to positive trend bias within the last 5 sessions.",
               "Supertrend(10,3) Flipped Bullish Within Last 5 Sessions"),

    # --- 4. RELATIVE STRENGTH & ALPHA (21 scans) ---
    _scan_meta("top_10_momentum", "strength_momentum", "Multi-Horizon Momentum Top Decile", "Bullish",
               "Top 10% across NSE + SME ranked by composite 1M, 3M, and 6M price momentum.",
               "Composite 1M/3M/6M Momentum Percentile ≥ 90"),
    _scan_meta("beating_nifty500", "strength_momentum", "All-Window Benchmark Outperformers", "Bullish",
               "Consistently outperforming Nifty 500 across 1-month, 3-month, and 6-month lookbacks.",
               "Ret 1M > Nifty500 1M & Ret 3M > Nifty500 3M & Ret 6M > Nifty500 6M"),
    _scan_meta("beating_sector", "strength_momentum", "Intra-Sector Peer Outperformers", "Bullish",
               "Outperforming its own canonical sector median across both 3-month and 6-month timeframes.",
               "Ret 3M > Sector Median 3M & Ret 6M > Sector Median 6M"),
    _scan_meta("top_10_buying_pressure", "strength_momentum", "Top-Decile Close-Location Accumulation", "Bullish",
               "Top 10% market ranking on 20-day volume-weighted buying pressure and upper-range closes.",
               "20D Volume-Weighted Close-Location Accumulation Percentile ≥ 90"),
    _scan_meta("top_2_weekly_gainers", "strength_momentum", "Weekly Velocity Leaders (Top 2%)", "Bullish",
               "Strongest 2% weekly price movers across the entire listed market over the past 5 sessions.",
               "5-Day Return in Top 2% of Universe"),
    _scan_meta("strong_ytd", "strength_momentum", "High-Torque YTD Runners (+50%+)", "Bullish",
               "Advancing 50% or more since the start of the current calendar year.",
               "YTD Price Return ≥ +50%"),
    _scan_meta("overbought_rsi70", "strength_momentum", "High-Thrust Zone (Daily RSI ≥ 70)", "Neutral",
               "Daily RSI(14) at or above 70 — tracks extreme momentum thrust and short-term stretch.",
               "Daily RSI(14) ≥ 70"),
    _scan_meta("short_dip_uptrend", "strength_momentum", "Oversold Snapback Pocket in Stage 2", "Bullish",
               "Primary Stage 2 uptrend experiencing a sharp tactical dip with Daily RSI(14) at 35 or below.",
               "Stage 2 & Daily RSI(14) ≤ 35"),
    _scan_meta("daily_cooloff_weekly_up", "strength_momentum", "Weekly Strength · Daily RSI Reload (40–55)", "Bullish",
               "Weekly RSI(14) holds firm at 60+ while Daily RSI(14) resets calmly into the 40–55 entry pocket.",
               "Weekly RSI(14) ≥ 60 & 40 ≤ Daily RSI(14) ≤ 55"),
    _scan_meta("strong_monthly_rsi", "strength_momentum", "Higher-Timeframe RSI Power (Weekly ≥ 60)", "Bullish",
               "Weekly trend momentum firmly anchored above 60 with positive 3-month price progression.",
               "Weekly RSI(14) ≥ 60 & 3M Return > 0%"),
    _scan_meta("defensive_gainers", "strength_momentum", "Low-Beta Steady Compounders (Beta ≤ 0.8)", "Bullish",
               "Gained 20%+ over the trailing year while keeping realized market beta at or below 0.80.",
               "1Y Return ≥ +20% & Realized Beta vs Nifty 500 ≤ 0.80"),
    _scan_meta("leaders_in_leading_sectors", "strength_momentum", "Top-RS Stocks in Leading Sectors", "Bullish",
               "RS Rank 80+ leaders operating inside sectors sitting in the market's Leading quadrant.",
               "RS Rank ≥ 80 & Sector Quadrant = Leading"),
    _scan_meta("stage2_improving_sector", "strength_momentum", "Stage 2 Early-Cycle Sector Rotations", "Bullish",
               "Confirmed Stage 2 equities emerging inside sectors rotating from Lagging into Improving.",
               "Stage 2 & Sector Quadrant = Improving"),
    _scan_meta("strong_stock_weak_sector", "strength_momentum", "Lone-Wolf Alpha Against Sector Drag", "Neutral",
               "Idiosyncratic RS 90+ leaders powering higher even while their parent sector lags or weakens.",
               "RS Rank ≥ 90 & Sector Quadrant in (Lagging, Weakening)"),
    _scan_meta("stage2_strong_sector", "strength_momentum", "Stage 2 Inside Broad Sector Uptrends", "Bullish",
               "Stage 2 stocks where at least half of all peers in their sector are simultaneously in Stage 2.",
               "Stage 2 & Sector Stage-2 Participation ≥ 50%"),
    _scan_meta("rs_rising_weeks", "strength_momentum", "Stepped Multi-Week RS Expansion", "Bullish",
               "Relative strength rank stepped higher across consecutive 3-week blocks and now sits ≥ 70.",
               "RS Rank ≥ 70 & RS Now > RS 21D Ago > RS 42D Ago"),
    _scan_meta("recovering_mom_stage1", "strength_momentum", "Stage 1 Momentum Ignition", "Bullish",
               "Early price acceleration (+3%+ in 1M, RSI > 50) emerging inside a Stage 1 basing structure.",
               "Stage 1 & 1M Return > 3% & Daily RSI(14) > 50"),
    _scan_meta("shallow_falls", "strength_momentum", "Low-Drawdown Trend Compounders", "Bullish",
               "Up 20%+ over the year while capping maximum peak-to-trough pullback at 15% or less.",
               "1Y Return ≥ +20% & Max Peak-to-Trough Drawdown ≤ 15%"),
    _scan_meta("rs_just_turned_up", "strength_momentum", "Fresh Relative-Strength Inflection", "Bullish",
               "Trailed Nifty 500 over 3 months before flipping into clear outperformance over the past 21 days.",
               "Ret 3M < Benchmark 3M & Ret 1M > Benchmark 1M + 2%"),
    _scan_meta("index_outperformers_1m", "strength_momentum", "1-Month +10% Alpha Spread", "Bullish",
               "Beat the Nifty 500 index by at least +10 percentage points over the last 21 sessions.",
               "(Stock 1M Return − Nifty 500 1M Return) ≥ +10%"),
    _scan_meta("index_outperformers_3m", "strength_momentum", "3-Month +20% Alpha Spread", "Bullish",
               "Beat the Nifty 500 index by at least +20 percentage points over the last 63 sessions.",
               "(Stock 3M Return − Nifty 500 3M Return) ≥ +20%"),
    _scan_meta("accelerating_momentum", "strength_momentum", "Accelerating Weekly Alpha Thrust", "Bullish",
               "Positive weekly gain paired with rising Weekly RSI and monthly benchmark outperformance.",
               "Ret 1W > 2% & Ret 1M > Benchmark 1M & Weekly RSI Rising"),

    # --- 5. BASE FORMATIONS & PRICE SQUEEZES (20 scans) ---
    _scan_meta("near_52w_high_rs70", "patterns_breakouts", "52-Week High Shelf (RS 70+)", "Bullish",
               "Holding within 5% of its 52-week high supported by top-30% composite relative strength.",
               "Within 5% of 52W High & RS Rank ≥ 70"),
    _scan_meta("quiet_before_move", "patterns_breakouts", "Bottom-Decile ATR Compression Base", "Neutral",
               "Daily price amplitude compressed into the quietest 10% of the market inside Stage 1 or 2.",
               "ATR(14)% in Bottom 10% of Universe & Stage in (1, 2)"),
    _scan_meta("bollinger_squeeze", "patterns_breakouts", "6-Month Volatility Band Pinch", "Neutral",
               "20-day Bollinger Bandwidth sits in the narrowest 10% of its trailing 6-month history.",
               "Bollinger Bandwidth Percentile (6M) ≤ 10%"),
    _scan_meta("bollinger_breakout", "patterns_breakouts", "Upper-Band Expansion Breakout", "Bullish",
               "Closed cleanly above upper Bollinger Band(20,2) on at least 1.5× 20-day volume.",
               "Close > Upper BB(20,2) & Prev Close ≤ Upper BB & Vol ≥ 1.5× Vol20"),
    _scan_meta("stochastic_bounce_s2", "patterns_breakouts", "Stage 2 Oversold Stochastic Turn", "Bullish",
               "Stochastic %K crossed above %D out of oversold territory inside an active Stage 2 trend.",
               "Stage 2 & Stoch %K Crossed Above %D Below 25"),
    _scan_meta("nr7_stage2", "patterns_breakouts", "7-Day Narrowest Bar Coil (NR7 · Stage 2)", "Neutral",
               "Today printed the tightest high-low range of the last 7 sessions inside an active Stage 2 uptrend.",
               "Stage 2 & Today Range = Min(Last 7 Sessions Range)"),
    _scan_meta("inside_day_52w_high", "patterns_breakouts", "Inside-Bar Shelf Near 52W High", "Bullish",
               "Containment inside bar within 2% of its 52-week peak — tight supply lock before expansion.",
               "Inside Bar (High ≤ Prev High & Low ≥ Prev Low) & Within 2% of 52W High"),
    _scan_meta("gap_up_volume", "patterns_breakouts", "2× Volume Gap-Up Expansion", "Bullish",
               "Opened 3%+ higher than prior close, held gains into close, and traded ≥ 2× 20D average volume.",
               "(Open / Prev Close − 1) ≥ +3% & Close ≥ Open & Vol ≥ 2× Vol20"),
    _scan_meta("bullish_engulfing_50ema", "patterns_breakouts", "50-Day EMA Engulfing Rebound", "Bullish",
               "Bullish engulfing reversal session anchored within 2.5% of the rising 50-day EMA.",
               "Bullish Engulfing Candle & |Low − EMA50| / EMA50 ≤ 2.5%"),
    _scan_meta("setup_vcp", "patterns_breakouts", "Volatility Contraction Pattern (VCP Coil)", "Bullish",
               "Successive left-to-right range contractions (25D > 15D > 7D) with volume dry-up near pivot.",
               "Stage 2/Trend Aligned & Contracting Ranges (25D > 15D > 7D) & Vol Dry-Up & Within 10% of High"),
    _scan_meta("setup_bluesky", "patterns_breakouts", "Uncharted-High Pre-Breakout Shelf", "Bullish",
               "Constructive tight base sitting immediately below fresh 52W/all-time highs with zero overhead supply.",
               "Within 6% of 52W High & 15D Base < 12% & Stage 2 & RS ≥ 75"),
    _scan_meta("bluesky_breakout", "patterns_breakouts", "Uncharted-High Volume Breakout (10D)", "Bullish",
               "Cleared into open 52W+ territory within the past 10 sessions backed by expanding volume.",
               "New 52W High Breakout (Last 10D) & Vol ≥ 1.4× Vol20"),
    _scan_meta("setup_flat_base", "patterns_breakouts", "Shallow Lateral Box Base (≤ 15% Depth)", "Bullish",
               "5–15 week horizontal consolidation holding depth ≤ 15% after an advance, poised near resistance.",
               "Prior Advance ≥ 15% & 25D–65D Base Depth ≤ 15% & Within 6% of Base High"),
    _scan_meta("setup_cup_handle", "patterns_breakouts", "Rounded Recovery & Tight Upper Handle", "Bullish",
               "12%–38% U-shaped recovery forming a quiet, shallow (≤ 12%) handle in its upper third.",
               "Cup Depth 12–38% & Handle Depth ≤ 12% in Upper 35% & Vol Dry-Up"),
    _scan_meta("setup_high_tight_flag", "patterns_breakouts", "Power Thrust & Compact Flag (+60% Run)", "Bullish",
               "Sharp ≥ 60% thrust over 4–8 weeks digesting sideways in an orderly ≤ 20% flag.",
               "Prior 8W Run ≥ +60% & Current 2–5W Flag Depth ≤ 20%"),
    _scan_meta("setup_double_bottom", "patterns_breakouts", "W-Base Undercut & Pivot Recovery", "Bullish",
               "Dual-trough base where the second low tests or undercuts the first before lifting toward the mid-peak.",
               "Two Lows (within 5% or Undercut) & Mid-Peak ≥ 8% Above Lows & Recovering"),
    _scan_meta("setup_three_weeks_tight", "patterns_breakouts", "3-Week Institutional Close Lock", "Bullish",
               "Three consecutive Friday closes clustered inside a ≤ 2.5% spread during an active Stage 2 run.",
               "Stage 2 & Spread of Last 3 Weekly Closes ≤ 2.5%"),
    _scan_meta("advancing_20_from_bo", "patterns_breakouts", "Open-Run +20% Post-Breakout Trend", "Bullish",
               "Confirmed Stage 2 trend already 20%+ clear of its 12-week breakout base and holding above 50 EMA.",
               "Stage 2 & Close ≥ 1.20 × 12W Base Breakout & Above EMA50"),
    _scan_meta("approaching_52w_high", "patterns_breakouts", "52-Week Peak Approach Band (3%–8%)", "Bullish",
               "Climbing steadily within 3%–8% of its 52-week peak above a rising 20-day EMA.",
               "3% ≤ Distance Below 52W High ≤ 8% & Close > EMA20"),
    _scan_meta("tight_consolidation", "patterns_breakouts", "Low-Volatility Sideways Digestion (Stage 2)", "Bullish",
               "Active Stage 2 stock digesting flat over the past month with tight daily ATR inside 15% of 52W high.",
               "Stage 2 & |1M Return| ≤ 6% & ATR(14)% ≤ 2.8% & Within 15% of 52W High"),

    # --- 6. FOOTPRINT & DELIVERY FLOW (11 scans) ---
    _scan_meta("vol_surge_5w", "volume_delivery", "5-Week Structural Volume Surge (1.5×)", "Bullish",
               "5-week average turnover accelerated to at least 1.5× its trailing 20-week baseline.",
               "5-Week Avg Vol ≥ 1.5× 20-Week Avg Vol"),
    _scan_meta("vol_rising_stage2", "volume_delivery", "Stage 2 Liquidity Expansion", "Bullish",
               "Expanding 5-week participation (≥ 1.2× 20-week average) confirming an active Stage 2 markup.",
               "Stage 2 & 5W Avg Vol ≥ 1.2× 20W Avg Vol"),
    _scan_meta("vol_dryup_stage1", "volume_delivery", "Stage 1 Seller-Exhaustion Dry-Up", "Neutral",
               "Supply absorption inside a Stage 1 base as 5-week volume drops below 75% of its 20-week norm.",
               "Stage 1 & 5W Avg Vol ≤ 0.75× 20W Avg Vol"),
    _scan_meta("vol_spike_upday", "volume_delivery", "2× Short-Term Volume Thrust (Green Close)", "Bullish",
               "5-day average volume doubled the 20-day baseline alongside a positive today close.",
               "5D Avg Vol ≥ 2.0× 20D Avg Vol & Day Return > 0%"),
    _scan_meta("delivery_spike", "volume_delivery", "NSE Delivery Ratio Surge (+20 pts)", "Bullish",
               "Latest NSE deliverable quantity percentage spiked 20+ percentage points over its rolling baseline.",
               "Latest Delivery % − Rolling Avg Delivery % ≥ +20 pts"),
    _scan_meta("rising_delivery_s2", "volume_delivery", "Sustained Stage 2 Delivery Accumulation", "Bullish",
               "Recent delivery percentage running 5+ percentage points above baseline throughout a Stage 2 advance.",
               "Stage 2 & Recent Delivery % ≥ Baseline Delivery % + 5 pts"),
    _scan_meta("vol_52w_high_upday", "volume_delivery", "52-Week Peak Volume Pocket Day (+1%+)", "Bullish",
               "Printed the single highest daily volume of the past year on a +1%+ advancing session.",
               "Today Volume = 52W Max Volume & Day Return > +1%"),
    _scan_meta("unusual_volume_3x", "volume_delivery", "3× Daily Turnover Anomaly", "Neutral",
               "Today's volume expanded to at least 3× its 20-day daily average.",
               "Today Volume ≥ 3.0× 20D Avg Volume"),
    _scan_meta("vol_dryup_uptrend", "volume_delivery", "Quiet-Volume Pullback in Stage 2", "Bullish",
               "Orderly Stage 2 dip over the past week on dried-up volume (< 65% of 20-day average).",
               "Stage 2 & 5D Return < 0% & 5D Avg Vol ≤ 0.65× 20D Avg Vol"),
    _scan_meta("sustained_accumulation", "volume_delivery", "20D/60D Institutional Footprint Build", "Bullish",
               "20-day average volume running 1.25× above 60-day norm while price climbed 10%+ this month.",
               "1M Return ≥ +10% & 20D Avg Vol ≥ 1.25× 60D Avg Vol"),
    _scan_meta("explosive_volume_week", "volume_delivery", "High-Volume Weekly Thrust (+5%+)", "Bullish",
               "Weekly gain of 5%+ backed by 5-day average volume running 1.8× above its 20-day baseline.",
               "Weekly Return ≥ +5% & 5D Avg Vol ≥ 1.8× 20D Avg Vol"),

    # --- 7. EARNINGS & CAPITAL QUALITY (12 scans) ---
    _scan_meta("turnarounds", "results_quality", "Loss-to-Profit Earnings Flip", "Bullish",
               "Swung from a year-ago quarterly net loss into positive net profit in the latest reported quarter.",
               "Year-Ago Quarterly PAT < 0 & Latest Quarterly PAT > 0"),
    _scan_meta("turnaround_breaking_out", "results_quality", "Earnings Turnaround + 20D Price Breakout", "Bullish",
               "Swung to quarterly profit and confirmed a fresh breakout within the past 20 trading sessions.",
               "Turnaround Quarter & Price Breakout Within Last 20 Sessions"),
    _scan_meta("good_numbers_lagged", "results_quality", "Earnings Beat Divergence (Price Lagged)", "Neutral",
               "Quarterly PAT grew 25%+ YoY while price trailed Nifty 500 by 5+ points over the past month.",
               "PAT YoY ≥ 25% & (1M Return − Benchmark 1M) ≤ −5%"),
    _scan_meta("margin_expansion", "results_quality", "Operating Margin Surge (+400 bps YoY)", "Bullish",
               "Operating profit margin jumped 400+ bps YoY alongside 10%+ top-line revenue growth.",
               "OPM YoY Expansion ≥ +400 bps & Revenue YoY ≥ +10%"),
    _scan_meta("explosive_growth", "results_quality", "Hyper-Growth Dual Engine (+35% Rev & PAT)", "Bullish",
               "Both quarterly revenue and net profit accelerated 35%+ year-over-year.",
               "Revenue YoY ≥ +35% & PAT YoY ≥ +35%"),
    _scan_meta("under_owned_growers", "results_quality", "Low-Institution High-Growth Compounders", "Bullish",
               "Quarterly revenue growing 20%+ YoY while combined FII + DII ownership remains below 15%.",
               "Revenue YoY ≥ +20% & Combined Institutional Stake < 15%"),
    _scan_meta("quality_fair_price", "results_quality", "High-ROCE Reasonable Valuation (Stage 1/2)", "Bullish",
               "ROCE ≥ 20%, conservative leverage (D/E ≤ 0.5), P/E ≤ 30×, and constructive Stage 1 or 2 price trend.",
               "ROCE ≥ 20% & D/E ≤ 0.5 & PE ≤ 30 & Stage in (1, 2)"),
    _scan_meta("high_returns", "results_quality", "Elite Capital Efficiency (ROCE 25% · ROE 20%)", "Bullish",
               "Top-tier capital stewards generating 25%+ ROCE alongside 20%+ Return on Equity.",
               "ROCE ≥ 25% & ROE ≥ 20%"),
    _scan_meta("low_pe_high_returns", "results_quality", "Deep-Value Capital Compounders (PE ≤ 15)", "Bullish",
               "Trading at 15× earnings or lower while delivering 20%+ Return on Capital Employed.",
               "0 < PE ≤ 15 & ROCE ≥ 20%"),
    _scan_meta("low_ev_ebitda_growth", "results_quality", "Low EV/EBITDA With +15% Sales Growth", "Bullish",
               "Enterprise multiple EV/EBITDA ≤ 8× paired with 15%+ quarterly revenue expansion.",
               "0 < EV/EBITDA ≤ 8 & Revenue YoY ≥ 15%"),
    _scan_meta("below_book_roe", "results_quality", "Sub-Book Value With Positive ROE (≥ 12%)", "Bullish",
               "Priced below book value (P/B < 1.0×) while generating a healthy 12%+ Return on Equity.",
               "0 < P/B < 1.0 & ROE ≥ 12%"),
    _scan_meta("canslim_style", "results_quality", "Earnings-Backed Stage 2 Peak Leaders", "Bullish",
               "25%+ quarterly profit growth paired with RS 80+, Stage 2 momentum, and proximity to 52W highs.",
               "PAT YoY ≥ 25% & RS ≥ 80 & Within 15% of 52W High & Stage 2"),

    # --- 8. SPONSORSHIP & OWNERSHIP SHIFTS (9 scans) ---
    _scan_meta("promoters_buying", "whos_buying", "Promoter Stake Increase (Latest Qtr)", "Bullish",
               "Controlling promoters raised shareholding by +0.25 percentage points or more in the latest filing.",
               "Latest Promoter Holding − Prior Quarter ≥ +0.25%"),
    _scan_meta("promoters_buying_3q", "whos_buying", "3-Quarter Continuous Promoter Buying", "Bullish",
               "Promoter ownership stepped up across three consecutive quarterly disclosures.",
               "Promoter Holding Rising Across Trailing 3 Quarters"),
    _scan_meta("fiis_buying", "whos_buying", "Foreign Institutional (FII) Stake Hike", "Bullish",
               "FII shareholding increased by 1.0 percentage point or more in the latest quarter.",
               "Latest FII Holding − Prior Quarter ≥ +1.0%"),
    _scan_meta("diis_buying", "whos_buying", "Domestic Mutual Fund / DII Accumulation", "Bullish",
               "DII shareholding increased by 1.0 percentage point or more in the latest quarter.",
               "Latest DII Holding − Prior Quarter ≥ +1.0%"),
    _scan_meta("inst_up_2q", "whos_buying", "2-Quarter Institutional Ownership Build", "Bullish",
               "Combined FII + DII stake climbed for two consecutive quarterly filings.",
               "FII + DII Stake Rising 2 Consecutive Quarters"),
    _scan_meta("quiet_accumulation", "whos_buying", "Stealth Institutional Absorption in Base", "Bullish",
               "FII + DII stake increased 2 quarters running while stock consolidates quietly within ±8%.",
               "Institutions Up 2Q & Stage in (1, 2) & |1M Return| ≤ 8%"),
    _scan_meta("fewer_shareholders_rising", "whos_buying", "Float Tightening With Rising Price", "Bullish",
               "Public shareholder count dropped 5%+ QoQ as strong hands absorbed supply into a 3M uptrend.",
               "Shareholder Count QoQ ≤ −5% & 3M Return > 0%"),
    _scan_meta("heavy_deal_buying", "whos_buying", "30-Day Net Bulk/Block Deal Inflows", "Bullish",
               "Net NSE/BSE bulk and block deal buying exceeded ₹2 Cr over the trailing 30 days.",
               "30D Net Bulk/Block Deal Value > ₹2 Cr (Buy > Sell)"),
    _scan_meta("smart_money_breakout", "whos_buying", "Ownership Inflow + 10D Range Breakout", "Bullish",
               "Broke out within the last 10 sessions backed by promoter/institutional stake hikes or bulk deals.",
               "Breakout Within 10D & (Promoter/FII/DII Up OR Net Deal Buying 30D)"),

    # --- 9. STRUCTURAL RISK & EXIT ALERTS (16 scans) ---
    _scan_meta("declining_lagging", "warnings", "Stage 4 Market Laggards (RS ≤ 20)", "Bearish",
               "Confirmed Stage 4 downtrending equities trapped in the weakest 20% by relative strength.",
               "Weinstein Stage = 4 & RS Rank ≤ 20"),
    _scan_meta("new_52w_low", "warnings", "Fresh 52-Week Closing Trough", "Bearish",
               "Closed today at a new 52-week closing low with negative session momentum.",
               "Close ≤ 100.5% of 52W Closing Low & Day Return < 0%"),
    _scan_meta("top_2_weekly_losers", "warnings", "Steepest Weekly Decliners (Bottom 2%)", "Bearish",
               "Worst 2% weekly price performers across the listed market over the last 5 sessions.",
               "5-Day Return in Bottom 2% of Universe"),
    _scan_meta("distribution_warning", "warnings", "Stage 3/4 Ownership & Deal Exit Alert", "Bearish",
               "Stock sits in Stage 3 topping or Stage 4 decline alongside insider/institutional selling or deal outflows.",
               "Stage in (3, 4) & (Promoter/Inst Down QoQ OR Net Deal Selling 30D)"),
    _scan_meta("entered_stage3", "warnings", "Fresh Stage 3 Topping Transition", "Bearish",
               "Exited Stage 2 and slipped into Stage 3 distribution on the latest weekly reading.",
               "Current Stage = 3 & Prior 1–4W Stage = 2"),
    _scan_meta("entered_stage4", "warnings", "Fresh Stage 4 Breakdown Transition", "Bearish",
               "Broken down into confirmed Stage 4 decline on the latest weekly reading.",
               "Current Stage = 4 & Prior 1–4W Stage ≠ 4"),
    _scan_meta("death_cross", "warnings", "50D / 200D Bearish Crossover", "Bearish",
               "50-day SMA crossed below the 200-day SMA within the trailing 10 sessions.",
               "SMA50 Crossed Below SMA200 Within Last 10 Sessions"),
    _scan_meta("crossed_below_200d", "warnings", "200-Day Average Support Breach (5D)", "Bearish",
               "Closed below its long-term 200-day moving average within the past 5 trading sessions.",
               "Close Crossed Below SMA200 (or 30W MA) Within Last 5 Sessions"),
    _scan_meta("macd_turned_down", "warnings", "Fresh Daily MACD Bearish Cross", "Bearish",
               "Daily MACD(12,26,9) crossed below its signal line within the last 3 sessions.",
               "MACD Line Crossed Below Signal Line Within Last 3 Sessions"),
    _scan_meta("supertrend_turned_down", "warnings", "Supertrend(10,3) Bearish Flip", "Bearish",
               "Daily Supertrend(10,3) flipped bearish within the trailing 5 sessions.",
               "Supertrend(10,3) Flipped Bearish Within Last 5 Sessions"),
    _scan_meta("gap_down_volume", "warnings", "2× Volume Gap-Down Liquidation", "Bearish",
               "Opened 3%+ lower than prior close, closed weak, and traded ≥ 2× 20-day average volume.",
               "(Open / Prev Close − 1) ≤ −3% & Close ≤ Open & Vol ≥ 2× Vol20"),
    _scan_meta("failed_breakout", "warnings", "5-Day False Breakout Bull-Trap", "Bearish",
               "Poked above its 20-day resistance pivot during the last 5 sessions before failing back underneath.",
               "High > Prior 20D High (Last 5D) & Today Close < Prior 20D High × 0.985"),
    _scan_meta("promoters_selling_2q", "warnings", "2-Quarter Consecutive Promoter Dilution", "Bearish",
               "Promoter ownership declined across two consecutive quarterly disclosures.",
               "Promoter Holding Down 2 Consecutive Quarters"),
    _scan_meta("heavy_deal_selling", "warnings", "30-Day Net Bulk/Block Deal Outflows", "Bearish",
               "Net NSE/BSE bulk and block deal selling exceeded ₹2 Cr over the past 30 days.",
               "30D Net Bulk/Block Deal Value < −₹2 Cr (Sell > Buy)"),
    _scan_meta("overheated", "warnings", "Parabolic Extension Alert (Weekly RSI > 80)", "Bearish",
               "Weekly RSI exceeds 80 while price trades 30%+ stretched above its long-term trend average.",
               "Weekly RSI(14) > 80 & Close ≥ 1.30 × Long Trend MA"),
    _scan_meta("near_52w_low", "warnings", "52-Week Floor Proximity (Within 3%)", "Bearish",
               "Trading within 3% of its trailing 52-week low price.",
               "Close ≤ 1.03 × 52W Low"),
]

SCAN_META_BY_ID: Dict[str, Dict[str, Any]] = {s["id"]: s for s in SCAN_DEFINITIONS}


# ============================================================================
# FAST INDICATOR & PATTERN HELPERS (PURE NUMPY / ZERO SYNTHETIC DATA)
# ============================================================================

def _ema_series(arr: np.ndarray, span: int) -> np.ndarray:
    n = len(arr)
    out = np.empty(n, dtype=np.float64)
    if n == 0:
        return out
    alpha = 2.0 / (span + 1.0)
    out[0] = arr[0]
    for i in range(1, n):
        out[i] = alpha * arr[i] + (1.0 - alpha) * out[i - 1]
    return out


def _sma_series(arr: np.ndarray, window: int) -> np.ndarray:
    n = len(arr)
    out = np.full(n, np.nan, dtype=np.float64)
    if n < window or window <= 0:
        return out
    csum = np.cumsum(arr, dtype=np.float64)
    csum[window:] = csum[window:] - csum[:-window]
    out[window - 1:] = csum[window - 1:] / window
    return out


def _rsi_series(close: np.ndarray, period: int = 14) -> np.ndarray:
    n = len(close)
    out = np.full(n, np.nan, dtype=np.float64)
    if n <= period:
        return out
    diff = np.diff(close)
    gain = np.where(diff > 0, diff, 0.0)
    loss = np.where(diff < 0, -diff, 0.0)
    avg_g = np.mean(gain[:period])
    avg_l = np.mean(loss[:period])
    out[period] = 100.0 if avg_l == 0 else (100.0 - 100.0 / (1.0 + avg_g / avg_l))
    for i in range(period, len(diff)):
        avg_g = (avg_g * (period - 1) + gain[i]) / period
        avg_l = (avg_l * (period - 1) + loss[i]) / period
        out[i + 1] = 100.0 if avg_l == 0 else (100.0 - 100.0 / (1.0 + avg_g / avg_l))
    return out


def _atr_series(high: np.ndarray, low: np.ndarray, close: np.ndarray, period: int = 14) -> np.ndarray:
    n = len(close)
    out = np.full(n, np.nan, dtype=np.float64)
    if n <= period:
        return out
    tr = np.empty(n, dtype=np.float64)
    tr[0] = high[0] - low[0]
    prev_c = close[:-1]
    tr[1:] = np.maximum(high[1:] - low[1:], np.maximum(np.abs(high[1:] - prev_c), np.abs(low[1:] - prev_c)))
    atr = np.mean(tr[1:period + 1])
    out[period] = atr
    for i in range(period + 1, n):
        atr = (atr * (period - 1) + tr[i]) / period
        out[i] = atr
    return out


def _supertrend_bullish(high: np.ndarray, low: np.ndarray, close: np.ndarray, period: int = 10, mult: float = 3.0) -> np.ndarray:
    n = len(close)
    bull = np.ones(n, dtype=bool)
    if n <= period + 2:
        return bull
    atr = _atr_series(high, low, close, period)
    hl2 = (high + low) * 0.5
    upper = hl2 + mult * atr
    lower = hl2 - mult * atr
    f_upper = np.copy(upper)
    f_lower = np.copy(lower)
    for i in range(period + 1, n):
        if np.isnan(f_upper[i - 1]):
            continue
        f_upper[i] = upper[i] if (upper[i] < f_upper[i - 1] or close[i - 1] > f_upper[i - 1]) else f_upper[i - 1]
        f_lower[i] = lower[i] if (lower[i] > f_lower[i - 1] or close[i - 1] < f_lower[i - 1]) else f_lower[i - 1]
        if bull[i - 1]:
            bull[i] = close[i] >= f_lower[i]
        else:
            bull[i] = close[i] > f_upper[i]
    return bull


def _detect_pivots(arr: np.ndarray, left: int = 3, right: int = 3) -> Tuple[List[int], List[int]]:
    n = len(arr)
    win = left + right + 1
    if n < win:
        return [], []
    windows = np.lib.stride_tricks.sliding_window_view(arr, win)
    center = windows[:, left]
    is_min = (center == np.min(windows, axis=1)) & (np.sum(windows == center[:, None], axis=1) == 1)
    is_max = (center == np.max(windows, axis=1)) & (np.sum(windows == center[:, None], axis=1) == 1)
    lows = (np.flatnonzero(is_min) + left).tolist()
    highs = (np.flatnonzero(is_max) + left).tolist()
    return lows, highs


def _compute_weekly_stages(w_close: np.ndarray) -> Tuple[List[int], np.ndarray]:
    """
    Computes Stan Weinstein Stage (1, 2, 3, 4) for every weekly bar using the canonical
    30-week SMA (adapting smoothly down to available history when <35 weekly bars exist).
    """
    nw = len(w_close)
    stages = [1] * nw
    if nw < 6:
        return stages, np.full(nw, np.nan)
    ma_len = 30 if nw >= 34 else max(8, int(nw * 0.6))
    w_ma = _sma_series(w_close, ma_len)
    # Fill initial NaNs with expanding mean so early bars never break
    for i in range(nw):
        if np.isnan(w_ma[i]):
            w_ma[i] = float(np.mean(w_close[:i + 1]))

    slope_lb = 4 if nw >= 12 else 2
    for i in range(slope_lb, nw):
        c = w_close[i]
        m = w_ma[i]
        m_prev = w_ma[i - slope_lb]
        if m <= 0 or m_prev <= 0:
            stages[i] = 1
            continue
        slope_pct = ((m - m_prev) / m_prev) * 100.0
        dist_pct = ((c - m) / m) * 100.0
        # Recent 12-week prior return to distinguish Stage 1 (after decline/flat) vs Stage 3 (after advance)
        lb12 = max(0, i - 12)
        prior_ret = ((w_close[i] - w_close[lb12]) / w_close[lb12]) * 100.0 if w_close[lb12] > 0 else 0.0
        if c > m and slope_pct > 0.35 and dist_pct > -1.0:
            stages[i] = 2
        elif c < m and slope_pct < -0.35 and dist_pct < 1.0:
            stages[i] = 4
        else:
            # Flat/turning MA: Stage 3 if coming off an extended run or prev was Stage 2 and losing slope, else Stage 1
            prev_s = stages[i - 1]
            if prev_s in (2, 3) and (prior_ret > 15.0 or dist_pct > 2.0):
                stages[i] = 3
            else:
                stages[i] = 1
    return stages, w_ma


def _load_shareholding_signals() -> Dict[str, Dict[str, Any]]:
    """Extracts authentic QoQ promoter, FII, DII, institutional, and shareholder count trends."""
    out: Dict[str, Dict[str, Any]] = {}
    p = get_data_path("shareholding_cache.json")
    if not p.exists():
        return out
    try:
        with open(p, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return out

    def _parse_num_list(vals: List[Any]) -> List[Optional[float]]:
        res = []
        for v in vals or []:
            try:
                s = str(v).replace("%", "").replace(",", "").strip()
                res.append(float(s) if s and s != "-" else None)
            except Exception:
                res.append(None)
        return res

    for k, v in raw.items():
        if not isinstance(v, dict):
            continue
        sym = str(v.get("symbol") or k).replace(".NS", "").replace(".BO", "").strip().upper()
        if not sym:
            continue
        rows = {str(r.get("name", "")).lower(): _parse_num_list(r.get("values") or []) for r in (v.get("rows") or []) if isinstance(r, dict)}
        prom = rows.get("promoters") or []
        fii = rows.get("fiis") or []
        dii = rows.get("diis") or []
        shs = rows.get("no. of shareholders") or []

        def _delta(arr: List[Optional[float]], back: int = 1) -> Optional[float]:
            valid = [x for x in arr if x is not None]
            if len(valid) <= back:
                return None
            return round(valid[-1] - valid[-1 - back], 3)

        def _streak_up(arr: List[Optional[float]], count: int) -> bool:
            valid = [x for x in arr if x is not None]
            if len(valid) < count + 1:
                return False
            return all(valid[-1 - i] > valid[-2 - i] for i in range(count))

        def _streak_down(arr: List[Optional[float]], count: int) -> bool:
            valid = [x for x in arr if x is not None]
            if len(valid) < count + 1:
                return False
            return all(valid[-1 - i] < valid[-2 - i] for i in range(count))

        inst_series: List[Optional[float]] = []
        mlen = max(len(fii), len(dii))
        for i in range(mlen):
            fv = fii[i] if i < len(fii) else None
            dv = dii[i] if i < len(dii) else None
            if fv is not None or dv is not None:
                inst_series.append((fv or 0.0) + (dv or 0.0))

        sh_qoq_pct = None
        valid_sh = [x for x in shs if x is not None and x > 0]
        if len(valid_sh) >= 2:
            sh_qoq_pct = round(((valid_sh[-1] - valid_sh[-2]) / valid_sh[-2]) * 100.0, 2)

        inst_latest = v.get("institutional")
        if inst_latest is None and inst_series:
            inst_latest = inst_series[-1]

        out[sym] = {
            "promoter": v.get("promoter"),
            "fii": v.get("fii"),
            "dii": v.get("dii"),
            "institutional": inst_latest,
            "prom_qoq": _delta(prom, 1),
            "prom_up_3q": _streak_up(prom, 3),
            "prom_down_2q": _streak_down(prom, 2),
            "fii_qoq": _delta(fii, 1),
            "dii_qoq": _delta(dii, 1),
            "inst_qoq": _delta(inst_series, 1),
            "inst_up_2q": _streak_up(inst_series, 2),
            "sh_qoq_pct": sh_qoq_pct,
        }
    return out


def _load_deals_signals(days_back: int = 35) -> Dict[str, Dict[str, Any]]:
    """Aggregates authentic NSE/BSE bulk & block deal net buying/selling over the past N days."""
    out: Dict[str, Dict[str, Any]] = {}
    cutoff = (datetime.now() - timedelta(days=days_back)).strftime("%Y-%m-%d")
    try:
        with db.get_db_connection() as conn:
            rows = conn.execute("""
                SELECT UPPER(symbol) AS sym, UPPER(buy_sell) AS side,
                       COALESCE(value_cr, 0.0) AS val_cr, client_name,
                       COALESCE(is_tracked, 0) AS tracked
                FROM deals
                WHERE COALESCE(iso_date, date) >= ?
            """, (cutoff,)).fetchall()
        agg = defaultdict(lambda: {"buy_cr": 0.0, "sell_cr": 0.0, "buyers": set(), "tracked_buy": False})
        for r in rows:
            sym = str(r["sym"] or "").replace(".NS", "").replace(".BO", "").strip()
            if not sym:
                continue
            val = float(r["val_cr"] or 0.0)
            side = str(r["side"] or "")
            if "BUY" in side or side == "B":
                agg[sym]["buy_cr"] += val
                if r["client_name"]:
                    agg[sym]["buyers"].add(str(r["client_name"]).strip().upper())
                if r["tracked"]:
                    agg[sym]["tracked_buy"] = True
            elif "SELL" in side or side == "S":
                agg[sym]["sell_cr"] += val
        for sym, d in agg.items():
            out[sym] = {
                "net_cr": round(d["buy_cr"] - d["sell_cr"], 2),
                "buy_cr": round(d["buy_cr"], 2),
                "sell_cr": round(d["sell_cr"], 2),
                "distinct_buyers": len(d["buyers"]),
                "tracked_buy": d["tracked_buy"],
            }
    except Exception as e:
        logger.debug(f"Deals signal load warning: {e}")
    return out


def _load_fundamental_and_results_signals() -> Dict[str, Dict[str, Any]]:
    """Loads authentic quarterly results and fundamentals metrics from terminal.db."""
    out: Dict[str, Dict[str, Any]] = {}
    try:
        with db.get_db_connection() as conn:
            # 1. fundamentals table
            for r in conn.execute("SELECT * FROM fundamentals").fetchall():
                sym = str(r["symbol"] or "").replace(".NS", "").replace(".BO", "").strip().upper()
                if not sym:
                    continue
                out[sym] = {
                    "market_cap_cr": r["market_cap_cr"],
                    "pe": r["pe"],
                    "pb": r["pb"],
                    "ev_ebitda": r["ev_ebitda"],
                    "roe": r["roe"],
                    "roce": r["roce"],
                    "debt_to_equity": r["debt_to_equity"],
                    "rev_yoy": r["rev_yoy_pct"] if r["rev_yoy_pct"] is not None else r["sales_growth_yoy"],
                    "pat_yoy": r["pat_yoy_pct"] if r["pat_yoy_pct"] is not None else r["profit_growth_yoy"],
                    "opm_pct": r["opm_pct"],
                    "opm_bps_yoy": None,
                    "is_turnaround": False,
                    "filing_date_iso": None,
                }
            # 2. quarterly_results table (most recent per symbol)
            qrows = conn.execute("""
                SELECT UPPER(symbol) AS sym, revenue_yoy_pct, pat_yoy_pct, opm_pct, opm_bps_yoy,
                       is_turnaround, pe, roe, roce, debt_to_equity, price_to_book, market_cap,
                       filing_date_iso, pat_cr, pat_yoy
                FROM quarterly_results
                ORDER BY COALESCE(filing_date_iso, '') DESC, id DESC
            """).fetchall()
            seen_q = set()
            for r in qrows:
                sym = str(r["sym"] or "").replace(".NS", "").replace(".BO", "").strip().upper()
                if not sym or sym in seen_q:
                    continue
                seen_q.add(sym)
                d = out.setdefault(sym, {})
                if r["revenue_yoy_pct"] is not None:
                    d["rev_yoy"] = float(r["revenue_yoy_pct"])
                if r["pat_yoy_pct"] is not None:
                    d["pat_yoy"] = float(r["pat_yoy_pct"])
                if r["opm_pct"] is not None:
                    d["opm_pct"] = float(r["opm_pct"])
                if r["opm_bps_yoy"] is not None:
                    d["opm_bps_yoy"] = float(r["opm_bps_yoy"])
                d["is_turnaround"] = bool(r["is_turnaround"]) or (
                    r["pat_cr"] is not None and r["pat_yoy"] is not None
                    and float(r["pat_cr"]) > 0 and float(r["pat_yoy"]) < 0
                )
                for col_src, col_dst in [
                    ("pe", "pe"), ("roe", "roe"), ("roce", "roce"),
                    ("debt_to_equity", "debt_to_equity"), ("price_to_book", "pb"),
                    ("market_cap", "market_cap_cr"),
                ]:
                    if d.get(col_dst) is None and r[col_src] is not None:
                        try:
                            d[col_dst] = float(r[col_src])
                        except Exception:
                            pass
                d["filing_date_iso"] = r["filing_date_iso"]
    except Exception as e:
        logger.debug(f"Fundamentals/results signal load warning: {e}")

    # Also fallback to results_feed.json if SQLite quarterly_results is empty
    rf = get_data_path("results_feed.json")
    if rf.exists():
        try:
            with open(rf, "r", encoding="utf-8") as f:
                items = json.load(f)
            if isinstance(items, list):
                for it in items:
                    sym = str(it.get("symbol") or "").replace(".NS", "").replace(".BO", "").strip().upper()
                    if not sym:
                        continue
                    d = out.setdefault(sym, {})
                    hl = it.get("highlights") or {}
                    st = it.get("study") or {}
                    val = it.get("valuation") or {}
                    if d.get("rev_yoy") is None and st.get("rev_yoy") is not None:
                        d["rev_yoy"] = st.get("rev_yoy")
                    if d.get("pat_yoy") is None and st.get("pat_yoy") is not None:
                        d["pat_yoy"] = st.get("pat_yoy")
                    if d.get("opm_bps_yoy") is None and st.get("opm_bps_yoy") is not None:
                        d["opm_bps_yoy"] = st.get("opm_bps_yoy")
                    if st.get("is_turnaround"):
                        d["is_turnaround"] = True
                    for k_src, k_dst in [("pe", "pe"), ("roe", "roe"), ("roce", "roce"), ("debt_to_equity", "debt_to_equity"), ("pb", "pb"), ("market_cap_cr", "market_cap_cr")]:
                        if d.get(k_dst) is None and val.get(k_src) is not None:
                            try:
                                d[k_dst] = float(val[k_src])
                            except Exception:
                                pass
                    if not d.get("filing_date_iso") and it.get("filing_date_iso"):
                        d["filing_date_iso"] = it["filing_date_iso"]
        except Exception:
            pass
    return out


def _load_delivery_signals() -> Dict[str, Dict[str, float]]:
    """Computes latest delivery % vs rolling average delivery % from terminal.db.eod_bhavcopy."""
    out: Dict[str, Dict[str, float]] = {}
    try:
        with db.get_db_connection() as conn:
            rows = conn.execute("""
                SELECT UPPER(symbol) AS sym, trade_date, delivery_pct
                FROM eod_bhavcopy
                WHERE delivery_pct IS NOT NULL AND delivery_pct > 0
                ORDER BY symbol, trade_date ASC
            """).fetchall()
        by_sym: Dict[str, List[float]] = defaultdict(list)
        for r in rows:
            by_sym[r["sym"]].append(float(r["delivery_pct"]))
        for sym, vals in by_sym.items():
            if len(vals) < 5:
                continue
            latest = vals[-1]
            avg_all = float(np.mean(vals[-63:]))
            avg_20 = float(np.mean(vals[-20:])) if len(vals) >= 10 else latest
            out[sym] = {
                "latest": round(latest, 2),
                "avg_63": round(avg_all, 2),
                "avg_20": round(avg_20, 2),
                "spike": round(latest - avg_all, 2),
                "trend_20_vs_63": round(avg_20 - avg_all, 2),
            }
    except Exception as e:
        logger.debug(f"Delivery signal load warning: {e}")
    return out


def _load_prev_membership(as_of_date: str) -> Dict[str, Set[str]]:
    """Loads prior trading day's scan membership to compute real +joined / -left deltas."""
    if not PREV_MEMBERSHIP_FILE.exists():
        return {}
    try:
        with open(PREV_MEMBERSHIP_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {}
        # If stored date equals today, return stored `prev` snapshot; otherwise return `current` as yesterday's baseline
        if data.get("as_of_date") == as_of_date:
            src = data.get("prev") or {}
        else:
            src = data.get("current") or {}
        return {k: set(v) for k, v in src.items() if isinstance(v, list)}
    except Exception:
        return {}


def _save_membership_snapshot(as_of_date: str, current_map: Dict[str, List[str]], prev_map: Dict[str, Set[str]]):
    try:
        payload = {
            "as_of_date": as_of_date,
            "current": current_map,
            "prev": {k: sorted(list(v)) for k, v in prev_map.items()},
        }
        with open(PREV_MEMBERSHIP_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f)
    except Exception as e:
        logger.debug(f"Could not save scanner membership snapshot: {e}")


# ============================================================================
# CORE COMPUTATION ENGINE
# ============================================================================

def compute_ready_scanners(universe: str = "ALL_NSE_PLUS_SME", force_refresh: bool = False) -> Dict[str, Any]:
    """
    Runs the full Ready Scanners suite across every active stock in the requested universe.
    Pure vectorized NumPy + SQLite computation (~2–5s for 3,259+ stocks), cached cleanly.
    """
    now_ts = time.time()
    u_key = (universe or "ALL_NSE_PLUS_SME").upper()
    with _SCAN_CACHE_LOCK:
        if (
            not force_refresh
            and _SCAN_MEMORY_CACHE["payload"] is not None
            and _SCAN_MEMORY_CACHE["universe"] == u_key
            and (now_ts - _SCAN_MEMORY_CACHE["ts"]) < _CACHE_TTL_SECONDS
        ):
            return _SCAN_MEMORY_CACHE["payload"]
        if (
            not force_refresh
            and u_key == "ALL_NSE_PLUS_SME"
            and READY_SCANNERS_CACHE_FILE.exists()
        ):
            try:
                mtime = READY_SCANNERS_CACHE_FILE.stat().st_mtime
                if (now_ts - mtime) < 1800:
                    with open(READY_SCANNERS_CACHE_FILE, "r", encoding="utf-8") as cf:
                        disk_payload = json.load(cf)
                    if isinstance(disk_payload, dict) and disk_payload.get("scans") and disk_payload.get("stocks_index"):
                        _SCAN_MEMORY_CACHE["universe"] = u_key
                        _SCAN_MEMORY_CACHE["ts"] = mtime
                        _SCAN_MEMORY_CACHE["payload"] = disk_payload
                        return disk_payload
            except Exception:
                pass

    t0 = time.time()

    # 1. Load symbol metadata (company name, sector, segment)
    meta_map: Dict[str, Dict[str, str]] = {}
    with db.get_db_connection() as conn:
        allowed_syms = set(db.get_universe_symbols(conn, u_key))
        for r in conn.execute("SELECT symbol, company_name, sector, segment FROM symbols WHERE is_active = 1").fetchall():
            s = str(r["symbol"] or "").strip().upper()
            if s in allowed_syms:
                meta_map[s] = {
                    "company": str(r["company_name"] or s),
                    "sector": str(r["sector"] or "Unclassified"),
                    "segment": str(r["segment"] or "MAINBOARD"),
                }

    # 2. Load daily OHLCV bars from market_cache.db (or terminal.db.adjusted_ohlcv fallback)
    bars_by_sym: Dict[str, Dict[str, List[Any]]] = defaultdict(lambda: {"d": [], "o": [], "h": [], "l": [], "c": [], "v": []})
    bench_bars: Dict[str, List[Any]] = {"d": [], "c": []}
    mc_path = get_data_path("market_cache.db")
    if mc_path.exists():
        with closing(sqlite3.connect(str(mc_path), timeout=20)) as mconn:
            cur = mconn.cursor()
            rows = cur.execute("""
                SELECT symbol, bar_date, open, high, low, close, volume
                FROM daily_bars
                ORDER BY symbol, bar_date ASC
            """).fetchall()
            for sym_raw, bdate, o, h, l, c, v in rows:
                s_clean = str(sym_raw or "").replace(".NS", "").replace(".BO", "").strip().upper()
                if s_clean in ("^CRSLDX", "^NSEI", "NIFTY500", "NIFTY 500"):
                    if s_clean in ("^CRSLDX", "NIFTY500", "NIFTY 500") or not bench_bars["c"]:
                        if c is not None and c > 0:
                            bench_bars["d"].append(str(bdate)[:10])
                            bench_bars["c"].append(float(c))
                    continue
                if s_clean not in allowed_syms:
                    continue
                if c is None or c <= 0:
                    continue
                b = bars_by_sym[s_clean]
                b["d"].append(str(bdate)[:10])
                b["o"].append(float(o if o is not None and o > 0 else c))
                b["h"].append(float(h if h is not None and h > 0 else c))
                b["l"].append(float(l if l is not None and l > 0 else c))
                b["c"].append(float(c))
                b["v"].append(float(v or 0.0))

    # Build equal-weighted market benchmark returns if ^CRSLDX isn't present in daily_bars
    sh_map = _load_shareholding_signals()
    deals_map = _load_deals_signals(days_back=35)
    fund_map = _load_fundamental_and_results_signals()
    deliv_map = _load_delivery_signals()

    # Pass 1: Per-stock feature extraction
    features: Dict[str, Dict[str, Any]] = {}
    as_of_date = ""

    for sym, b in bars_by_sym.items():
        n = len(b["c"])
        if n < 15:
            continue
        dates = b["d"]
        if dates[-1] > as_of_date:
            as_of_date = dates[-1]

        o = np.asarray(b["o"], dtype=np.float64)
        h = np.asarray(b["h"], dtype=np.float64)
        l = np.asarray(b["l"], dtype=np.float64)
        c = np.asarray(b["c"], dtype=np.float64)
        v = np.asarray(b["v"], dtype=np.float64)

        cmp = float(c[-1])
        prev_c = float(c[-2])
        day_pct = ((cmp - prev_c) / prev_c) * 100.0 if prev_c > 0 else 0.0

        def _ret(lb: int) -> Optional[float]:
            idx = max(0, n - 1 - lb)
            if n - 1 - idx < max(2, int(lb * 0.45)):
                return None
            base = c[idx]
            return ((cmp - base) / base) * 100.0 if base > 0 else None

        ret_1w = _ret(5)
        ret_1m = _ret(21)
        ret_3m = _ret(63)
        ret_6m = _ret(126)
        ret_1y = _ret(240) if n >= 180 else _ret(n - 1)

        # YTD return (first bar in current year)
        cur_yr = dates[-1][:4]
        ytd_idx = next((i for i, dt in enumerate(dates) if dt.startswith(cur_yr)), 0)
        ret_ytd = ((cmp - c[ytd_idx]) / c[ytd_idx]) * 100.0 if c[ytd_idx] > 0 else 0.0

        # Moving averages
        ema10 = _ema_series(c, 10)
        ema20 = _ema_series(c, 20)
        ema50 = _ema_series(c, 50)
        sma50 = _sma_series(c, 50) if n >= 50 else ema50
        sma150 = _sma_series(c, 150) if n >= 150 else _ema_series(c, min(n, 150))
        sma200 = _sma_series(c, 200) if n >= 200 else _ema_series(c, min(n, 200))
        ema200 = _ema_series(c, min(200, n))

        # RSI(14), MACD(12,26,9), ATR(14), Supertrend(10,3), Bollinger(20,2), Stochastic(14,3)
        rsi_d = _rsi_series(c, 14)
        rsi_now = float(rsi_d[-1]) if not np.isnan(rsi_d[-1]) else 50.0

        ema12 = _ema_series(c, 12)
        ema26 = _ema_series(c, 26)
        macd_line = ema12 - ema26
        macd_sig = _ema_series(macd_line, 9)
        macd_hist = macd_line - macd_sig

        atr_d = _atr_series(h, l, c, 14)
        atr_pct = (float(atr_d[-1]) / cmp * 100.0) if (not np.isnan(atr_d[-1]) and cmp > 0) else 3.0

        st_bull = _supertrend_bullish(h, l, c, 10, 3.0)

        # Bollinger Bands (20, 2)
        bb_mid = _sma_series(c, 20)
        bb_std = np.full(n, np.nan)
        if n >= 20:
            bb_std[19:] = np.std(np.lib.stride_tricks.sliding_window_view(c, 20), axis=1)
        bb_upper = bb_mid + 2.0 * bb_std
        bb_lower = bb_mid - 2.0 * bb_std
        bb_bw = np.where(bb_mid > 0, (bb_upper - bb_lower) / bb_mid, np.nan)
        valid_bw = bb_bw[max(0, n - 126):]
        valid_bw = valid_bw[~np.isnan(valid_bw)]
        bb_bw_pctile = float(np.mean(valid_bw <= bb_bw[-1]) * 100.0) if (len(valid_bw) >= 10 and not np.isnan(bb_bw[-1])) else 50.0

        # Stochastic (14, 3)
        stoch_k = np.full(n, np.nan)
        if n >= 14:
            lo14 = np.min(np.lib.stride_tricks.sliding_window_view(l, 14), axis=1)
            hi14 = np.max(np.lib.stride_tricks.sliding_window_view(h, 14), axis=1)
            denom14 = hi14 - lo14
            stoch_k[13:] = np.where(denom14 > 0, (c[13:] - lo14) / np.where(denom14 > 0, denom14, 1.0) * 100.0, 50.0)
        stoch_d = _sma_series(np.nan_to_num(stoch_k, nan=50.0), 3)

        # Volume metrics
        vol_now = float(v[-1])
        vol_5 = float(np.mean(v[-5:])) if n >= 5 else vol_now
        vol_10 = float(np.mean(v[-10:])) if n >= 10 else vol_now
        vol_20 = float(np.mean(v[-20:])) if n >= 20 else vol_now
        vol_50 = float(np.mean(v[-50:])) if n >= 50 else vol_20
        vol_60 = float(np.mean(v[-60:])) if n >= 60 else vol_50
        vol_ratio = (vol_now / vol_20) if vol_20 > 0 else 1.0
        vol_5_vs_20 = (vol_5 / vol_20) if vol_20 > 0 else 1.0
        vol_20_vs_60 = (vol_20 / vol_60) if vol_60 > 0 else 1.0
        vol_52w_max = float(np.max(v[-252:]))

        # Buying pressure (20D Chaikin close-location * volume)
        hl_diff = np.where(h > l, h - l, 1.0)
        clv = np.where(h > l, ((c - l) - (h - c)) / hl_diff, 0.0)
        bp_num = float(np.sum(clv[-20:] * v[-20:]))
        bp_den = float(np.sum(v[-20:]))
        buying_pressure = (bp_num / bp_den) if bp_den > 0 else 0.0

        # 52W High / Low & Drawdown
        win_52 = min(n, 252)
        hi_52w = float(np.max(h[-win_52:]))
        hi_52w_close = float(np.max(c[-win_52:]))
        lo_52w = float(np.min(l[-win_52:]))
        lo_52w_close = float(np.min(c[-win_52:]))
        dist_52w_high = ((hi_52w - cmp) / hi_52w * 100.0) if hi_52w > 0 else 99.0
        dist_52w_low = ((cmp - lo_52w) / lo_52w * 100.0) if lo_52w > 0 else 99.0

        # Max drawdown over lookback year
        c_yr = c[-win_52:]
        run_max = np.maximum.accumulate(c_yr)
        dd_arr = (run_max - c_yr) / np.where(run_max > 0, run_max, 1.0) * 100.0
        max_dd_1y = float(np.max(dd_arr)) if len(dd_arr) else 0.0

        # Weekly resampling (5-bar blocks aligned to end so latest bar is current week close)
        rem = n % 5
        w_start = rem
        w_idx = list(range(w_start + 4, n, 5))
        if not w_idx or w_idx[-1] != n - 1:
            w_idx.append(n - 1)
        w_close = c[w_idx]
        w_vol = np.array([float(np.sum(v[max(0, idx - 4):idx + 1])) for idx in w_idx], dtype=np.float64)
        nw = len(w_close)

        w_stages, w_ma30 = _compute_weekly_stages(w_close)
        stage_now = int(w_stages[-1])
        stage_prev1 = int(w_stages[-2]) if nw >= 2 else stage_now
        stage_prev4 = int(w_stages[-5]) if nw >= 5 else (int(w_stages[0]) if nw else stage_now)

        # Consecutive weeks in current stage & last transition info
        stage_weeks = 1
        prev_diff_stage = stage_now
        for wi in range(nw - 2, -1, -1):
            if w_stages[wi] == stage_now:
                stage_weeks += 1
            else:
                prev_diff_stage = int(w_stages[wi])
                break
        was_stage2_in_year = any(s == 2 for s in w_stages[max(0, nw - 52):max(0, nw - 1)])

        w_rsi = _rsi_series(w_close, 14) if nw > 15 else _rsi_series(w_close, max(5, nw // 2))
        w_rsi_now = float(w_rsi[-1]) if (len(w_rsi) and not np.isnan(w_rsi[-1])) else rsi_now
        w_rsi_prev = float(w_rsi[-2]) if (len(w_rsi) >= 2 and not np.isnan(w_rsi[-2])) else w_rsi_now

        w_vol_5 = float(np.mean(w_vol[-5:])) if nw >= 5 else float(np.mean(w_vol))
        w_vol_20 = float(np.mean(w_vol[-20:])) if nw >= 8 else float(np.mean(w_vol))
        w_vol_ratio = (w_vol_5 / w_vol_20) if w_vol_20 > 0 else 1.0

        # 40W EMA approximation (or 30W SMA when history < 40W)
        w_ema40 = _ema_series(w_close, min(40, nw))
        ma_40w = float(w_ema40[-1]) if nw else cmp
        ma_30w = float(w_ma30[-1]) if (nw and not np.isnan(w_ma30[-1])) else ma_40w
        dist_40w = ((cmp - ma_40w) / ma_40w * 100.0) if ma_40w > 0 else 0.0

        # Composite raw momentum score (for RS Rank & Momentum Rank)
        r1 = ret_1m if ret_1m is not None else (ret_1w or 0.0)
        r3 = ret_3m if ret_3m is not None else r1
        r6 = ret_6m if ret_6m is not None else r3
        r12 = ret_1y if ret_1y is not None else r6
        rs_raw_now = 0.40 * r3 + 0.20 * r6 + 0.20 * r12 + 0.20 * r1
        mom_raw_now = 0.45 * r1 + 0.35 * r3 + 0.20 * r6

        # Historical RS raw (21D ago & 42D ago) for RS rank delta
        def _rs_raw_at(offset: int) -> Optional[float]:
            k = n - 1 - offset
            if k < 10:
                return None
            ck = c[k]
            def _r_at(lb: int) -> float:
                j = max(0, k - lb)
                return ((ck - c[j]) / c[j] * 100.0) if c[j] > 0 else 0.0
            return 0.40 * _r_at(63) + 0.20 * _r_at(126) + 0.20 * _r_at(240) + 0.20 * _r_at(21)

        rs_raw_21 = _rs_raw_at(21)
        rs_raw_42 = _rs_raw_at(42)

        # ---- Pivot Divergences & Convergences ----
        win_div = min(n, 45)
        c_div = c[-win_div:]
        l_div = l[-win_div:]
        h_div = h[-win_div:]
        r_div = rsi_d[-win_div:]
        m_div = macd_hist[-win_div:]
        p_lows, p_highs = _detect_pivots(l_div, 3, 2)
        _, ph_highs = _detect_pivots(h_div, 3, 2)

        bull_rsi_div = False
        hidden_bull_conv = False
        bull_macd_div = False
        if len(p_lows) >= 2:
            i1, i2 = p_lows[-2], p_lows[-1]
            if (len(c_div) - 1 - i2) <= 10 and (i2 - i1) >= 4:
                r1v, r2v = r_div[i1], r_div[i2]
                if not np.isnan(r1v) and not np.isnan(r2v):
                    if l_div[i2] < l_div[i1] * 0.995 and r2v > r1v + 2.0 and r1v < 45.0:
                        bull_rsi_div = True
                    if stage_now == 2 and l_div[i2] > l_div[i1] * 1.005 and r2v < r1v - 2.0 and r2v < 55.0:
                        hidden_bull_conv = True
                if l_div[i2] < l_div[i1] * 0.995 and m_div[i2] > m_div[i1] and m_div[i1] < 0 and m_div[-1] > m_div[i2]:
                    bull_macd_div = True

        bear_rsi_div = False
        if len(ph_highs) >= 2:
            j1, j2 = ph_highs[-2], ph_highs[-1]
            if (len(c_div) - 1 - j2) <= 10 and (j2 - j1) >= 4:
                r1v, r2v = r_div[j1], r_div[j2]
                if not np.isnan(r1v) and not np.isnan(r2v):
                    if h_div[j2] > h_div[j1] * 1.005 and r2v < r1v - 2.0 and r1v > 58.0:
                        bear_rsi_div = True

        bull_rsi_div_weekly = False
        if nw >= 14:
            wl_idxs, _ = _detect_pivots(w_close[-min(nw, 26):], 2, 1)
            wc_sub = w_close[-min(nw, 26):]
            wr_sub = w_rsi[-min(nw, 26):]
            if len(wl_idxs) >= 2:
                wi1, wi2 = wl_idxs[-2], wl_idxs[-1]
                if (len(wc_sub) - 1 - wi2) <= 4 and (wi2 - wi1) >= 2:
                    if not np.isnan(wr_sub[wi1]) and not np.isnan(wr_sub[wi2]):
                        if wc_sub[wi2] < wc_sub[wi1] * 0.99 and wr_sub[wi2] > wr_sub[wi1] + 2.0:
                            bull_rsi_div_weekly = True

        # EMA Pinch / Convergence (10D, 20D, 50D spread <= 2.5%)
        e10, e20, e50 = float(ema10[-1]), float(ema20[-1]), float(ema50[-1])
        ema_spread_pct = ((max(e10, e20, e50) - min(e10, e20, e50)) / cmp * 100.0) if cmp > 0 else 99.0

        # ---- Chart Patterns (VCP, Flat Base, Cup & Handle, HTF, Double Bottom, 3WT, Breakouts) ----
        # 20D breakout in last 5 / 10 / 20 sessions
        bo_5d = False
        bo_10d = False
        bo_20d = False
        failed_bo = False
        if n >= 26:
            for back in range(1, min(21, n - 21)):
                idx = n - back
                prior_hi20 = float(np.max(h[idx - 20:idx]))
                prior_v20 = float(np.mean(v[idx - 20:idx]))
                if c[idx] > prior_hi20 and (prior_v20 == 0 or v[idx] >= 1.35 * prior_v20):
                    if back <= 5:
                        bo_5d = True
                    if back <= 10:
                        bo_10d = True
                    bo_20d = True
            # Failed breakout: poked above 20D high in last 5 sessions, now closed >= 1.5% below it
            ref_hi20 = float(np.max(h[n - 25:n - 5]))
            if float(np.max(h[-5:])) > ref_hi20 * 1.005 and cmp < ref_hi20 * 0.985:
                failed_bo = True

        # VCP: progressive contractions T1 > T2 > T3 + volume dry-up + near pivot
        is_vcp = False
        if n >= 35 and dist_52w_high <= 15.0 and cmp >= e50 * 0.97:
            r_t1 = (float(np.max(h[-35:-15])) - float(np.min(l[-35:-15]))) / max(float(np.max(h[-35:-15])), 1e-6) * 100.0
            r_t2 = (float(np.max(h[-18:-7])) - float(np.min(l[-18:-7]))) / max(float(np.max(h[-18:-7])), 1e-6) * 100.0
            r_t3 = (float(np.max(h[-7:])) - float(np.min(l[-7:]))) / max(float(np.max(h[-7:])), 1e-6) * 100.0
            if 6.0 <= r_t1 <= 35.0 and r_t2 < r_t1 * 0.85 and r_t3 < r_t2 * 0.85 and r_t3 <= 8.5 and vol_10 <= vol_50 * 0.85:
                is_vcp = True

        # Base pivot (30D high)
        base_hi30 = float(np.max(h[-30:])) if n >= 30 else hi_52w
        base_lo30 = float(np.min(l[-30:])) if n >= 30 else lo_52w
        base_depth30 = ((base_hi30 - base_lo30) / base_hi30 * 100.0) if base_hi30 > 0 else 99.0
        dist_pivot30 = ((base_hi30 - cmp) / base_hi30 * 100.0) if base_hi30 > 0 else 99.0

        # Flat Base: 25-65D base <= 15% depth after prior advance >= 12%
        is_flat_base = False
        if n >= 35:
            bw_len = min(n - 10, 50)
            fb_hi = float(np.max(h[-bw_len:]))
            fb_lo = float(np.min(l[-bw_len:]))
            fb_depth = ((fb_hi - fb_lo) / fb_hi * 100.0) if fb_hi > 0 else 99.0
            pre_base_lo = float(np.min(l[max(0, n - bw_len - 45):n - bw_len + 1]))
            prior_adv = ((fb_hi - pre_base_lo) / pre_base_lo * 100.0) if pre_base_lo > 0 else 0.0
            if fb_depth <= 15.0 and prior_adv >= 12.0 and ((fb_hi - cmp) / fb_hi * 100.0) <= 6.0 and stage_now in (1, 2):
                is_flat_base = True

        # Cup with Handle
        is_cup_handle = False
        if n >= 45:
            cup_len = min(n - 10, 75)
            cup_h = h[-cup_len:-8]
            cup_l = l[-cup_len:-8]
            rim_l = float(np.max(cup_h[:max(5, len(cup_h) // 3)]))
            cup_bot = float(np.min(cup_l))
            cup_depth = ((rim_l - cup_bot) / rim_l * 100.0) if rim_l > 0 else 0.0
            hdl_hi = float(np.max(h[-10:]))
            hdl_lo = float(np.min(l[-10:]))
            hdl_depth = ((hdl_hi - hdl_lo) / hdl_hi * 100.0) if hdl_hi > 0 else 99.0
            if 12.0 <= cup_depth <= 40.0 and hdl_depth <= 12.0 and cmp >= cup_bot + 0.65 * (rim_l - cup_bot) and hdl_hi <= rim_l * 1.05 and vol_10 <= vol_50:
                is_cup_handle = True

        # High Tight Flag
        is_htf = False
        if n >= 35:
            flag_hi = float(np.max(h[-20:]))
            flag_lo = float(np.min(l[-20:]))
            flag_depth = ((flag_hi - flag_lo) / flag_hi * 100.0) if flag_hi > 0 else 99.0
            pre_lo = float(np.min(l[max(0, n - 60):max(1, n - 15)]))
            thrust = ((flag_hi - pre_lo) / pre_lo * 100.0) if pre_lo > 0 else 0.0
            if thrust >= 60.0 and flag_depth <= 20.0 and ((flag_hi - cmp) / flag_hi * 100.0) <= 10.0:
                is_htf = True

        # Double Bottom (W-base)
        is_double_bottom = False
        if n >= 35:
            win_db = min(n, 70)
            seg = l[-win_db:]
            h_seg = h[-win_db:]
            mid = len(seg) // 2
            l1_idx = int(np.argmin(seg[:mid]))
            l2_idx = mid + int(np.argmin(seg[mid:]))
            if l2_idx - l1_idx >= 8:
                l1_val, l2_val = float(seg[l1_idx]), float(seg[l2_idx])
                mid_pk = float(np.max(h_seg[l1_idx:l2_idx + 1])) if l2_idx > l1_idx else cmp
                if 0.92 * l1_val <= l2_val <= 1.04 * l1_val and mid_pk >= l1_val * 1.08 and cmp >= l2_val * 1.03 and cmp <= mid_pk * 1.04:
                    is_double_bottom = True

        # Three Weeks Tight
        is_3wt = False
        if nw >= 4 and stage_now == 2:
            w3 = w_close[-3:]
            spread_3w = ((np.max(w3) - np.min(w3)) / np.mean(w3) * 100.0) if np.mean(w3) > 0 else 99.0
            if spread_3w <= 2.5:
                is_3wt = True

        # Cheat entry (early entry inside upper half of constructive base)
        is_cheat = (
            stage_now in (1, 2)
            and base_depth30 <= 24.0
            and 2.5 <= dist_pivot30 <= 12.0
            and cmp >= base_lo30 + 0.60 * (base_hi30 - base_lo30)
            and ((float(np.max(h[-10:])) - float(np.min(l[-10:]))) / cmp * 100.0) <= 8.5
            and vol_10 <= vol_50 * 0.95
        )

        # Candlestick / Short-term triggers
        ranges_7 = h[-7:] - l[-7:]
        is_nr7 = bool(n >= 7 and ranges_7[-1] == np.min(ranges_7))
        is_inside_day = bool(n >= 2 and h[-1] <= h[-2] and l[-1] >= l[-2])
        gap_pct = ((o[-1] - c[-2]) / c[-2] * 100.0) if c[-2] > 0 else 0.0
        is_bull_engulf = bool(
            n >= 2
            and c[-2] < o[-2]
            and c[-1] > o[-1]
            and o[-1] <= c[-2] * 1.003
            and c[-1] >= o[-2] * 0.997
        )

        # Crossover checks
        s50_now = float(sma50[-1]) if not np.isnan(sma50[-1]) else e50
        s150_now = float(sma150[-1]) if not np.isnan(sma150[-1]) else float(ema200[-1])
        s200_now = float(sma200[-1]) if not np.isnan(sma200[-1]) else float(ema200[-1])
        s200_20ago = float(sma200[-21]) if (n >= 21 and not np.isnan(sma200[-21])) else float(ema200[max(0, n - 21)])

        golden_cross = False
        death_cross = False
        if n >= 210:
            for k in range(1, 11):
                i = n - k
                if not np.isnan(sma50[i]) and not np.isnan(sma200[i]) and not np.isnan(sma50[i - 1]) and not np.isnan(sma200[i - 1]):
                    if sma50[i - 1] <= sma200[i - 1] and sma50[i] > sma200[i]:
                        golden_cross = True
                    if sma50[i - 1] >= sma200[i - 1] and sma50[i] < sma200[i]:
                        death_cross = True

        crossed_above_50 = bool(n >= 6 and cmp > s50_now and any(c[-k] < (sma50[-k] if not np.isnan(sma50[-k]) else ema50[-k]) for k in range(2, 7)))
        crossed_above_200 = bool(n >= 6 and cmp > s200_now and any(c[-k] < (sma200[-k] if not np.isnan(sma200[-k]) else ema200[-k]) for k in range(2, 7)))
        crossed_below_200 = bool(n >= 6 and cmp < s200_now and any(c[-k] > (sma200[-k] if not np.isnan(sma200[-k]) else ema200[-k]) for k in range(2, 7)))
        crossed_above_10m = bool(n >= 11 and cmp > float(ema200[-1]) and any(c[-k] < ema200[-k] for k in range(2, 12)))

        macd_up = bool(n >= 5 and macd_line[-1] > macd_sig[-1] and any(macd_line[-k] <= macd_sig[-k] for k in range(2, 5)))
        macd_dn = bool(n >= 5 and macd_line[-1] < macd_sig[-1] and any(macd_line[-k] >= macd_sig[-k] for k in range(2, 5)))
        st_up = bool(n >= 6 and st_bull[-1] and any(not st_bull[-k] for k in range(2, 7)))
        st_dn = bool(n >= 6 and (not st_bull[-1]) and any(st_bull[-k] for k in range(2, 7)))

        bb_bo = bool(n >= 22 and not np.isnan(bb_upper[-1]) and cmp > bb_upper[-1] and c[-2] <= bb_upper[-2] and vol_ratio >= 1.5)
        stoch_bounce = bool(
            n >= 18
            and not np.isnan(stoch_k[-1]) and not np.isnan(stoch_d[-1])
            and stoch_k[-1] > stoch_d[-1]
            and stoch_k[-2] <= stoch_d[-2]
            and min(stoch_k[-2], stoch_d[-2]) <= 25.0
        )

        # New 52W high breakout in last 10 sessions (Blue-sky breakout)
        bluesky_bo_10d = False
        if n >= 30:
            prior_hi = float(np.max(h[:-10]))
            if float(np.max(c[-10:])) > prior_hi and cmp >= prior_hi * 0.98 and vol_5_vs_20 >= 1.25:
                bluesky_bo_10d = True

        # Daily returns array for beta vs benchmark
        daily_rets = np.diff(c[-min(n, 126):]) / np.where(c[-min(n, 126):-1] > 0, c[-min(n, 126):-1], 1.0)

        m_info = meta_map.get(sym, {"company": sym, "sector": "Unclassified", "segment": "MAINBOARD"})
        features[sym] = {
            "symbol": sym,
            "company": m_info["company"],
            "sector": m_info["sector"],
            "segment": m_info["segment"],
            "bars": n,
            "cmp": round(cmp, 2),
            "turnover_cr": round(float(np.mean(c[-min(n, 20):] * v[-min(n, 20):])) / 1e7, 2),
            "day_pct": round(day_pct, 2),
            "ret_1w": round(ret_1w, 2) if ret_1w is not None else None,
            "ret_1m": round(ret_1m, 2) if ret_1m is not None else None,
            "ret_3m": round(ret_3m, 2) if ret_3m is not None else None,
            "ret_6m": round(ret_6m, 2) if ret_6m is not None else None,
            "ret_1y": round(ret_1y, 2) if ret_1y is not None else None,
            "ret_ytd": round(ret_ytd, 2),
            "rsi_d": round(rsi_now, 1),
            "rsi_w": round(w_rsi_now, 1),
            "rsi_w_rising": w_rsi_now > w_rsi_prev,
            "atr_pct": round(atr_pct, 2),
            "vol_ratio": round(vol_ratio, 2),
            "vol_5_vs_20": round(vol_5_vs_20, 2),
            "vol_20_vs_60": round(vol_20_vs_60, 2),
            "w_vol_ratio": round(w_vol_ratio, 2),
            "vol_52w_high": bool(vol_now >= vol_52w_max * 0.999 and vol_now > 0),
            "buying_pressure": buying_pressure,
            "dist_52w_high": round(dist_52w_high, 2),
            "dist_52w_low": round(dist_52w_low, 2),
            "new_52w_high": bool(cmp >= hi_52w_close * 0.995 and day_pct > 0),
            "new_52w_low": bool(cmp <= lo_52w_close * 1.005 and day_pct < 0),
            "max_dd_1y": round(max_dd_1y, 2),
            "stage": stage_now,
            "stage_prev1": stage_prev1,
            "stage_prev4": stage_prev4,
            "prev_diff_stage": prev_diff_stage,
            "stage_weeks": stage_weeks,
            "was_stage2_in_year": was_stage2_in_year,
            "dist_40w": round(dist_40w, 2),
            "ema10": e10, "ema20": e20, "ema50": e50,
            "sma50": s50_now, "sma150": s150_now, "sma200": s200_now,
            "s200_rising": s200_now > s200_20ago,
            "all_mas_rising": bool(
                n >= 25
                and cmp > e20 > e50 > s200_now
                and ema20[-1] > ema20[-6]
                and ema50[-1] > ema50[-6]
                and s200_now > s200_20ago
            ),
            "rs_raw_now": rs_raw_now,
            "rs_raw_21": rs_raw_21,
            "rs_raw_42": rs_raw_42,
            "mom_raw_now": mom_raw_now,
            "ema_spread_pct": round(ema_spread_pct, 2),
            "bull_rsi_div": bull_rsi_div,
            "bear_rsi_div": bear_rsi_div,
            "bull_rsi_div_weekly": bull_rsi_div_weekly,
            "bull_macd_div": bull_macd_div,
            "hidden_bull_conv": hidden_bull_conv,
            "bo_5d": bo_5d, "bo_10d": bo_10d, "bo_20d": bo_20d,
            "failed_bo": failed_bo,
            "dist_pivot30": round(dist_pivot30, 2),
            "is_vcp": is_vcp,
            "is_flat_base": is_flat_base,
            "is_cup_handle": is_cup_handle,
            "is_htf": is_htf,
            "is_double_bottom": is_double_bottom,
            "is_3wt": is_3wt,
            "is_cheat": is_cheat,
            "bluesky_bo_10d": bluesky_bo_10d,
            "adv_20_from_bo": bool(n >= 60 and stage_now == 2 and cmp >= float(np.min(l[-60:])) * 1.20 and cmp > e50),
            "bb_bw_pctile": round(bb_bw_pctile, 1),
            "bb_bo": bb_bo,
            "stoch_bounce": stoch_bounce,
            "is_nr7": is_nr7,
            "is_inside_day": is_inside_day,
            "gap_pct": round(gap_pct, 2),
            "is_bull_engulf": is_bull_engulf,
            "close_ge_open": bool(c[-1] >= o[-1]),
            "close_le_open": bool(c[-1] <= o[-1]),
            "low_dist_50ema": abs((float(l[-1]) - e50) / e50 * 100.0) if e50 > 0 else 99.0,
            "close_dist_50ema": abs((cmp - e50) / e50 * 100.0) if e50 > 0 else 99.0,
            "golden_cross": golden_cross,
            "death_cross": death_cross,
            "crossed_above_50": crossed_above_50,
            "crossed_above_200": crossed_above_200,
            "crossed_below_200": crossed_below_200,
            "crossed_above_10m": crossed_above_10m,
            "macd_up": macd_up, "macd_dn": macd_dn,
            "st_up": st_up, "st_dn": st_dn,
            "daily_rets": daily_rets,
            "sh": sh_map.get(sym) or {},
            "deals": deals_map.get(sym) or {},
            "fund": fund_map.get(sym) or {},
            "deliv": deliv_map.get(sym) or {},
        }

    if not features:
        return {
            "as_of_date": datetime.now().strftime("%Y-%m-%d"),
            "universe": u_key,
            "universe_count": 0,
            "categories": [],
            "scans": [],
            "stocks_index": {},
            "elapsed_sec": round(time.time() - t0, 2),
        }

    # Pass 2: Cross-sectional percentiles (RS Rank, RS 21D/42D Rank, Momentum Rank, Buying Pressure, ATR quietness, Weekly Gainers/Losers)
    syms_list = list(features.keys())
    n_u = len(syms_list)

    def _assign_percentiles(vals: List[Tuple[str, float]], out_key: str):
        if not vals:
            return
        vals.sort(key=lambda x: x[1])
        m = len(vals)
        denom = max(1, m - 1)
        for idx, (s, _) in enumerate(vals):
            features[s][out_key] = round((idx / denom) * 100.0, 1)

    _assign_percentiles([(s, features[s]["rs_raw_now"]) for s in syms_list], "rs_rank")
    _assign_percentiles([(s, features[s]["rs_raw_21"]) for s in syms_list if features[s]["rs_raw_21"] is not None], "rs_rank_21")
    _assign_percentiles([(s, features[s]["rs_raw_42"]) for s in syms_list if features[s]["rs_raw_42"] is not None], "rs_rank_42")
    _assign_percentiles([(s, features[s]["mom_raw_now"]) for s in syms_list], "mom_rank")
    _assign_percentiles([(s, features[s]["buying_pressure"]) for s in syms_list], "bp_rank")
    _assign_percentiles([(s, features[s]["atr_pct"]) for s in syms_list], "atr_rank")
    _assign_percentiles([(s, features[s]["ret_1w"]) for s in syms_list if features[s]["ret_1w"] is not None], "w_ret_rank")

    # Benchmark returns (from ^CRSLDX if present, else cross-sectional median)
    def _median_ret(key: str) -> float:
        vals = [features[s][key] for s in syms_list if features[s].get(key) is not None]
        return float(np.median(vals)) if vals else 0.0

    if len(bench_bars["c"]) >= 25:
        bc = np.asarray(bench_bars["c"], dtype=np.float64)
        nb = len(bc)
        def _bret(lb: int) -> float:
            idx = max(0, nb - 1 - lb)
            return float(((bc[-1] - bc[idx]) / bc[idx]) * 100.0) if bc[idx] > 0 else 0.0
        bench_1m, bench_3m, bench_6m = _bret(21), _bret(63), _bret(126)
        bench_drets = np.diff(bc[-min(nb, 126):]) / np.where(bc[-min(nb, 126):-1] > 0, bc[-min(nb, 126):-1], 1.0)
    else:
        bench_1m, bench_3m, bench_6m = _median_ret("ret_1m"), _median_ret("ret_3m"), _median_ret("ret_6m")
        bench_drets = None

    # Realized Beta vs Benchmark
    if bench_drets is not None and len(bench_drets) >= 20:
        b_var = float(np.var(bench_drets))
        for s in syms_list:
            dr = features[s]["daily_rets"]
            k = min(len(dr), len(bench_drets))
            if k >= 20 and b_var > 1e-9:
                cov = float(np.cov(dr[-k:], bench_drets[-k:])[0, 1])
                features[s]["beta"] = round(cov / b_var, 2)
            else:
                features[s]["beta"] = None
    else:
        for s in syms_list:
            features[s]["beta"] = None

    # Sector aggregates (median 1M/3M/6M return, % in Stage 2, Sector Quadrant)
    sec_buckets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for s in syms_list:
        sec_buckets[features[s]["sector"]].append(features[s])

    sector_stats: Dict[str, Dict[str, Any]] = {}
    for sec, rows in sec_buckets.items():
        if not rows:
            continue
        r1s = [x["ret_1m"] for x in rows if x["ret_1m"] is not None]
        r3s = [x["ret_3m"] for x in rows if x["ret_3m"] is not None]
        r6s = [x["ret_6m"] for x in rows if x["ret_6m"] is not None]
        m1 = float(np.median(r1s)) if r1s else 0.0
        m3 = float(np.median(r3s)) if r3s else 0.0
        m6 = float(np.median(r6s)) if r6s else 0.0
        pct_s2 = sum(1 for x in rows if x["stage"] == 2) / len(rows) * 100.0
        if m3 >= bench_3m and m1 >= bench_1m:
            quad = "Leading"
        elif m3 < bench_3m and m1 >= bench_1m:
            quad = "Improving"
        elif m3 >= bench_3m and m1 < bench_1m:
            quad = "Weakening"
        else:
            quad = "Lagging"
        sector_stats[sec] = {
            "m1": m1, "m3": m3, "m6": m6, "pct_s2": round(pct_s2, 1), "quadrant": quad,
        }

    # Pass 3: Evaluate every scanner cleanly
    scan_matches: Dict[str, List[str]] = {sd["id"]: [] for sd in SCAN_DEFINITIONS}

    for sym in syms_list:
        f = features[sym]
        rs = f.get("rs_rank", 50.0)
        rs21 = f.get("rs_rank_21")
        rs42 = f.get("rs_rank_42")
        mom_r = f.get("mom_rank", 50.0)
        bp_r = f.get("bp_rank", 50.0)
        atr_r = f.get("atr_rank", 50.0)
        w_r = f.get("w_ret_rank", 50.0)
        st = f["stage"]
        sec_st = sector_stats.get(f["sector"], {"m1": 0.0, "m3": 0.0, "m6": 0.0, "pct_s2": 0.0, "quadrant": "Lagging"})
        sh = f["sh"]
        dl = f["deals"]
        fn = f["fund"]
        dv = f["deliv"]

        r1m = f["ret_1m"] if f["ret_1m"] is not None else 0.0
        r3m = f["ret_3m"] if f["ret_3m"] is not None else r1m
        r6m = f["ret_6m"] if f["ret_6m"] is not None else r3m
        r1y = f["ret_1y"] if f["ret_1y"] is not None else r6m
        r1w = f["ret_1w"] if f["ret_1w"] is not None else f["day_pct"]

        prom_up = (sh.get("prom_qoq") is not None and sh["prom_qoq"] >= 0.25)
        fii_up = (sh.get("fii_qoq") is not None and sh["fii_qoq"] >= 1.0)
        dii_up = (sh.get("dii_qoq") is not None and sh["dii_qoq"] >= 1.0)
        inst_up = (sh.get("inst_qoq") is not None and sh["inst_qoq"] > 0.2)
        deal_buy = (dl.get("net_cr", 0.0) >= 2.0)
        deal_sell = (dl.get("net_cr", 0.0) <= -2.0)
        smart_money_any = prom_up or fii_up or dii_up or inst_up or deal_buy

        # --- 1. CORE ---
        if st == 2 and rs >= 80.0 and r1m > 0:
            scan_matches["stage2_leaders"].append(sym)
        if st == 2 and f["stage_weeks"] <= 3 and f["prev_diff_stage"] != 2 and f["w_vol_ratio"] >= 1.1:
            scan_matches["new_stage2"].append(sym)
        if f["is_cheat"]:
            scan_matches["cheat_entry"].append(sym)
        if st == 2 and -1.0 <= f["dist_40w"] <= 5.0:
            scan_matches["pullback_40w_stage2"].append(sym)
        if rs >= 90.0:
            scan_matches["top_10_rs"].append(sym)
        if rs >= 80.0 and rs21 is not None and (rs - rs21) >= 20.0:
            scan_matches["new_rs_leaders"].append(sym)
        if (
            f["cmp"] > f["sma50"] > f["sma150"] >= f["sma200"] * 0.99
            and f["s200_rising"]
            and f["dist_52w_high"] <= 25.0
            and rs >= 70.0
        ):
            scan_matches["minervini_trend_template"].append(sym)
        if f["new_52w_high"]:
            scan_matches["new_52w_high"].append(sym)
        if f["bo_5d"]:
            scan_matches["breakout_5d"].append(sym)
        if st in (1, 2) and 0.0 < f["dist_pivot30"] <= 3.0 and rs >= 70.0 and f["atr_pct"] <= 4.5:
            scan_matches["near_pivot"].append(sym)
        if st == 2 and smart_money_any:
            scan_matches["smart_money_convergence"].append(sym)
        if (
            fn.get("rev_yoy") is not None and fn["rev_yoy"] >= 25.0
            and fn.get("pat_yoy") is not None and fn["pat_yoy"] >= 25.0
            and (fn.get("opm_bps_yoy") is None or fn["opm_bps_yoy"] > 0)
        ):
            scan_matches["growth_with_margins"].append(sym)

        # --- 2. CONVERGENCE & DIVERGENCE PIVOTS ---
        if f["bull_rsi_div"]:
            scan_matches["bullish_rsi_div_daily"].append(sym)
        if f["bear_rsi_div"]:
            scan_matches["bearish_rsi_div_daily"].append(sym)
        if f["bull_rsi_div_weekly"]:
            scan_matches["bullish_rsi_div_weekly"].append(sym)
        if f["bull_macd_div"]:
            scan_matches["bullish_macd_div"].append(sym)
        if f["hidden_bull_conv"]:
            scan_matches["hidden_bullish_conv"].append(sym)
        if st in (1, 2) and f["ema_spread_pct"] <= 2.5:
            scan_matches["ema_pinch_convergence"].append(sym)

        # --- 3. TREND & STAGE (WEINSTEIN) ---
        if st == 1:
            scan_matches["weinstein_stage1_all"].append(sym)
        elif st == 2:
            scan_matches["weinstein_stage2_all"].append(sym)
        elif st == 3:
            scan_matches["weinstein_stage3_all"].append(sym)
        elif st == 4:
            scan_matches["weinstein_stage4_all"].append(sym)

        if st == 1 and f["stage_weeks"] <= 6 and f["prev_diff_stage"] == 4:
            scan_matches["stage4_to_stage1_base"].append(sym)
        if st == 2 and f["stage_weeks"] >= 20 and f["dist_40w"] >= 0:
            scan_matches["long_stage2_runs"].append(sym)
        if st == 2 and f["cmp"] > f["sma200"] and f["close_dist_50ema"] <= 2.0:
            scan_matches["pullback_50d_uptrend"].append(sym)
        if st == 2 and f["stage_weeks"] <= 2 and f["prev_diff_stage"] != 2 and f["was_stage2_in_year"]:
            scan_matches["back_in_stage2"].append(sym)
        if st == 2 and f["stage_weeks"] >= 10:
            scan_matches["established_uptrends"].append(sym)
        if f["crossed_above_50"] and f["cmp"] > f["sma200"]:
            scan_matches["back_above_50d"].append(sym)
        if st == 1 and rs >= 50.0 and rs21 is not None and rs > rs21 + 3.0:
            scan_matches["basing_rs_rising"].append(sym)
        if st == 2 and rs >= 60.0 and f["cmp"] < f["ema20"] and r1m < 0:
            scan_matches["stage2_losing_momentum"].append(sym)
        if f["golden_cross"]:
            scan_matches["golden_cross"].append(sym)
        if f["crossed_above_200"]:
            scan_matches["crossed_above_200d"].append(sym)
        if f["all_mas_rising"]:
            scan_matches["above_all_key_mas"].append(sym)
        if f["crossed_above_10m"]:
            scan_matches["monthly_trend_up"].append(sym)
        if f["macd_up"]:
            scan_matches["macd_turned_up"].append(sym)
        if f["st_up"]:
            scan_matches["supertrend_turned_up"].append(sym)

        # --- 4. STRENGTH & MOMENTUM ---
        if mom_r >= 90.0:
            scan_matches["top_10_momentum"].append(sym)
        if r1m > bench_1m and r3m > bench_3m and r6m > bench_6m:
            scan_matches["beating_nifty500"].append(sym)
        if f["sector"] != "Unclassified" and r3m > sec_st["m3"] and r6m > sec_st["m6"]:
            scan_matches["beating_sector"].append(sym)
        if bp_r >= 90.0:
            scan_matches["top_10_buying_pressure"].append(sym)
        if w_r >= 98.0:
            scan_matches["top_2_weekly_gainers"].append(sym)
        if f["ret_ytd"] >= 50.0:
            scan_matches["strong_ytd"].append(sym)
        if f["rsi_d"] >= 70.0:
            scan_matches["overbought_rsi70"].append(sym)
        if st == 2 and f["rsi_d"] <= 35.0:
            scan_matches["short_dip_uptrend"].append(sym)
        if f["rsi_w"] >= 60.0 and 40.0 <= f["rsi_d"] <= 55.0:
            scan_matches["daily_cooloff_weekly_up"].append(sym)
        if f["rsi_w"] >= 60.0 and r3m > 0:
            scan_matches["strong_monthly_rsi"].append(sym)
        if r1y >= 20.0 and f["beta"] is not None and f["beta"] <= 0.80:
            scan_matches["defensive_gainers"].append(sym)
        if rs >= 80.0 and sec_st["quadrant"] == "Leading" and f["sector"] != "Unclassified":
            scan_matches["leaders_in_leading_sectors"].append(sym)
        if st == 2 and sec_st["quadrant"] == "Improving" and f["sector"] != "Unclassified":
            scan_matches["stage2_improving_sector"].append(sym)
        if rs >= 90.0 and sec_st["quadrant"] in ("Lagging", "Weakening") and f["sector"] != "Unclassified":
            scan_matches["strong_stock_weak_sector"].append(sym)
        if st == 2 and sec_st["pct_s2"] >= 50.0 and f["sector"] != "Unclassified":
            scan_matches["stage2_strong_sector"].append(sym)
        if rs >= 70.0 and rs21 is not None and rs42 is not None and rs > rs21 > rs42:
            scan_matches["rs_rising_weeks"].append(sym)
        if st == 1 and r1m >= 3.0 and f["rsi_d"] >= 50.0:
            scan_matches["recovering_mom_stage1"].append(sym)
        if r1y >= 20.0 and f["max_dd_1y"] <= 15.0:
            scan_matches["shallow_falls"].append(sym)
        if r3m < bench_3m and r1m > bench_1m + 2.0:
            scan_matches["rs_just_turned_up"].append(sym)
        if (r1m - bench_1m) >= 10.0:
            scan_matches["index_outperformers_1m"].append(sym)
        if (r3m - bench_3m) >= 20.0:
            scan_matches["index_outperformers_3m"].append(sym)
        if r1w >= 2.0 and r1m > bench_1m and f["rsi_w_rising"] and f["rsi_w"] >= 55.0:
            scan_matches["accelerating_momentum"].append(sym)

        # --- 5. BREAKOUTS & CHART PATTERNS ---
        if f["dist_52w_high"] <= 5.0 and rs >= 70.0:
            scan_matches["near_52w_high_rs70"].append(sym)
        if st in (1, 2) and atr_r <= 10.0:
            scan_matches["quiet_before_move"].append(sym)
        if f["bb_bw_pctile"] <= 10.0:
            scan_matches["bollinger_squeeze"].append(sym)
        if f["bb_bo"]:
            scan_matches["bollinger_breakout"].append(sym)
        if st == 2 and f["stoch_bounce"]:
            scan_matches["stochastic_bounce_s2"].append(sym)
        if st == 2 and f["is_nr7"]:
            scan_matches["nr7_stage2"].append(sym)
        if f["is_inside_day"] and f["dist_52w_high"] <= 2.5:
            scan_matches["inside_day_52w_high"].append(sym)
        if f["gap_pct"] >= 3.0 and f["close_ge_open"] and f["vol_ratio"] >= 2.0:
            scan_matches["gap_up_volume"].append(sym)
        if f["is_bull_engulf"] and f["low_dist_50ema"] <= 2.5:
            scan_matches["bullish_engulfing_50ema"].append(sym)
        if f["is_vcp"]:
            scan_matches["setup_vcp"].append(sym)
        if st == 2 and f["dist_52w_high"] <= 6.0 and rs >= 75.0 and f["atr_pct"] <= 4.0:
            scan_matches["setup_bluesky"].append(sym)
        if f["bluesky_bo_10d"]:
            scan_matches["bluesky_breakout"].append(sym)
        if f["is_flat_base"]:
            scan_matches["setup_flat_base"].append(sym)
        if f["is_cup_handle"]:
            scan_matches["setup_cup_handle"].append(sym)
        if f["is_htf"]:
            scan_matches["setup_high_tight_flag"].append(sym)
        if f["is_double_bottom"]:
            scan_matches["setup_double_bottom"].append(sym)
        if f["is_3wt"]:
            scan_matches["setup_three_weeks_tight"].append(sym)
        if f["adv_20_from_bo"]:
            scan_matches["advancing_20_from_bo"].append(sym)
        if 3.0 <= f["dist_52w_high"] <= 8.0 and f["cmp"] > f["ema20"]:
            scan_matches["approaching_52w_high"].append(sym)
        if st == 2 and abs(r1m) <= 6.0 and f["atr_pct"] <= 2.8 and f["dist_52w_high"] <= 15.0:
            scan_matches["tight_consolidation"].append(sym)

        # --- 6. VOLUME & DELIVERY ---
        if f["w_vol_ratio"] >= 1.5:
            scan_matches["vol_surge_5w"].append(sym)
        if st == 2 and f["w_vol_ratio"] >= 1.2:
            scan_matches["vol_rising_stage2"].append(sym)
        if st == 1 and f["w_vol_ratio"] <= 0.75:
            scan_matches["vol_dryup_stage1"].append(sym)
        if f["vol_5_vs_20"] >= 2.0 and f["day_pct"] > 0:
            scan_matches["vol_spike_upday"].append(sym)
        if dv.get("spike") is not None and dv["spike"] >= 20.0:
            scan_matches["delivery_spike"].append(sym)
        if st == 2 and dv.get("trend_20_vs_63") is not None and dv["trend_20_vs_63"] >= 5.0:
            scan_matches["rising_delivery_s2"].append(sym)
        if f["vol_52w_high"] and f["day_pct"] >= 1.0:
            scan_matches["vol_52w_high_upday"].append(sym)
        if f["vol_ratio"] >= 3.0:
            scan_matches["unusual_volume_3x"].append(sym)
        if st == 2 and r1w < 0 and f["vol_5_vs_20"] <= 0.65:
            scan_matches["vol_dryup_uptrend"].append(sym)
        if r1m >= 10.0 and f["vol_20_vs_60"] >= 1.25:
            scan_matches["sustained_accumulation"].append(sym)
        if r1w >= 5.0 and f["vol_5_vs_20"] >= 1.8:
            scan_matches["explosive_volume_week"].append(sym)

        # --- 7. RESULTS, GROWTH & QUALITY ---
        if fn.get("is_turnaround"):
            scan_matches["turnarounds"].append(sym)
            if f["bo_20d"]:
                scan_matches["turnaround_breaking_out"].append(sym)
        if fn.get("pat_yoy") is not None and fn["pat_yoy"] >= 25.0 and (r1m - bench_1m) <= -5.0:
            scan_matches["good_numbers_lagged"].append(sym)
        if (
            fn.get("opm_bps_yoy") is not None and fn["opm_bps_yoy"] >= 400.0
            and fn.get("rev_yoy") is not None and fn["rev_yoy"] >= 10.0
        ):
            scan_matches["margin_expansion"].append(sym)
        if (
            fn.get("rev_yoy") is not None and fn["rev_yoy"] >= 35.0
            and fn.get("pat_yoy") is not None and fn["pat_yoy"] >= 35.0
        ):
            scan_matches["explosive_growth"].append(sym)
        if (
            fn.get("rev_yoy") is not None and fn["rev_yoy"] >= 20.0
            and sh.get("institutional") is not None and sh["institutional"] < 15.0
        ):
            scan_matches["under_owned_growers"].append(sym)
        if (
            fn.get("roce") is not None and fn["roce"] >= 20.0
            and (fn.get("debt_to_equity") is None or fn["debt_to_equity"] <= 0.5)
            and (fn.get("pe") is None or 0 < fn["pe"] <= 30.0)
            and st in (1, 2)
        ):
            scan_matches["quality_fair_price"].append(sym)
        if fn.get("roce") is not None and fn["roce"] >= 25.0 and fn.get("roe") is not None and fn["roe"] >= 20.0:
            scan_matches["high_returns"].append(sym)
        if fn.get("pe") is not None and 0 < fn["pe"] <= 15.0 and fn.get("roce") is not None and fn["roce"] >= 20.0:
            scan_matches["low_pe_high_returns"].append(sym)
        if fn.get("ev_ebitda") is not None and 0 < fn["ev_ebitda"] <= 8.0 and fn.get("rev_yoy") is not None and fn["rev_yoy"] >= 15.0:
            scan_matches["low_ev_ebitda_growth"].append(sym)
        if fn.get("pb") is not None and 0 < fn["pb"] < 1.0 and fn.get("roe") is not None and fn["roe"] >= 12.0:
            scan_matches["below_book_roe"].append(sym)
        if (
            fn.get("pat_yoy") is not None and fn["pat_yoy"] >= 25.0
            and rs >= 80.0 and f["dist_52w_high"] <= 15.0 and st == 2
        ):
            scan_matches["canslim_style"].append(sym)

        # --- 8. WHO'S BUYING ---
        if prom_up:
            scan_matches["promoters_buying"].append(sym)
        if sh.get("prom_up_3q"):
            scan_matches["promoters_buying_3q"].append(sym)
        if fii_up:
            scan_matches["fiis_buying"].append(sym)
        if dii_up:
            scan_matches["diis_buying"].append(sym)
        if sh.get("inst_up_2q"):
            scan_matches["inst_up_2q"].append(sym)
            if st in (1, 2) and abs(r1m) <= 8.0:
                scan_matches["quiet_accumulation"].append(sym)
        if sh.get("sh_qoq_pct") is not None and sh["sh_qoq_pct"] <= -5.0 and r3m > 0:
            scan_matches["fewer_shareholders_rising"].append(sym)
        if deal_buy:
            scan_matches["heavy_deal_buying"].append(sym)
        if f["bo_10d"] and smart_money_any:
            scan_matches["smart_money_breakout"].append(sym)

        # --- 9. WARNINGS ---
        if st == 4 and rs <= 20.0:
            scan_matches["declining_lagging"].append(sym)
        if f["new_52w_low"]:
            scan_matches["new_52w_low"].append(sym)
        if w_r <= 2.0:
            scan_matches["top_2_weekly_losers"].append(sym)
        if st in (3, 4) and (
            (sh.get("prom_qoq") is not None and sh["prom_qoq"] <= -0.25)
            or (sh.get("inst_qoq") is not None and sh["inst_qoq"] <= -0.5)
            or deal_sell
        ):
            scan_matches["distribution_warning"].append(sym)
        if st == 3 and f["stage_weeks"] <= 3 and f["prev_diff_stage"] == 2:
            scan_matches["entered_stage3"].append(sym)
        if st == 4 and f["stage_weeks"] <= 3 and f["prev_diff_stage"] != 4:
            scan_matches["entered_stage4"].append(sym)
        if f["death_cross"]:
            scan_matches["death_cross"].append(sym)
        if f["crossed_below_200"]:
            scan_matches["crossed_below_200d"].append(sym)
        if f["macd_dn"]:
            scan_matches["macd_turned_down"].append(sym)
        if f["st_dn"]:
            scan_matches["supertrend_turned_down"].append(sym)
        if f["gap_pct"] <= -3.0 and f["close_le_open"] and f["vol_ratio"] >= 2.0:
            scan_matches["gap_down_volume"].append(sym)
        if f["failed_bo"]:
            scan_matches["failed_breakout"].append(sym)
        if sh.get("prom_down_2q"):
            scan_matches["promoters_selling_2q"].append(sym)
        if deal_sell:
            scan_matches["heavy_deal_selling"].append(sym)
        if f["rsi_w"] > 80.0 and f["dist_40w"] >= 30.0:
            scan_matches["overheated"].append(sym)
        if f["dist_52w_low"] <= 3.0:
            scan_matches["near_52w_low"].append(sym)

    # Sort each scan's matching symbols by RS Rank descending (or ascending for Warnings)
    prev_membership = _load_prev_membership(as_of_date)
    current_membership_for_save: Dict[str, List[str]] = {}
    scans_output: List[Dict[str, Any]] = []

    for sd in SCAN_DEFINITIONS:
        sid = sd["id"]
        syms = scan_matches.get(sid, [])
        is_bearish = sd["sentiment"] == "Bearish"
        syms.sort(key=lambda s: features[s].get("rs_rank", 50.0), reverse=not is_bearish)
        current_membership_for_save[sid] = syms

        prev_set = prev_membership.get(sid)
        if prev_set is not None and len(prev_membership) > 0:
            cur_set = set(syms)
            joined_today = len(cur_set - prev_set)
            left_today = len(prev_set - cur_set)
        else:
            joined_today = None
            left_today = None

        top_liquid = sorted(syms, key=lambda s: features[s].get("turnover_cr", 0.0), reverse=True)[:3]
        sample_names = [features[s]["company"] for s in top_liquid]
        scans_output.append({
            **sd,
            "count": len(syms),
            "joined_today": joined_today,
            "left_today": left_today,
            "sample_companies": sample_names,
            "symbols": syms,
        })

    _save_membership_snapshot(as_of_date, current_membership_for_save, prev_membership)

    # Load custom sector lookup once for cross-filtering in Ready Scanners overlay
    try:
        import custom_sector_service
        custom_sec_map = custom_sector_service.get_symbol_custom_sector_lookup()
    except Exception:
        custom_sec_map = {}

    # Compact per-stock index for instant client-side table rendering & multi-scan Combine
    stocks_index: Dict[str, Dict[str, Any]] = {}
    for sym in syms_list:
        f = features[sym]
        transition = (
            f"S{f['prev_diff_stage']}→S{f['stage']} ({f['stage_weeks']}w)"
            if f["prev_diff_stage"] != f["stage"] and f["stage_weeks"] <= 6
            else f"S{f['stage']} ({f['stage_weeks']}w)"
        )
        cs_pair = custom_sec_map.get(sym, ("Unclassified", "Unclassified"))
        fund = f["fund"] or {}
        stocks_index[sym] = {
            "symbol": sym,
            "company": f["company"],
            "sector": f["sector"],
            "custom_sector": cs_pair[0],
            "custom_subsector": cs_pair[1],
            "segment": f["segment"],
            "cmp": f["cmp"],
            "mcap_cr": fund.get("market_cap_cr"),
            "turnover_cr": f["turnover_cr"],
            "day_pct": f["day_pct"],
            "ret_1w": f["ret_1w"],
            "ret_1m": f["ret_1m"],
            "ret_3m": f["ret_3m"],
            "rs_rank": f.get("rs_rank", 50.0),
            "stage": f["stage"],
            "stage_weeks": f["stage_weeks"],
            "stage_transition": transition,
            "rsi_d": f["rsi_d"],
            "rsi_w": f["rsi_w"],
            "vol_ratio": f["vol_ratio"],
            "dist_52w_high": f["dist_52w_high"],
            "dist_40w": f["dist_40w"],
            "ema_spread_pct": f["ema_spread_pct"],
            "rev_yoy": fund.get("rev_yoy"),
            "pat_yoy": fund.get("pat_yoy"),
            "roce": fund.get("roce"),
            "pe": fund.get("pe"),
            "de": fund.get("debt_to_equity"),
            "deliv_pct": (f["deliv"] or {}).get("latest"),
            "net_deal_cr": (f["deals"] or {}).get("net_cr"),
        }

    categories_out = []
    for cid, cname, cdesc in CATEGORY_ORDER:
        c_scans = [s for s in scans_output if s["category"] == cid]
        categories_out.append({
            "id": cid,
            "name": cname,
            "description": cdesc,
            "scan_count": len(c_scans),
        })

    # Stage distribution summary for Weinstein Overview bar
    stage_dist = {
        "stage1": len(scan_matches["weinstein_stage1_all"]),
        "stage2": len(scan_matches["weinstein_stage2_all"]),
        "stage3": len(scan_matches["weinstein_stage3_all"]),
        "stage4": len(scan_matches["weinstein_stage4_all"]),
        "new_stage2": len(scan_matches["new_stage2"]),
        "s4_to_s1": len(scan_matches["stage4_to_stage1_base"]),
        "entered_s3": len(scan_matches["entered_stage3"]),
        "entered_s4": len(scan_matches["entered_stage4"]),
    }

    payload = {
        "as_of_date": as_of_date or datetime.now().strftime("%Y-%m-%d"),
        "universe": u_key,
        "universe_count": len(syms_list),
        "total_scans": len(scans_output),
        "stage_distribution": stage_dist,
        "categories": categories_out,
        "scans": scans_output,
        "stocks_index": stocks_index,
        "elapsed_sec": round(time.time() - t0, 2),
    }

    with _SCAN_CACHE_LOCK:
        _SCAN_MEMORY_CACHE["universe"] = u_key
        _SCAN_MEMORY_CACHE["ts"] = time.time()
        _SCAN_MEMORY_CACHE["payload"] = payload
        _SYMBOL_SCANS_CACHE["payload_id"] = None

    if u_key == "ALL_NSE_PLUS_SME":
        try:
            with open(READY_SCANNERS_CACHE_FILE, "w", encoding="utf-8") as cf:
                json.dump(payload, cf)
        except Exception as e:
            logger.debug(f"Could not write ready scanners cache file: {e}")

    logger.info(
        f"Ready Scanners computed {len(scans_output)} scans across {len(syms_list)} stocks "
        f"(universe={u_key}) in {payload['elapsed_sec']}s."
    )
    return payload


def _get_cached_payload_readonly() -> Optional[Dict[str, Any]]:
    """
    Strictly non-blocking cache reader: returns in-memory or on-disk Ready Scanners payload
    without ever triggering a multi-second scan recompute.
    """
    with _SCAN_CACHE_LOCK:
        if _SCAN_MEMORY_CACHE["payload"] is not None:
            return _SCAN_MEMORY_CACHE["payload"]
        if READY_SCANNERS_CACHE_FILE.exists():
            try:
                with open(READY_SCANNERS_CACHE_FILE, "r", encoding="utf-8") as cf:
                    disk_payload = json.load(cf)
                if isinstance(disk_payload, dict) and disk_payload.get("scans") and disk_payload.get("stocks_index"):
                    _SCAN_MEMORY_CACHE["universe"] = disk_payload.get("universe") or "ALL_NSE_PLUS_SME"
                    _SCAN_MEMORY_CACHE["ts"] = READY_SCANNERS_CACHE_FILE.stat().st_mtime
                    _SCAN_MEMORY_CACHE["payload"] = disk_payload
                    _SYMBOL_SCANS_CACHE["payload_id"] = None
                    return disk_payload
            except Exception:
                pass
    return None


def get_symbol_to_scans_lookup() -> Dict[str, List[Dict[str, Any]]]:
    """
    Fast reverse index: symbol -> active Ready Scanners metadata list.
    Returns empty dict if scanners cache has not been populated yet.
    """
    payload = _get_cached_payload_readonly()
    if not payload:
        return {}
    pid = id(payload)
    if _SYMBOL_SCANS_CACHE.get("payload_id") == pid and _SYMBOL_SCANS_CACHE.get("by_sym"):
        return _SYMBOL_SCANS_CACHE["by_sym"]

    by_sym: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for sc in payload.get("scans") or []:
        meta = {
            "id": sc.get("id"),
            "name": sc.get("name"),
            "category": sc.get("category"),
            "sentiment": sc.get("sentiment"),
        }
        for sym in sc.get("symbols") or []:
            csym = str(sym or "").strip().upper()
            if csym:
                by_sym[csym].append(meta)

    result = dict(by_sym)
    _SYMBOL_SCANS_CACHE["payload_id"] = pid
    _SYMBOL_SCANS_CACHE["by_sym"] = result
    return result


def get_symbol_cached_scanner_context(symbol: str) -> Dict[str, Any]:
    """Returns cached Stan Weinstein Stage, RS Rank, 40W distance, and active scans for one symbol."""
    clean = str(symbol or "").replace(".NS", "").replace(".BO", "").strip().upper()
    payload = _get_cached_payload_readonly()
    if not payload or not clean:
        return {}
    s_info = (payload.get("stocks_index") or {}).get(clean) or {}
    scans = get_symbol_to_scans_lookup().get(clean) or []
    return {
        "weinstein_stage": s_info.get("stage"),
        "stage_weeks": s_info.get("stage_weeks"),
        "stage_transition": s_info.get("stage_transition"),
        "rs_rank": s_info.get("rs_rank"),
        "dist_40w": s_info.get("dist_40w"),
        "active_scans": scans[:10],
        "active_scans_total": len(scans),
    }


def get_cached_scanner_overview_highlights() -> Dict[str, Any]:
    """Returns compact Ready Scanners summary cards strictly from cached payload (non-blocking)."""
    payload = _get_cached_payload_readonly()
    if not payload:
        return {"available": False, "items": [], "stage_distribution": {}}

    by_id = {sc.get("id"): sc for sc in (payload.get("scans") or []) if sc.get("id")}
    stocks_idx = payload.get("stocks_index") or {}

    def _entry(scan_id: str, label: str, fallback_ids: Optional[List[str]] = None) -> Dict[str, Any]:
        sc = by_id.get(scan_id)
        if not sc and fallback_ids:
            for fid in fallback_ids:
                if by_id.get(fid):
                    sc = by_id[fid]
                    break
        syms = (sc.get("symbols") or []) if sc else []
        top_syms = sorted(
            syms,
            key=lambda s: float((stocks_idx.get(s) or {}).get("turnover_cr") or 0.0),
            reverse=True,
        )[:3]
        return {
            "scan_id": sc.get("id") if sc else scan_id,
            "label": label,
            "count": int(sc.get("count") or len(syms)) if sc else 0,
            "joined_today": sc.get("joined_today") if sc else None,
            "top_symbols": top_syms,
        }

    items = [
        _entry("stage2_leaders", "Stage 2 Leaders"),
        _entry("new_stage2", "Fresh Stage 2 Breakouts"),
        _entry("vcp", "VCP Volatility Coils"),
        _entry("bullish_rsi_div_daily", "Bullish Turning Pivots", ["bullish_macd_div", "ema_pinch_coil"]),
    ]
    return {
        "available": True,
        "as_of_date": payload.get("as_of_date"),
        "universe_count": payload.get("universe_count"),
        "total_scans": payload.get("total_scans"),
        "stage_distribution": payload.get("stage_distribution") or {},
        "items": items,
    }

