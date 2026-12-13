"""
custom_sector_service.py
========================
Manages the strictly non-overlapping Custom Sector & Sub-Sector taxonomy imported
from the user's Custom Sector Composition PDF, powers the Equal-Weighted (and MCap-Weighted)
Sector Tracker with 60-day composite trend sparklines & constituent drill-downs,
provides Cross-Filter metadata (Custom Sectors, Sub-Sectors, Indices, Market Cap),
and runs fresh background fundamentals enrichment (P/E, D/E, Market Cap, ROE, P/B)
via yfinance into terminal.db.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import sqlite3
import statistics
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

import app_paths
import db

logger = logging.getLogger("custom_sector_service")

PDF_RELATIVE_PATH = "public/assets/aistudio/Sectors_-_Sheet1_a2f84931.pdf"
PARSED_CACHE_FILENAME = "custom_sector_pdf_parsed.json"
PARSED_SCHEMA_VERSION = 2
TRACKER_SCHEMA_VERSION = 4

_INIT_LOCK = threading.RLock()
_TAXONOMY_CACHE: Optional[Dict[str, Any]] = None
_TRACKER_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_CONSTITUENTS_CACHE: Tuple[float, Dict[str, List[Dict[str, Any]]]] = (0.0, {})
_TRACKER_TTL_SECONDS = 300.0
_MCAP_BACKFILL_DONE = False

# Fresh fundamentals enrichment state
_FUND_SYNC_LOCK = threading.RLock()
_FUND_SYNC_STATE: Dict[str, Any] = {
    "running": False,
    "started_at": None,
    "finished_at": None,
    "total_target": 0,
    "processed": 0,
    "updated": 0,
    "failed": 0,
    "last_error": None,
}

# Preferred sector display order (35 classified sectors from PDF, followed by unclassified buckets)
DEFAULT_SECTOR_ORDER: List[str] = [
    "Wires and Cables",
    "Recycling",
    "Jewellery",
    "Contract Manufacturing",
    "Energy",
    "Auto",
    "Defence",
    "Mining & Minerals",
    "Power",
    "Chemicals",
    "Paper & Packaging",
    "Healthcare",
    "Logistics",
    "Textiles",
    "Diversified",
    "Consumer Goods",
    "Capital Goods",
    "Paint & Adhesives",
    "Steel",
    "Building Materials & Home Improvement",
    "BFSI",
    "Telecom",
    "Food & Agri",
    "Aviation",
    "Real Estate & Infra",
    "FMCG",
    "Technology",
    "Retail & Hospitality",
    "Railways",
    "Cement",
    "Media",
    "Education",
    "Trading",
    "Footwear",
    "Services",
    "Not Classified: Below 100cr Market Cap",
    "Unclassified",
]


def _get_pdf_path() -> Optional[Path]:
    candidates = [
        Path(PDF_RELATIVE_PATH),
        app_paths.get_bundle_path(PDF_RELATIVE_PATH),
        Path("/app/applet") / PDF_RELATIVE_PATH,
    ]
    for p in candidates:
        if p.exists():
            return p
    return None


def _get_parsed_cache_path() -> Path:
    return app_paths.get_data_path(PARSED_CACHE_FILENAME)


def _norm_strict(name: str) -> str:
    s = (name or "").lower().replace("&", " and ")
    s = re.sub(r"\blimited\b", "ltd", s)
    s = re.sub(r"[^a-z0-9]+", "", s)
    return s


def _norm_loose(name: str) -> str:
    s = (name or "").lower().replace("&", " and ")
    s = re.sub(r"\([^)]*\)", " ", s)
    s = re.sub(
        r"\b(limited|ltd|india|indian|private|pvt|the|industries|industry|ind|enterprises|enterprise|corporation|corp|company|co|holdings|holding|ventures|international|intl|global|solutions|infra|infrastructure|projects|products|systems|technologies|tech)\b",
        " ",
        s,
    )
    return re.sub(r"[^a-z0-9]+", "", s)


def _norm_core_words(name: str) -> str:
    s = (name or "").lower().replace("&", " and ")
    s = re.sub(r"\b(limited|ltd|private|pvt|the)\b", " ", s)
    return re.sub(r"[^a-z0-9]+", "", s)


_ABBREV_TOKENS: Dict[str, str] = {
    "solu": "solutions", "sltn": "solutions", "soln": "solutions", "sol": "solutions",
    "indus": "industries", "ind": "industries", "inds": "industries", "indl": "industrial", "industri": "industries",
    "ser": "services", "serv": "services", "servs": "services", "srvcs": "services",
    "consult": "consulting", "tech": "technologies", "techno": "technologies",
    "infra": "infrastructure", "infrastruct": "infrastructure", "infratech": "infratechnologies",
    "engg": "engineering", "eng": "engineering", "engin": "engineering",
    "electron": "electronics", "elec": "electricals", "electr": "electricals",
    "pharma": "pharmaceuticals", "pharm": "pharmaceuticals", "chem": "chemicals",
    "fin": "finance", "fincorp": "finance", "finvest": "finance",
    "hosp": "hospitality", "hsg": "housing", "const": "construction", "cons": "constructions",
    "mfgr": "manufacturing", "mfg": "manufacturing", "manuf": "manufacturers", "mach": "machineries",
    "logi": "logistics", "trans": "transportation", "comm": "communications", "tele": "telecom",
    "agri": "agriculture", "lab": "laboratories", "labs": "laboratories", "mktg": "marketing",
    "proj": "projects", "prod": "products", "compo": "components", "sys": "systems", "syst": "systems",
    "entp": "enterprises", "ent": "enterprises", "int": "international", "intl": "international", "internation": "international",
    "inv": "investments", "invt": "investments", "dev": "developers", "devp": "developers",
    "tex": "textiles", "text": "textiles", "auto": "automotive", "petro": "petrochemicals",
    "pkg": "packaging", "pack": "packaging", "mgmt": "management", "realt": "realty",
    "prop": "properties", "secs": "securities", "sec": "securities", "asso": "associates",
    "assoc": "associates", "corpn": "corporation", "co": "company", "imp": "impex",
    "exp": "exports", "trad": "trading", "ferti": "fertilizers", "rubb": "rubber",
    "prem": "premium", "simulat": "simulation", "mechatro": "mechatronics", "res": "research",
    "n": "and", "l": "ltd", "lt": "ltd", "lim": "ltd", "li": "ltd", "limitd": "ltd",
}


def _norm_expanded_words(name: str) -> List[str]:
    s = re.sub(r"\([^)]*\)", " ", (name or "").lower().replace("&", " and "))
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    out: List[str] = []
    for t in s.split():
        t2 = _ABBREV_TOKENS.get(t, t)
        if t2 in {"the", "limited", "ltd", "private", "pvt", "of", "and"}:
            continue
        out.append(t2)
    return out


def _abbrev_word_match_score(db_words: List[str], pdf_words: List[str]) -> int:
    """High-precision word-prefix matcher specifically for NSE 25-char truncated SME names."""
    if not db_words or not pdf_words:
        return 0
    if db_words == pdf_words:
        return 100
    if "".join(db_words) == "".join(pdf_words):
        return 98
    # DB word can be truncated by NSE, NEVER allow short pdf word to match longer db word prefix
    w0_db, w0_pdf = db_words[0], pdf_words[0]
    first_ok = (w0_pdf == w0_db) or (len(db_words) >= 2 and len(w0_db) >= 5 and w0_pdf.startswith(w0_db))
    if not first_ok:
        return 0
    if len(db_words) == 1:
        return 85 if (len(w0_db) >= 8 and w0_pdf == w0_db and len(pdf_words) == 1) else 0
    # Require tight sequential token alignment without skipping words arbitrarily
    pi = 1
    matched = 1
    for idx, dw in enumerate(db_words[1:], start=1):
        if pi >= len(pdf_words):
            return 0
        pw = pdf_words[pi]
        # Allow skipping 'india'/'indian' once if missing from SME 25-char string
        if pw in {"india", "indian"} and dw not in {"india", "indian", "i"} and (pi + 1) < len(pdf_words):
            pi += 1
            pw = pdf_words[pi]
        if pw == dw or (len(dw) >= 2 and pw.startswith(dw)) or (dw == "i" and pw == "india"):
            matched += 1
            pi += 1
        else:
            return 0
    if matched == len(db_words):
        return 75 + min(20, matched * 4)
    return 0


def _parse_pdf_hierarchy() -> Dict[str, Any]:
    """
    Deterministically parses the 191-page Custom Sector PDF using character RGB color:
      - r < 0.15         -> Level 1: Custom Sector
      - 0.20 <= r < 0.36 -> Level 2: Custom Sub-Sector (Industry)
      - r >= 0.36        -> Level 3: Company row (+ right-side Market Cap in Cr)
    Caches the parsed JSON in data/ so subsequent restarts are instant.
    """
    cache_path = _get_parsed_cache_path()
    if cache_path.exists():
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                cached = json.load(f)
            if (
                cached
                and cached.get("schema_version") == PARSED_SCHEMA_VERSION
                and cached.get("records")
                and len(cached["records"]) > 4000
            ):
                return cached
        except Exception as exc:
            logger.warning(f"Ignoring stale/corrupted custom sector parsed cache: {exc}")

    pdf_path = _get_pdf_path()
    if not pdf_path:
        logger.warning("Custom Sector PDF not found at %s", PDF_RELATIVE_PATH)
        return {"schema_version": PARSED_SCHEMA_VERSION, "sectors": [], "subsectors": [], "records": []}

    import pdfplumber  # Lazy import so steady-state restarts don't pay pdfplumber import cost

    sectors: List[Dict[str, Any]] = []
    subsectors: List[Dict[str, Any]] = []
    records: List[Dict[str, Any]] = []
    cur_sector: Optional[str] = None
    cur_sub: Optional[str] = None

    skip_headers = {
        "Sector",
        "Sector earnings growth",
        "Open a sector to see its industries and companies",
        "Collapse all",
    }

    logger.info("Parsing Custom Sector Composition PDF (%s)...", pdf_path)
    t0 = time.time()
    with pdfplumber.open(str(pdf_path)) as pdf:
        for page in pdf.pages:
            lines: List[List[Dict[str, Any]]] = []
            for ch in sorted(page.chars, key=lambda c: (round(c["top"], 1), c["x0"])):
                if not lines or abs(ch["top"] - lines[-1][0]["top"]) > 3.0:
                    lines.append([ch])
                else:
                    lines[-1].append(ch)
            for ln in lines:
                ln.sort(key=lambda c: c["x0"])
                left_chars = [c for c in ln if c["x0"] < 392]
                right_chars = [c for c in ln if c["x0"] >= 392]
                if not left_chars:
                    continue
                left_text = "".join(c["text"] for c in left_chars).strip()
                if not left_text or left_text in skip_headers:
                    continue
                col = left_chars[0].get("non_stroking_color")
                if isinstance(col, (tuple, list)) and len(col) >= 1:
                    r = float(col[0])
                elif isinstance(col, (int, float)):
                    r = float(col)
                else:
                    r = 0.5

                if r < 0.15:
                    m = re.match(r"^(.*?)(\d+)(?:\s*few)?$", left_text, re.IGNORECASE)
                    sec_name = m.group(1).strip() if m else left_text
                    cnt = int(m.group(2)) if m else None
                    cur_sector = sec_name
                    cur_sub = None
                    sectors.append({"name": sec_name, "pdf_count": cnt})
                elif 0.20 <= r < 0.36:
                    m = re.match(r"^(.*?)(\d+)(?:\s*few)?$", left_text, re.IGNORECASE)
                    sub_name = m.group(1).strip() if m else left_text
                    cnt = int(m.group(2)) if m else None
                    cur_sub = sub_name
                    if cur_sector:
                        subsectors.append({"sector": cur_sector, "name": sub_name, "pdf_count": cnt})
                elif r >= 0.36 and cur_sector:
                    base_col = left_chars[0].get("non_stroking_color")
                    main_chars: List[str] = []
                    badge_chars: List[str] = []
                    in_badge = False
                    for c in left_chars:
                        if c.get("non_stroking_color") != base_col:
                            in_badge = True
                        if in_badge:
                            badge_chars.append(c["text"])
                        else:
                            main_chars.append(c["text"])
                    comp_name = "".join(main_chars).strip()
                    badge_text = "".join(badge_chars).strip()
                    m_trail = re.search(r"(Stage\s*[1-4]|Recent\s*IPO|Worked\s*out|SME)+$", comp_name)
                    if m_trail:
                        badge_text = (badge_text + " " + m_trail.group(0)).strip()
                        comp_name = comp_name[: m_trail.start()].strip()
                    mcap_cr: Optional[float] = None
                    if right_chars:
                        right_text = "".join(c["text"] for c in right_chars).strip()
                        m_mc = re.search(r"₹\s*([\d,]+(?:\.\d+)?)\s*Cr", right_text)
                        if m_mc:
                            try:
                                mc_v = float(m_mc.group(1).replace(",", ""))
                                if math.isfinite(mc_v) and mc_v > 0:
                                    mcap_cr = round(mc_v, 2)
                            except Exception:
                                pass
                    if comp_name:
                        records.append(
                            {
                                "sector": cur_sector,
                                "subsector": cur_sub or cur_sector,
                                "company_name": comp_name,
                                "badges": badge_text,
                                "mcap_cr": mcap_cr,
                            }
                        )

    payload = {
        "schema_version": PARSED_SCHEMA_VERSION,
        "parsed_at": datetime.utcnow().isoformat(),
        "sectors": sectors,
        "subsectors": subsectors,
        "records": records,
    }
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump(payload, f)
    except Exception as exc:
        logger.warning(f"Could not write parsed PDF cache: {exc}")

    logger.info(
        "Parsed Custom Sector PDF in %.1fs: %d sectors, %d subsectors, %d company rows",
        time.time() - t0,
        len(sectors),
        len(subsectors),
        len(records),
    )
    return payload


def _is_unclassified_sector(sector_name: str) -> bool:
    s = (sector_name or "").strip().lower()
    return s.startswith("not classified") or s == "unclassified" or not s


def _backfill_fundamentals_from_sources(
    pdf_mcaps_by_name: Optional[Dict[str, float]] = None,
) -> int:
    """
    Fills missing Market Cap (market_cap_cr IS NULL or <= 0), P/E, and D/E in
    fundamentals using authentic local records from quarterly_results and the
    user's Custom Sector PDF without overwriting existing positive live values.
    """
    global _MCAP_BACKFILL_DONE, _TAXONOMY_CACHE
    updated_rows = 0
    now_iso = datetime.utcnow().isoformat()

    if pdf_mcaps_by_name is None:
        parsed = _parse_pdf_hierarchy()
        pdf_mcaps_by_name = {}
        for rec in parsed.get("records") or []:
            cname = str(rec.get("company_name") or "").strip()
            mc = rec.get("mcap_cr")
            if cname and mc is not None and float(mc) > 0:
                pdf_mcaps_by_name[_norm_strict(cname)] = float(mc)

    with db.get_db_connection() as conn:
        q_rows = conn.execute(
            """
            SELECT symbol, market_cap, pe, debt_to_equity
            FROM quarterly_results
            WHERE (market_cap IS NOT NULL AND market_cap > 0)
               OR (pe IS NOT NULL AND pe > 0 AND pe < 1000)
               OR (debt_to_equity IS NOT NULL)
            ORDER BY id ASC
            """
        ).fetchall()
        q_map: Dict[str, Dict[str, Optional[float]]] = {}
        for qr in q_rows:
            sym = str(qr["symbol"] or "").strip().upper()
            if not sym:
                continue
            entry = q_map.setdefault(sym, {"mc": None, "pe": None, "de": None})
            if qr["market_cap"] is not None and float(qr["market_cap"]) > 0:
                entry["mc"] = round(float(qr["market_cap"]), 2)
            if qr["pe"] is not None and 0 < float(qr["pe"]) < 1000:
                entry["pe"] = round(float(qr["pe"]), 2)
            if qr["debt_to_equity"] is not None:
                entry["de"] = round(float(qr["debt_to_equity"]), 2)

        sym_rows = conn.execute(
            """
            SELECT s.symbol, c.pdf_company_name,
                   f.market_cap_cr, f.pe, f.debt_to_equity
            FROM symbols s
            LEFT JOIN custom_sector_map c ON c.symbol = s.symbol
            LEFT JOIN fundamentals f ON f.symbol = s.symbol
            """
        ).fetchall()

        to_upsert: List[Tuple[str, Optional[float], Optional[float], Optional[float], str, str]] = []
        for sr in sym_rows:
            sym = str(sr["symbol"] or "").strip().upper()
            if not sym:
                continue
            cur_mc = float(sr["market_cap_cr"]) if (sr["market_cap_cr"] is not None and float(sr["market_cap_cr"]) > 0) else None
            cur_pe = float(sr["pe"]) if (sr["pe"] is not None and 0 < float(sr["pe"]) < 1000) else None
            cur_de = float(sr["debt_to_equity"]) if sr["debt_to_equity"] is not None else None

            q = q_map.get(sym, {})
            new_mc = cur_mc
            if new_mc is None:
                if q.get("mc") is not None:
                    new_mc = q["mc"]
                elif sr["pdf_company_name"]:
                    pmc = pdf_mcaps_by_name.get(_norm_strict(str(sr["pdf_company_name"])))
                    if pmc is not None and pmc > 0:
                        new_mc = round(pmc, 2)

            new_pe = cur_pe if cur_pe is not None else q.get("pe")
            new_de = cur_de if cur_de is not None else q.get("de")

            if (cur_mc is None and new_mc is not None) or (cur_pe is None and new_pe is not None) or (cur_de is None and new_de is not None):
                to_upsert.append((sym, new_mc, new_pe, new_de, "pdf_qres_backfill", now_iso))

        if to_upsert:
            conn.executemany(
                """
                INSERT INTO fundamentals (symbol, market_cap_cr, pe, debt_to_equity, source, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol) DO UPDATE SET
                    market_cap_cr = CASE
                        WHEN fundamentals.market_cap_cr IS NULL OR fundamentals.market_cap_cr <= 0
                        THEN COALESCE(excluded.market_cap_cr, fundamentals.market_cap_cr)
                        ELSE fundamentals.market_cap_cr
                    END,
                    pe = COALESCE(fundamentals.pe, excluded.pe),
                    debt_to_equity = COALESCE(fundamentals.debt_to_equity, excluded.debt_to_equity),
                    updated_at = excluded.updated_at
                """,
                to_upsert,
            )
            conn.commit()
            updated_rows = len(to_upsert)
            _TAXONOMY_CACHE = None
            _TRACKER_CACHE.clear()
            logger.info("Backfilled missing MCap/P/E/D/E for %d symbols from PDF & quarterly results", updated_rows)

    _MCAP_BACKFILL_DONE = True
    return updated_rows


def ensure_custom_sector_map(force_reparse: bool = False) -> Dict[str, Any]:
    """
    Ensures the custom_sector_map table exists in terminal.db and is populated
    with a strictly non-overlapping 1-to-1 mapping for all DB symbols.
    """
    global _TAXONOMY_CACHE, _MCAP_BACKFILL_DONE
    with _INIT_LOCK:
        with db.get_db_connection() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS custom_sector_map (
                    symbol TEXT PRIMARY KEY,
                    custom_sector TEXT NOT NULL,
                    custom_subsector TEXT NOT NULL,
                    pdf_company_name TEXT,
                    match_type TEXT DEFAULT 'exact',
                    updated_at TEXT
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_csm_sector ON custom_sector_map(custom_sector, custom_subsector)"
            )
            existing_count = conn.execute("SELECT COUNT(*) FROM custom_sector_map").fetchone()[0]
            sym_count = conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0]
            dirty_sub_cnt = conn.execute(
                "SELECT COUNT(*) FROM custom_sector_map WHERE custom_subsector LIKE '%2few%'"
            ).fetchone()[0]
            abbrev_done_cnt = conn.execute(
                "SELECT COUNT(*) FROM custom_sector_map WHERE match_type IN ('abbrev', 'word_prefix')"
            ).fetchone()[0]

            if existing_count >= max(1, sym_count - 10) and dirty_sub_cnt == 0 and abbrev_done_cnt > 0 and not force_reparse:
                if not _MCAP_BACKFILL_DONE:
                    _backfill_fundamentals_from_sources()
                return {"status": "ready", "rows": existing_count}

            if force_reparse:
                cache_path = _get_parsed_cache_path()
                if cache_path.exists():
                    try:
                        cache_path.unlink()
                    except Exception:
                        pass

            parsed = _parse_pdf_hierarchy()
            records = parsed.get("records") or []

            # Load all DB symbols + market caps
            sym_rows = conn.execute("SELECT symbol, company_name FROM symbols").fetchall()
            mcap_rows = conn.execute("SELECT symbol, market_cap_cr FROM fundamentals").fetchall()
            mcap_map = {str(r["symbol"]).upper(): r["market_cap_cr"] for r in mcap_rows}
            q_mcap_rows = conn.execute(
                "SELECT symbol, market_cap FROM quarterly_results WHERE market_cap IS NOT NULL AND market_cap > 0"
            ).fetchall()
            for qr in q_mcap_rows:
                qsym = str(qr["symbol"]).upper()
                if not (mcap_map.get(qsym) and float(mcap_map[qsym]) > 0):
                    mcap_map[qsym] = float(qr["market_cap"])

            # Build deterministic lookup indexes
            strict_idx: Dict[str, str] = {}
            core_idx: Dict[str, List[str]] = defaultdict(list)
            loose_idx: Dict[str, List[str]] = defaultdict(list)
            sym_direct: Dict[str, str] = {}

            for r in sym_rows:
                sym = str(r["symbol"] or "").strip().upper()
                cname = str(r["company_name"] or "").strip()
                if not sym:
                    continue
                sym_direct[sym.lower()] = sym
                if cname:
                    k1 = _norm_strict(cname)
                    if k1 and k1 not in strict_idx:
                        strict_idx[k1] = sym
                    kc = _norm_core_words(cname)
                    if kc:
                        core_idx[kc].append(sym)
                    kl = _norm_loose(cname)
                    if kl:
                        loose_idx[kl].append(sym)

            # Match PDF rows -> DB symbols strictly 1-to-1 (preferring classified sector over unclassified)
            assigned: Dict[str, Tuple[str, str, str, str, Optional[float]]] = {}
            pdf_mcaps_by_name: Dict[str, float] = {}
            pdf_exp_idx: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
            pdf_prefix_entries: List[Tuple[List[str], List[str], Dict[str, Any]]] = []

            for rec in records:
                sec = str(rec.get("sector") or "").strip()
                sub = str(rec.get("subsector") or sec).strip()
                cname = str(rec.get("company_name") or "").strip()
                rec_mc = rec.get("mcap_cr")
                if cname and rec_mc is not None and float(rec_mc) > 0:
                    pdf_mcaps_by_name[_norm_strict(cname)] = float(rec_mc)
                if not sec or not cname:
                    continue

                ew = _norm_expanded_words(cname)
                if ew:
                    ew_no = [x for x in ew if x not in {"india", "indian"}]
                    pdf_exp_idx[" ".join(ew)].append(rec)
                    pdf_exp_idx["".join(ew)].append(rec)
                    pdf_prefix_entries.append((ew, ew_no, rec))

                k1 = _norm_strict(cname)
                kc = _norm_core_words(cname)
                kl = _norm_loose(cname)

                # Match EVERY symbol sharing the exact normalized company name (handles DVR / -RE tickers too)
                matched_syms: List[Tuple[str, str]] = []
                if k1 in strict_idx:
                    matched_syms.append((strict_idx[k1], "exact"))
                elif k1 in sym_direct:
                    matched_syms.append((sym_direct[k1], "exact"))

                if kc and kc in core_idx:
                    for csym in core_idx[kc]:
                        if not any(ms[0] == csym for ms in matched_syms):
                            matched_syms.append((csym, "core" if len(core_idx[kc]) == 1 else "exact"))
                if not matched_syms and kl and len(loose_idx.get(kl, [])) == 1:
                    matched_syms.append((loose_idx[kl][0], "normalized"))

                for sym, mtype in matched_syms:
                    if sym in assigned:
                        prev_sec = assigned[sym][0]
                        if _is_unclassified_sector(prev_sec) and not _is_unclassified_sector(sec):
                            assigned[sym] = (sec, sub, cname, mtype, rec_mc)
                    else:
                        assigned[sym] = (sec, sub, cname, mtype, rec_mc)

            # Second pass: recover NSE 25-char truncated SME names & abbreviated company names cleanly
            for r in sym_rows:
                sym = str(r["symbol"] or "").strip().upper()
                cname = str(r["company_name"] or "").strip()
                if not sym or sym in assigned or not cname or cname.lower() == "nan" or sym.startswith("*"):
                    continue
                if db.is_etf_or_fund(sym, cname, ""):
                    continue
                dw = _norm_expanded_words(cname)
                if not dw:
                    continue
                dw_no = [x for x in dw if x not in {"india", "indian"}]
                k_sp = " ".join(dw)
                k_jn = "".join(dw)
                direct_cands = pdf_exp_idx.get(k_sp) or pdf_exp_idx.get(k_jn)
                if direct_cands:
                    non_unc = [x for x in direct_cands if not _is_unclassified_sector(str(x.get("sector") or ""))]
                    pick_pool = non_unc or direct_cands
                    secs = {str(x.get("sector") or "") for x in pick_pool}
                    if len(secs) == 1:
                        ch = pick_pool[0]
                        assigned[sym] = (str(ch["sector"]).strip(), str(ch.get("subsector") or ch["sector"]).strip(), str(ch["company_name"]).strip(), "abbrev", ch.get("mcap_cr"))
                        continue

                best_score = 0
                best_recs: List[Dict[str, Any]] = []
                for pw, pw_no, rec in pdf_prefix_entries:
                    sc = _abbrev_word_match_score(dw, pw)
                    if sc == 0 and dw_no and pw_no and len(dw_no) >= 2:
                        sc = _abbrev_word_match_score(dw_no, pw_no)
                    if sc > best_score:
                        best_score = sc
                        best_recs = [rec]
                    elif sc == best_score and sc > 0:
                        best_recs.append(rec)

                if best_score >= 82 and best_recs:
                    non_unc = [x for x in best_recs if not _is_unclassified_sector(str(x.get("sector") or ""))]
                    pick_pool = non_unc or best_recs
                    secs = {str(x.get("sector") or "") for x in pick_pool}
                    if len(secs) == 1:
                        ch = pick_pool[0]
                        assigned[sym] = (str(ch["sector"]).strip(), str(ch.get("subsector") or ch["sector"]).strip(), str(ch["company_name"]).strip(), "word_prefix", ch.get("mcap_cr"))

            # Assign remaining DB symbols to Below 100cr / Unclassified so 100% of DB has 1 non-overlapping bucket
            now_iso = datetime.utcnow().isoformat()
            rows_to_insert: List[Tuple[str, str, str, Optional[str], str, str]] = []
            for r in sym_rows:
                sym = str(r["symbol"] or "").strip().upper()
                if not sym:
                    continue
                if sym in assigned:
                    sec, sub, pdf_name, mtype, rec_mc = assigned[sym]
                    rows_to_insert.append((sym, sec, sub, pdf_name, mtype, now_iso))
                else:
                    mc = mcap_map.get(sym)
                    if mc is not None and 0.0 < float(mc) < 100.0:
                        rows_to_insert.append(
                            (
                                sym,
                                "Not Classified: Below 100cr Market Cap",
                                "Not Classified: Below 100cr Market Cap",
                                None,
                                "fallback_below100",
                                now_iso,
                            )
                        )
                    else:
                        rows_to_insert.append((sym, "Unclassified", "Unclassified", None, "fallback_unclassified", now_iso))

            conn.execute("DELETE FROM custom_sector_map")
            conn.executemany(
                """
                INSERT INTO custom_sector_map
                    (symbol, custom_sector, custom_subsector, pdf_company_name, match_type, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                rows_to_insert,
            )
            conn.commit()

        _backfill_fundamentals_from_sources(pdf_mcaps_by_name=pdf_mcaps_by_name)
        _TAXONOMY_CACHE = None
        _TRACKER_CACHE.clear()
        logger.info(
            "Seeded custom_sector_map: %d total DB symbols (%d matched from PDF, 0 overlaps)",
            len(rows_to_insert),
            len(assigned),
        )
        return {"status": "seeded", "rows": len(rows_to_insert), "matched_from_pdf": len(assigned)}


def get_symbol_custom_sector_lookup() -> Dict[str, Tuple[str, str]]:
    """Fast dictionary of SYMBOL -> (custom_sector, custom_subsector)."""
    ensure_custom_sector_map()
    with db.get_db_connection() as conn:
        rows = conn.execute(
            "SELECT symbol, custom_sector, custom_subsector FROM custom_sector_map"
        ).fetchall()
    return {str(r["symbol"]).upper(): (r["custom_sector"], r["custom_subsector"]) for r in rows}


def get_symbol_custom_sector(symbol: str) -> Tuple[Optional[str], Optional[str]]:
    """Fast single-symbol lookup returning (custom_sector, custom_subsector)."""
    clean = str(symbol or "").replace(".NS", "").replace(".BO", "").strip().upper()
    if not clean:
        return None, None
    try:
        ensure_custom_sector_map()
        with db.get_db_connection() as conn:
            row = conn.execute(
                "SELECT custom_sector, custom_subsector FROM custom_sector_map WHERE symbol = ?",
                (clean,),
            ).fetchone()
        if row:
            return str(row["custom_sector"]), str(row["custom_subsector"])
    except Exception:
        pass
    return None, None


def get_taxonomy_payload(force_refresh: bool = False) -> Dict[str, Any]:
    """
    Returns full zero-overlap Custom Sector & Sub-Sector hierarchy, Index memberships,
    and per-symbol cross-filter metadata for instant client-side filtering across
    Growth Matrix, Result Analysis, Sector Tracker, and Ready Scanners.
    """
    global _TAXONOMY_CACHE
    if _TAXONOMY_CACHE is not None and not force_refresh:
        return _TAXONOMY_CACHE

    ensure_custom_sector_map()

    with db.get_db_connection() as conn:
        csm_rows = conn.execute(
            "SELECT symbol, custom_sector, custom_subsector, match_type FROM custom_sector_map"
        ).fetchall()
        fund_rows = conn.execute(
            "SELECT symbol, market_cap_cr, pe, debt_to_equity, roe, roce, pb FROM fundamentals"
        ).fetchall()
        idx_rows = conn.execute(
            "SELECT index_name, symbol FROM index_constituents"
        ).fetchall()

    fund_map: Dict[str, Dict[str, Any]] = {}
    for r in fund_rows:
        sym = str(r["symbol"] or "").strip().upper()
        if sym:
            mc_raw = float(r["market_cap_cr"]) if r["market_cap_cr"] is not None else None
            fund_map[sym] = {
                "mcap": round(mc_raw, 2) if (mc_raw is not None and mc_raw > 0) else None,
                "pe": round(float(r["pe"]), 2) if r["pe"] is not None else None,
                "de": round(float(r["debt_to_equity"]), 2) if r["debt_to_equity"] is not None else None,
            }

    idx_to_syms: Dict[str, List[str]] = defaultdict(list)
    sym_to_idxs: Dict[str, List[str]] = defaultdict(list)
    for r in idx_rows:
        iname = str(r["index_name"] or "").strip()
        sym = str(r["symbol"] or "").strip().upper()
        if iname and sym:
            idx_to_syms[iname].append(sym)
            sym_to_idxs[sym].append(iname)

    sector_sub_counts: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
    sector_counts: Dict[str, int] = defaultdict(int)
    symbol_meta: Dict[str, Dict[str, Any]] = {}

    matched_pdf = 0
    classified_matched = 0
    for r in csm_rows:
        sym = str(r["symbol"] or "").strip().upper()
        sec = str(r["custom_sector"] or "Unclassified")
        sub = str(r["custom_subsector"] or sec)
        mtype = str(r["match_type"] or "")
        if not mtype.startswith("fallback"):
            matched_pdf += 1
            if not _is_unclassified_sector(sec):
                classified_matched += 1
        sector_counts[sec] += 1
        sector_sub_counts[sec][sub] += 1

        f = fund_map.get(sym, {})
        symbol_meta[sym] = {
            "cs": sec,
            "css": sub,
            "mcap": f.get("mcap"),
            "pe": f.get("pe"),
            "de": f.get("de"),
            "idx": sym_to_idxs.get(sym, []),
        }

    # Order sectors per PDF order, then alphabetical for any extras
    order_rank = {name: i for i, name in enumerate(DEFAULT_SECTOR_ORDER)}
    ordered_sector_names = sorted(
        sector_counts.keys(),
        key=lambda s: (order_rank.get(s, 999), s.lower()),
    )

    sectors_out: List[Dict[str, Any]] = []
    for sec in ordered_sector_names:
        subs = sorted(
            [
                {"name": sub_name, "count": cnt}
                for sub_name, cnt in sector_sub_counts[sec].items()
            ],
            key=lambda x: (-x["count"], x["name"].lower()),
        )
        sectors_out.append(
            {
                "name": sec,
                "count": sector_counts[sec],
                "is_unclassified": _is_unclassified_sector(sec),
                "subsectors": subs,
            }
        )

    # Order indices sensibly (broad benchmarks first, then alphabetical)
    idx_priority = [
        "NIFTY 50",
        "NIFTY NEXT 50",
        "NIFTY 100",
        "NIFTY 200",
        "NIFTY 500",
        "NIFTY MIDCAP 150",
        "NIFTY SMALLCAP 250",
        "NIFTY MICROCAP 250",
    ]
    idx_rank = {n.upper(): i for i, n in enumerate(idx_priority)}
    indices_out = sorted(
        [
            {"name": k, "count": len(set(v))}
            for k, v in idx_to_syms.items()
        ],
        key=lambda x: (idx_rank.get(x["name"].upper(), 999), x["name"].lower()),
    )

    pe_pop = sum(1 for v in fund_map.values() if v.get("pe") is not None and 0 < v["pe"] < 1000)
    de_pop = sum(1 for v in fund_map.values() if v.get("de") is not None)
    mcap_pop = sum(1 for v in fund_map.values() if v.get("mcap") is not None and v["mcap"] > 0)

    payload = {
        "sectors": sectors_out,
        "indices": indices_out,
        "symbol_meta": symbol_meta,
        "stats": {
            "total_symbols": len(symbol_meta),
            "matched_from_pdf": matched_pdf,
            "classified_matched": classified_matched,
            "sectors_count": sum(1 for s in sectors_out if not s["is_unclassified"]),
            "total_sector_buckets": len(sectors_out),
            "subsectors_count": sum(len(s["subsectors"]) for s in sectors_out if not s["is_unclassified"]),
            "mcap_populated": mcap_pop,
            "pe_populated": pe_pop,
            "de_populated": de_pop,
        },
        "sync_status": get_fundamentals_sync_status(),
    }
    _TAXONOMY_CACHE = payload
    return payload


def _safe_median(values: List[float]) -> Optional[float]:
    if not values:
        return None
    try:
        return round(float(statistics.median(values)), 2)
    except Exception:
        return None


_HISTORIES_MEMO: Tuple[Optional[str], Dict[str, Tuple[List[str], np.ndarray]]] = (None, {})


def _load_daily_close_histories() -> Tuple[Dict[str, Tuple[List[str], np.ndarray]], Optional[str]]:
    """
    Loads trailing ~280 trading days of split/bonus-adjusted daily closes from market_cache.db
    for all symbols in one fast SQL scan, memoized by max_date.
    """
    global _HISTORIES_MEMO
    cache_db = app_paths.get_data_path("market_cache.db")
    if not cache_db.exists():
        return {}, None

    conn = sqlite3.connect(str(cache_db), timeout=30.0)
    try:
        max_date_row = conn.execute("SELECT MAX(bar_date) FROM daily_bars").fetchone()
        max_date = str(max_date_row[0]) if max_date_row and max_date_row[0] else None
        if not max_date:
            return {}, None

        memo_date, memo_hist = _HISTORIES_MEMO
        if memo_date == max_date and memo_hist:
            return memo_hist, max_date

        # Fetch ~420 calendar days (~285 trading days) so 1Y (~252 bars) & 200D SMA are exact
        rows = conn.execute(
            """
            SELECT symbol, bar_date, close
            FROM daily_bars
            WHERE bar_date >= date(?, '-420 days') AND close IS NOT NULL AND close > 0
            ORDER BY symbol, bar_date ASC
            """,
            (max_date,),
        ).fetchall()
    finally:
        conn.close()

    by_sym_dates: Dict[str, List[str]] = defaultdict(list)
    by_sym_closes: Dict[str, List[float]] = defaultdict(list)
    for sym, dt, cl in rows:
        clean_sym = str(sym or "").replace(".NS", "").replace(".BO", "").strip().upper()
        if not clean_sym:
            continue
        by_sym_dates[clean_sym].append(str(dt))
        by_sym_closes[clean_sym].append(float(cl))

    out: Dict[str, Tuple[List[str], np.ndarray]] = {}
    for sym, cl_list in by_sym_closes.items():
        if len(cl_list) >= 2:
            out[sym] = (by_sym_dates[sym], np.array(cl_list, dtype=np.float64))
    _HISTORIES_MEMO = (max_date, out)
    return out, max_date


def _compute_return(closes: np.ndarray, lookback: int) -> Optional[float]:
    n = len(closes)
    if n <= lookback:
        return None
    prev = float(closes[-(lookback + 1)])
    curr = float(closes[-1])
    if prev <= 0 or not math.isfinite(prev) or not math.isfinite(curr):
        return None
    return round(((curr - prev) / prev) * 100.0, 2)


def _get_tracker_disk_cache_path(weighting: str) -> Path:
    w_key = "mcap" if str(weighting).lower() == "mcap" else "equal"
    return app_paths.get_data_path(f"closing_custom_sector_tracker_{w_key}.json")


def _get_constituents_disk_cache_path() -> Path:
    return app_paths.get_data_path("closing_custom_sector_constituents.json")


def _get_tracker_freshness_signature() -> Tuple[Optional[str], int, int, int]:
    """Returns (max_bar_date, pe_count, mcap_count, qr_count) in <5ms to validate disk tracker snapshots."""
    max_date: Optional[str] = None
    pe_count = 0
    mcap_count = 0
    qr_count = 0
    try:
        cache_db = app_paths.get_data_path("market_cache.db")
        if cache_db.exists():
            conn = sqlite3.connect(str(cache_db), timeout=5.0)
            try:
                row = conn.execute("SELECT MAX(bar_date) FROM daily_bars").fetchone()
                if row and row[0]:
                    max_date = str(row[0])
            finally:
                conn.close()
    except Exception:
        pass
    try:
        with db.get_db_connection() as conn:
            pe_count = int(
                conn.execute("SELECT COUNT(*) FROM fundamentals WHERE pe IS NOT NULL AND pe > 0 AND pe < 1000").fetchone()[0]
            )
            mcap_count = int(
                conn.execute("SELECT COUNT(*) FROM fundamentals WHERE market_cap_cr IS NOT NULL AND market_cap_cr > 0").fetchone()[0]
            )
            qr_count = int(
                conn.execute("SELECT COUNT(*) FROM quarterly_results").fetchone()[0]
            )
    except Exception:
        pass
    return max_date, pe_count, mcap_count, qr_count


def _try_load_tracker_from_disk(w_key: str) -> Optional[Dict[str, Any]]:
    """Loads persisted tracker JSON if its market_cache max_date, schema, and fundamentals counts match DB."""
    p = _get_tracker_disk_cache_path(w_key)
    if not p.exists():
        return None
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not data.get("sectors"):
            return None
        cur_date, cur_pe, cur_mc, cur_qr = _get_tracker_freshness_signature()
        sig = data.get("_cache_sig") or {}
        if sig.get("tracker_schema_version") != TRACKER_SCHEMA_VERSION:
            return None
        if cur_date and sig.get("max_date") != cur_date:
            return None
        if sig.get("pe_count") != cur_pe or sig.get("mcap_count") != cur_mc or sig.get("qr_count") != cur_qr:
            return None
        data["sync_status"] = get_fundamentals_sync_status()
        return data
    except Exception as exc:
        logger.debug(f"Tracker disk snapshot ignored ({w_key}): {exc}")
        return None


def _save_tracker_to_disk(w_key: str, payload: Dict[str, Any], max_date: Optional[str]) -> None:
    try:
        _, cur_pe, cur_mc, cur_qr = _get_tracker_freshness_signature()
        to_save = dict(payload)
        to_save["_cache_sig"] = {
            "schema_version": PARSED_SCHEMA_VERSION,
            "tracker_schema_version": TRACKER_SCHEMA_VERSION,
            "max_date": max_date,
            "pe_count": cur_pe,
            "mcap_count": cur_mc,
            "qr_count": cur_qr,
        }
        p = _get_tracker_disk_cache_path(w_key)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(to_save, f)
        os.replace(tmp, p)
    except Exception as exc:
        logger.debug(f"Could not persist tracker disk snapshot ({w_key}): {exc}")


def _save_constituents_to_disk(cmap: Dict[str, List[Dict[str, Any]]], max_date: Optional[str]) -> None:
    try:
        _, cur_pe, cur_mc, cur_qr = _get_tracker_freshness_signature()
        p = _get_constituents_disk_cache_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "_cache_sig": {
                        "schema_version": PARSED_SCHEMA_VERSION,
                        "tracker_schema_version": TRACKER_SCHEMA_VERSION,
                        "max_date": max_date,
                        "pe_count": cur_pe,
                        "mcap_count": cur_mc,
                        "qr_count": cur_qr,
                    },
                    "cmap": cmap,
                },
                f,
            )
        os.replace(tmp, p)
    except Exception as exc:
        logger.debug(f"Could not persist constituents disk snapshot: {exc}")


def _try_load_constituents_from_disk() -> Optional[Dict[str, List[Dict[str, Any]]]]:
    p = _get_constituents_disk_cache_path()
    if not p.exists():
        return None
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("cmap"), dict):
            return None
        cur_date, cur_pe, cur_mc, cur_qr = _get_tracker_freshness_signature()
        sig = data.get("_cache_sig") or {}
        if sig.get("tracker_schema_version") != TRACKER_SCHEMA_VERSION:
            return None
        if cur_date and sig.get("max_date") != cur_date:
            return None
        if sig.get("pe_count") != cur_pe or sig.get("mcap_count") != cur_mc or sig.get("qr_count") != cur_qr:
            return None
        return data["cmap"]
    except Exception:
        return None


def _precompute_norm_series(
    histories: Dict[str, Tuple[List[str], np.ndarray]],
    anchor_dates: List[str],
) -> Dict[str, Tuple[int, np.ndarray]]:
    """Precomputes forward-filled normalized (base=100) 60-day arrays once per symbol."""
    out: Dict[str, Tuple[int, np.ndarray]] = {}
    if not anchor_dates or len(anchor_dates) < 5:
        return out
    n_pts = len(anchor_dates)
    date_idx = {d: i for i, d in enumerate(anchor_dates)}
    half_pts = n_pts // 2

    for sym, (dates, closes) in histories.items():
        arr = np.full(n_pts, np.nan, dtype=np.float64)
        for dt, cl in zip(dates[-90:], closes[-90:]):
            idx_pos = date_idx.get(dt)
            if idx_pos is not None:
                arr[idx_pos] = cl
        valid_mask = ~np.isnan(arr)
        if not valid_mask.any():
            continue
        first_idx = int(np.argmax(valid_mask))
        if first_idx > half_pts:
            continue
        base_val = float(arr[first_idx])
        if base_val <= 0:
            continue
        last_v = base_val
        for j in range(first_idx, n_pts):
            v = arr[j]
            if np.isnan(v):
                arr[j] = last_v
            else:
                last_v = float(v)
        norm_series = (arr[first_idx:] / base_val) * 100.0
        if np.nanmax(norm_series) > 600.0 or np.nanmin(norm_series) < 10.0:
            continue
        out[sym] = (first_idx, norm_series)
    return out


def _compute_group_metrics(
    members: List[Dict[str, Any]],
    norm_series_map: Dict[str, Tuple[int, np.ndarray]],
    n_anchor_pts: int,
    weighting: str = "equal",
    is_bfsi: bool = False,
) -> Dict[str, Any]:
    """
    Computes Equal-Weighted (default) or MCap-Weighted 10W/20W/40W composite returns,
    40W trend breadth, 60-day sparkline, and guarded fundamental & result medians
    (Sales YoY, PAT YoY, OPM %, ROE %, ROCE %, P/E, D/E).
    """
    total_mcap = 0.0
    for m in members:
        if m.get("mcap_cr") is not None and m["mcap_cr"] > 0:
            total_mcap += float(m["mcap_cr"])

    def _agg_return(field: str) -> Optional[float]:
        pairs: List[Tuple[float, float]] = []
        for m in members:
            val = m.get(field)
            if val is None or not math.isfinite(float(val)):
                continue
            val_f = float(val)
            if val_f < -95.0 or val_f > 1500.0:
                continue
            w = float(m.get("mcap_cr") or 0.0) if weighting == "mcap" else 1.0
            if weighting == "mcap" and w <= 0:
                w = 1.0
            pairs.append((val_f, w))
        if not pairs:
            return None
        w_sum = sum(w for _, w in pairs)
        if w_sum <= 0:
            return None
        return round(float(sum(v * w for v, w in pairs) / w_sum), 2)

    ret_10w = _agg_return("ret_10w")
    ret_20w = _agg_return("ret_20w")
    ret_40w = _agg_return("ret_40w")
    ret_1m = _agg_return("ret_1m")

    # Multi-timeframe EMA & 52W Breadth (4W / 10W / 20W / 40W + Early Momentum Spread 4W - 40W)
    def _breadth_pct(field: str) -> Tuple[Optional[float], int]:
        eligible = [m for m in members if m.get(field) is not None]
        if not eligible:
            return None, 0
        above_cnt = sum(1 for m in eligible if m.get(field))
        return round((above_cnt / len(eligible)) * 100.0, 1), above_cnt

    breadth_4w_pct, above_4w_cnt = _breadth_pct("above_4w")
    breadth_10w_pct, above_10w_cnt = _breadth_pct("above_10w")
    breadth_20w_pct, above_20w_cnt = _breadth_pct("above_20w")
    breadth_40w_pct, above_40w_cnt = _breadth_pct("above_40w")
    early_momentum_spread = (
        round(breadth_4w_pct - breadth_40w_pct, 1)
        if (breadth_4w_pct is not None and breadth_40w_pct is not None)
        else None
    )
    pct_near_52w_high, near_52w_high_cnt = _breadth_pct("near_52w_high")
    pct_above_52w_low, above_52w_low_cnt = _breadth_pct("above_52w_low")

    n_total = max(1, len(members))

    def _guarded_stat(vals: List[float], min_abs: int = 2, min_pct: float = 20.0) -> Tuple[Optional[float], int, float]:
        cnt = len(vals)
        cov_pct = round((cnt / n_total) * 100.0, 1)
        if cnt == 0:
            return None, 0, 0.0
        if n_total <= 4:
            return (_safe_median(vals) if cov_pct >= 50.0 else None), cnt, cov_pct
        if cnt >= min_abs and cov_pct >= min_pct:
            return _safe_median(vals), cnt, cov_pct
        return None, cnt, cov_pct

    # Guarded P/E & D/E (strictly accurate representation)
    valid_pes = [
        float(m["pe"])
        for m in members
        if m.get("pe") is not None and 0.0 < float(m["pe"]) < 250.0
    ]
    median_pe, pe_cov_cnt, pe_cov_pct = _guarded_stat(valid_pes, min_abs=3, min_pct=25.0)

    if is_bfsi:
        median_de, de_cov_cnt, de_cov_pct = None, 0, 0.0
    else:
        valid_des = [
            float(m["de"])
            for m in members
            if m.get("de") is not None and 0.0 <= float(m["de"]) <= 15.0
        ]
        median_de, de_cov_cnt, de_cov_pct = _guarded_stat(valid_des, min_abs=3, min_pct=25.0)

    # Quarterly Results & Fundamental Trackers (Sales YoY, PAT YoY, OPM %, ROE %, ROCE %)
    valid_sales = [
        float(m["sales_yoy"])
        for m in members
        if m.get("sales_yoy") is not None and math.isfinite(float(m["sales_yoy"])) and -99.0 <= float(m["sales_yoy"]) <= 2000.0
    ]
    median_sales_yoy, sales_cov_cnt, sales_cov_pct = _guarded_stat(valid_sales, min_abs=2, min_pct=20.0)

    valid_pat = [
        float(m["pat_yoy"])
        for m in members
        if m.get("pat_yoy") is not None and math.isfinite(float(m["pat_yoy"])) and -500.0 <= float(m["pat_yoy"]) <= 3000.0
    ]
    median_pat_yoy, pat_cov_cnt, pat_cov_pct = _guarded_stat(valid_pat, min_abs=2, min_pct=20.0)

    valid_opm = [
        float(m["opm_pct"])
        for m in members
        if m.get("opm_pct") is not None and math.isfinite(float(m["opm_pct"])) and -100.0 <= float(m["opm_pct"]) <= 100.0
    ]
    median_opm, opm_cov_cnt, opm_cov_pct = _guarded_stat(valid_opm, min_abs=2, min_pct=20.0)

    valid_roe = [
        float(m["roe"])
        for m in members
        if m.get("roe") is not None and math.isfinite(float(m["roe"])) and -150.0 <= float(m["roe"]) <= 250.0
    ]
    median_roe, roe_cov_cnt, roe_cov_pct = _guarded_stat(valid_roe, min_abs=2, min_pct=20.0)

    valid_roce = [
        float(m["roce"])
        for m in members
        if m.get("roce") is not None and math.isfinite(float(m["roce"])) and -150.0 <= float(m["roce"]) <= 250.0
    ]
    median_roce, roce_cov_cnt, roce_cov_pct = _guarded_stat(valid_roce, min_abs=2, min_pct=20.0)

    # 60-session composite trend sparkline (base = 100 at anchor_dates[0])
    sparkline: List[float] = []
    if n_anchor_pts >= 5 and norm_series_map:
        sum_norm = np.zeros(n_anchor_pts, dtype=np.float64)
        sum_w = np.zeros(n_anchor_pts, dtype=np.float64)

        for m in members:
            entry = norm_series_map.get(m["symbol"])
            if not entry:
                continue
            first_idx, norm_series = entry
            w = float(m.get("mcap_cr") or 0.0) if weighting == "mcap" else 1.0
            if weighting == "mcap" and w <= 0:
                w = 1.0
            sum_norm[first_idx:] += norm_series * w
            sum_w[first_idx:] += w

        valid_pts = sum_w > 0
        if valid_pts.any():
            composite = np.where(valid_pts, sum_norm / np.maximum(sum_w, 1e-9), np.nan)
            vals = [float(v) for v in composite if not np.isnan(v)]
            if len(vals) >= 2 and vals[0] > 0:
                rebased = [round((v / vals[0]) * 100.0, 2) for v in vals]
                if len(rebased) > 36:
                    idxs = np.linspace(0, len(rebased) - 1, 36, dtype=int)
                    sparkline = [rebased[i] for i in idxs]
                else:
                    sparkline = rebased

    mcap_pop_grp = sum(1 for m in members if m.get("mcap_cr") is not None and m["mcap_cr"] > 0)

    return {
        "stock_count": len(members),
        "priced_count": sum(1 for m in members if m.get("cmp") is not None),
        "mcap_coverage_count": mcap_pop_grp,
        "total_mcap_cr": round(total_mcap, 1) if total_mcap > 0 else None,
        "ret_10w": ret_10w,
        "ret_20w": ret_20w,
        "ret_40w": ret_40w,
        "ret_1m": ret_1m,
        "breadth_4w_pct": breadth_4w_pct,
        "above_4w_count": above_4w_cnt,
        "breadth_10w_pct": breadth_10w_pct,
        "above_10w_count": above_10w_cnt,
        "breadth_20w_pct": breadth_20w_pct,
        "above_20w_count": above_20w_cnt,
        "breadth_40w_pct": breadth_40w_pct,
        "above_40w_count": above_40w_cnt,
        "breadth_200_pct": breadth_40w_pct,
        "early_momentum_spread": early_momentum_spread,
        "pct_near_52w_high": pct_near_52w_high,
        "near_52w_high_count": near_52w_high_cnt,
        "pct_above_52w_low": pct_above_52w_low,
        "above_52w_low_count": above_52w_low_cnt,
        "median_sales_yoy": median_sales_yoy,
        "sales_coverage_count": sales_cov_cnt,
        "sales_coverage_pct": sales_cov_pct,
        "median_pat_yoy": median_pat_yoy,
        "pat_coverage_count": pat_cov_cnt,
        "pat_coverage_pct": pat_cov_pct,
        "median_opm": median_opm,
        "opm_coverage_count": opm_cov_cnt,
        "opm_coverage_pct": opm_cov_pct,
        "median_roe": median_roe,
        "roe_coverage_count": roe_cov_cnt,
        "roe_coverage_pct": roe_cov_pct,
        "median_roce": median_roce,
        "roce_coverage_count": roce_cov_cnt,
        "roce_coverage_pct": roce_cov_pct,
        "median_pe": median_pe,
        "pe_coverage_count": pe_cov_cnt,
        "pe_coverage_pct": pe_cov_pct,
        "median_de": median_de,
        "de_coverage_count": de_cov_cnt,
        "de_coverage_pct": de_cov_pct,
        "is_bfsi": is_bfsi,
        "sparkline": sparkline,
    }


def _safe_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except Exception:
        return None


def compute_sector_tracker(weighting: str = "equal", force_refresh: bool = False) -> Dict[str, Any]:
    """
    Computes the Custom Sector Tracker across all 35+ Custom Sectors and 188+ Sub-Sectors,
    combining Equal-Weighted (default) or MCap-Weighted 10W/20W/40W price momentum & trend
    levels with authentic Quarterly Results (Sales YoY, PAT YoY, OPM) & ROE/ROCE/PE/DE.
    """
    global _CONSTITUENTS_CACHE
    w_key = "mcap" if str(weighting).lower() == "mcap" else "equal"
    now = time.time()

    if not force_refresh and w_key in _TRACKER_CACHE:
        ts, cached_payload = _TRACKER_CACHE[w_key]
        if (now - ts) < _TRACKER_TTL_SECONDS:
            cached_payload["sync_status"] = get_fundamentals_sync_status()
            return cached_payload

    if not force_refresh:
        disk_payload = _try_load_tracker_from_disk(w_key)
        if disk_payload is not None:
            _TRACKER_CACHE[w_key] = (now, disk_payload)
            return disk_payload

    ensure_custom_sector_map()
    histories, as_of_date = _load_daily_close_histories()

    # Build 60-session anchor date calendar from most active benchmark symbols
    anchor_dates: List[str] = []
    for bench_sym in ("RELIANCE", "HDFCBANK", "TCS", "INFY", "ICICIBANK"):
        if bench_sym in histories and len(histories[bench_sym][0]) >= 60:
            anchor_dates = histories[bench_sym][0][-60:]
            break
    if not anchor_dates and histories:
        longest = max(histories.values(), key=lambda x: len(x[0]))
        anchor_dates = longest[0][-60:]

    norm_series_map = _precompute_norm_series(histories, anchor_dates)
    n_anchor_pts = len(anchor_dates)

    with db.get_db_connection() as conn:
        rows = conn.execute(
            """
            SELECT
                c.symbol,
                c.custom_sector,
                c.custom_subsector,
                c.match_type,
                s.company_name,
                s.segment,
                f.market_cap_cr,
                f.pe,
                f.pb,
                f.debt_to_equity,
                f.roe,
                f.roce,
                f.sales_growth_yoy,
                f.profit_growth_yoy,
                f.rev_yoy_pct,
                f.pat_yoy_pct,
                f.opm_pct
            FROM custom_sector_map c
            JOIN symbols s ON s.symbol = c.symbol
            LEFT JOIN fundamentals f ON f.symbol = c.symbol
            """
        ).fetchall()
        idx_rows = conn.execute("SELECT symbol, index_name FROM index_constituents").fetchall()
        qr_rows = conn.execute(
            """
            SELECT
                UPPER(symbol) AS sym,
                COALESCE(quarter_label, quarter) AS qtr,
                revenue_yoy_pct,
                revenue_qoq_pct,
                pat_yoy_pct,
                pat_qoq_pct,
                opm_pct,
                roe,
                roce,
                pe,
                debt_to_equity,
                study_score
            FROM quarterly_results
            ORDER BY COALESCE(filing_date_iso, '') DESC, id DESC
            """
        ).fetchall()

    sym_indices: Dict[str, List[str]] = defaultdict(list)
    for ir in idx_rows:
        sym_indices[str(ir["symbol"]).upper()].append(str(ir["index_name"]))

    qr_latest: Dict[str, Dict[str, Any]] = {}
    for q in qr_rows:
        qsym = str(q["sym"] or "").replace(".NS", "").replace(".BO", "").strip().upper()
        if not qsym or qsym in qr_latest:
            continue
        qr_latest[qsym] = {
            "qtr": str(q["qtr"] or ""),
            "sales_yoy": _safe_float(q["revenue_yoy_pct"]),
            "sales_qoq": _safe_float(q["revenue_qoq_pct"]),
            "pat_yoy": _safe_float(q["pat_yoy_pct"]),
            "pat_qoq": _safe_float(q["pat_qoq_pct"]),
            "opm_pct": _safe_float(q["opm_pct"]),
            "roe": _safe_float(q["roe"]),
            "roce": _safe_float(q["roce"]),
            "pe": _safe_float(q["pe"]),
            "de": _safe_float(q["debt_to_equity"]),
            "study_score": _safe_float(q["study_score"]),
        }

    # Build enriched constituent objects grouped by sector and subsector
    sector_members: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    subsector_members: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)

    for r in rows:
        sym = str(r["symbol"]).upper()
        sec = str(r["custom_sector"] or "Unclassified")
        sub = str(r["custom_subsector"] or sec)
        h = histories.get(sym)
        cmp_val = None
        ret_1m = ret_10w = ret_20w = ret_40w = None
        ma_10w = ma_20w = ma_40w = None
        above_4w = above_10w = above_20w = above_40w = None
        near_52w_high = above_52w_low = None
        stock_spark: List[float] = []

        if h:
            _, closes = h
            cmp_val = round(float(closes[-1]), 2)
            ret_1m = _compute_return(closes, 21)
            ret_10w = _compute_return(closes, 50)
            ret_20w = _compute_return(closes, 100)
            ret_40w = _compute_return(closes, 200)
            n_cl = len(closes)
            if n_cl >= 20:
                ma_4w_raw = float(np.mean(closes[-20:]))
                above_4w = bool(closes[-1] > ma_4w_raw)
            if n_cl >= 50:
                ma_10w_raw = float(np.mean(closes[-50:]))
                ma_10w = round(ma_10w_raw, 2)
                above_10w = bool(closes[-1] > ma_10w_raw)
            if n_cl >= 100:
                ma_20w_raw = float(np.mean(closes[-100:]))
                ma_20w = round(ma_20w_raw, 2)
                above_20w = bool(closes[-1] > ma_20w_raw)
            if n_cl >= 200:
                ma_40w_raw = float(np.mean(closes[-200:]))
                ma_40w = round(ma_40w_raw, 2)
                above_40w = bool(closes[-1] > ma_40w_raw)
            if n_cl >= 120:
                win52 = closes[-min(252, n_cl):]
                hi52 = float(np.max(win52))
                lo52 = float(np.min(win52))
                if hi52 > 0:
                    near_52w_high = bool(closes[-1] >= hi52 * 0.95)
                if lo52 > 0:
                    above_52w_low = bool(closes[-1] >= lo52 * 1.20)
            tail = closes[-60:]
            if len(tail) >= 4 and tail[0] > 0:
                if len(tail) > 24:
                    idxs = np.linspace(0, len(tail) - 1, 24, dtype=int)
                    tail = tail[idxs]
                stock_spark = [round(float(v), 2) for v in tail]

        qinfo = qr_latest.get(sym, {})
        sales_yoy = qinfo.get("sales_yoy")
        if sales_yoy is None:
            sales_yoy = _safe_float(r["rev_yoy_pct"]) or _safe_float(r["sales_growth_yoy"])
        pat_yoy = qinfo.get("pat_yoy")
        if pat_yoy is None:
            pat_yoy = _safe_float(r["pat_yoy_pct"]) or _safe_float(r["profit_growth_yoy"])
        opm_pct = qinfo.get("opm_pct")
        if opm_pct is None:
            opm_pct = _safe_float(r["opm_pct"])
        roe_val = _safe_float(r["roe"])
        if roe_val is None:
            roe_val = qinfo.get("roe")
        roce_val = _safe_float(r["roce"])
        if roce_val is None:
            roce_val = qinfo.get("roce")
        pe_val = _safe_float(r["pe"])
        if pe_val is None:
            pe_val = qinfo.get("pe")
        de_val = _safe_float(r["debt_to_equity"])
        if de_val is None:
            de_val = qinfo.get("de")

        mc_val = _safe_float(r["market_cap_cr"])

        item = {
            "symbol": sym,
            "company_name": str(r["company_name"] or sym),
            "segment": str(r["segment"] or "MAINBOARD"),
            "custom_sector": sec,
            "custom_subsector": sub,
            "cmp": cmp_val,
            "ret_10w": ret_10w,
            "ret_20w": ret_20w,
            "ret_40w": ret_40w,
            "ret_1m": ret_1m,
            "ma_10w": ma_10w,
            "ma_20w": ma_20w,
            "ma_40w": ma_40w,
            "above_4w": above_4w,
            "above_10w": above_10w,
            "above_20w": above_20w,
            "above_40w": above_40w,
            "above_200d": above_40w,
            "near_52w_high": near_52w_high,
            "above_52w_low": above_52w_low,
            "mcap_cr": round(mc_val, 2) if (mc_val is not None and mc_val > 0) else None,
            "pe": round(pe_val, 2) if pe_val is not None else None,
            "pb": round(float(r["pb"]), 2) if r["pb"] is not None else None,
            "de": round(de_val, 2) if de_val is not None else None,
            "roe": round(roe_val, 2) if roe_val is not None else None,
            "roce": round(roce_val, 2) if roce_val is not None else None,
            "sales_yoy": round(sales_yoy, 1) if sales_yoy is not None else None,
            "sales_qoq": round(qinfo["sales_qoq"], 1) if qinfo.get("sales_qoq") is not None else None,
            "pat_yoy": round(pat_yoy, 1) if pat_yoy is not None else None,
            "pat_qoq": round(qinfo["pat_qoq"], 1) if qinfo.get("pat_qoq") is not None else None,
            "opm_pct": round(opm_pct, 1) if opm_pct is not None else None,
            "study_score": round(qinfo["study_score"]) if qinfo.get("study_score") is not None else None,
            "latest_quarter": qinfo.get("qtr") or None,
            "indices": sym_indices.get(sym, []),
            "sparkline": stock_spark,
        }
        sector_members[sec].append(item)
        subsector_members[(sec, sub)].append(item)

    # Cache constituents map for instant drill-down API
    _CONSTITUENTS_CACHE = (now, dict(sector_members))

    order_rank = {name: i for i, name in enumerate(DEFAULT_SECTOR_ORDER)}
    ordered_sectors = sorted(
        sector_members.keys(),
        key=lambda s: (order_rank.get(s, 999), s.lower()),
    )

    sectors_list: List[Dict[str, Any]] = []
    for sec in ordered_sectors:
        members = sector_members[sec]
        is_bfsi = sec.strip().upper() == "BFSI"
        sec_metrics = _compute_group_metrics(
            members, norm_series_map, n_anchor_pts, weighting=w_key, is_bfsi=is_bfsi
        )

        sub_keys = sorted(
            [sub for (s, sub) in subsector_members.keys() if s == sec],
            key=lambda sub: (-len(subsector_members[(sec, sub)]), sub.lower()),
        )
        sub_list: List[Dict[str, Any]] = []
        for sub in sub_keys:
            sub_m = subsector_members[(sec, sub)]
            sub_metrics = _compute_group_metrics(
                sub_m, norm_series_map, n_anchor_pts, weighting=w_key, is_bfsi=is_bfsi
            )
            sub_list.append(
                {
                    "name": sub,
                    "sector": sec,
                    **sub_metrics,
                }
            )

        sectors_list.append(
            {
                "name": sec,
                "is_unclassified": _is_unclassified_sector(sec),
                "subsector_count": len(sub_list),
                **sec_metrics,
                "subsectors": sub_list,
            }
        )

    classified_10w = [s for s in sectors_list if not s["is_unclassified"] and s["ret_10w"] is not None]
    classified_40w = [s for s in sectors_list if not s["is_unclassified"] and s["ret_40w"] is not None]
    classified_pat = [s for s in sectors_list if not s["is_unclassified"] and s["median_pat_yoy"] is not None]
    best_10w = max(classified_10w, key=lambda x: x["ret_10w"]) if classified_10w else None
    best_40w = max(classified_40w, key=lambda x: x["ret_40w"]) if classified_40w else None
    best_pat = max(classified_pat, key=lambda x: x["median_pat_yoy"]) if classified_pat else None
    best_breadth = max(
        [s for s in sectors_list if not s["is_unclassified"] and s["breadth_40w_pct"] is not None],
        key=lambda x: x["breadth_40w_pct"],
        default=None,
    )

    all_items = [m for lst in sector_members.values() for m in lst]
    total_tracked = len(all_items)
    total_pe_pop = sum(1 for m in all_items if m["pe"] is not None and 0 < m["pe"] < 1000)
    total_de_pop = sum(1 for m in all_items if m["de"] is not None)
    total_qr_pop = sum(1 for m in all_items if m["sales_yoy"] is not None or m["pat_yoy"] is not None)
    total_roe_pop = sum(1 for m in all_items if m["roe"] is not None or m["roce"] is not None)

    payload = {
        "as_of_date": as_of_date,
        "weighting": w_key,
        "sectors": sectors_list,
        "summary": {
            "classified_sectors": sum(1 for s in sectors_list if not s["is_unclassified"]),
            "total_stocks": total_tracked,
            "pe_populated": total_pe_pop,
            "de_populated": total_de_pop,
            "qr_populated": total_qr_pop,
            "roe_populated": total_roe_pop,
            "top_sector_10w": {"name": best_10w["name"], "ret_10w": best_10w["ret_10w"]} if best_10w else None,
            "top_sector_40w": {"name": best_40w["name"], "ret_40w": best_40w["ret_40w"]} if best_40w else None,
            "top_sector_pat_yoy": {"name": best_pat["name"], "median_pat_yoy": best_pat["median_pat_yoy"]} if best_pat else None,
            "strongest_breadth_40w": {
                "name": best_breadth["name"],
                "breadth_40w_pct": best_breadth["breadth_40w_pct"],
            }
            if best_breadth
            else None,
        },
        "sync_status": get_fundamentals_sync_status(),
    }

    _TRACKER_CACHE[w_key] = (now, payload)
    _save_tracker_to_disk(w_key, payload, as_of_date)
    _save_constituents_to_disk(dict(sector_members), as_of_date)
    return payload


def get_sector_constituents(sector_name: str, subsector_name: Optional[str] = None) -> Dict[str, Any]:
    """Returns all constituents for a Custom Sector (optionally filtered to a Sub-Sector) with stock sparklines."""
    global _CONSTITUENTS_CACHE
    ts, cmap = _CONSTITUENTS_CACHE
    if not cmap or (time.time() - ts) > _TRACKER_TTL_SECONDS:
        disk_cmap = _try_load_constituents_from_disk()
        if disk_cmap:
            cmap = disk_cmap
            _CONSTITUENTS_CACHE = (time.time(), cmap)
        else:
            compute_sector_tracker(weighting="equal", force_refresh=True)
            _, cmap = _CONSTITUENTS_CACHE

    members = cmap.get(sector_name, [])
    if subsector_name and subsector_name != "ALL":
        members = [m for m in members if m.get("custom_subsector") == subsector_name]

    # Sort by market cap descending by default
    sorted_members = sorted(
        members,
        key=lambda x: (x.get("mcap_cr") is not None, x.get("mcap_cr") or 0.0),
        reverse=True,
    )
    return {
        "sector": sector_name,
        "subsector": subsector_name or "ALL",
        "is_bfsi": sector_name.strip().upper() == "BFSI",
        "count": len(sorted_members),
        "constituents": sorted_members,
    }


def get_fundamentals_sync_status() -> Dict[str, Any]:
    with _FUND_SYNC_LOCK:
        st = dict(_FUND_SYNC_STATE)
    try:
        with db.get_db_connection() as conn:
            total = conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0]
            pe_cnt = conn.execute(
                "SELECT COUNT(*) FROM fundamentals WHERE pe IS NOT NULL AND pe > 0 AND pe < 1000"
            ).fetchone()[0]
            de_cnt = conn.execute(
                "SELECT COUNT(*) FROM fundamentals WHERE debt_to_equity IS NOT NULL"
            ).fetchone()[0]
            mcap_cnt = conn.execute(
                "SELECT COUNT(*) FROM fundamentals WHERE market_cap_cr IS NOT NULL AND market_cap_cr > 0"
            ).fetchone()[0]
        st.update(
            {
                "total_symbols": total,
                "pe_populated": pe_cnt,
                "de_populated": de_cnt,
                "mcap_populated": mcap_cnt,
                "pe_coverage_pct": round((pe_cnt / max(1, total)) * 100.0, 1),
                "de_coverage_pct": round((de_cnt / max(1, total)) * 100.0, 1),
            }
        )
    except Exception:
        pass
    return st


def _fetch_single_stock_fundamentals(sym: str) -> Optional[Dict[str, Any]]:
    """Fetches authentic fresh fundamentals (MCap, P/E, P/B, D/E, ROE) from yfinance .info."""
    try:
        import yfinance as yf

        t = yf.Ticker(f"{sym}.NS")
        info = t.info or {}
        if not info or len(info) < 4:
            return None

        mcap_raw = info.get("marketCap")
        mcap_cr = round(float(mcap_raw) / 1e7, 2) if mcap_raw and float(mcap_raw) > 0 else None

        pe_raw = info.get("trailingPE")
        pe_val = None
        if pe_raw is not None:
            try:
                pf = float(pe_raw)
                if math.isfinite(pf) and 0.1 <= pf <= 1000.0:
                    pe_val = round(pf, 2)
            except Exception:
                pass

        pb_raw = info.get("priceToBook")
        pb_val = None
        if pb_raw is not None:
            try:
                pbf = float(pb_raw)
                if math.isfinite(pbf) and -50.0 <= pbf <= 500.0:
                    pb_val = round(pbf, 2)
            except Exception:
                pass

        de_raw = info.get("debtToEquity")
        de_val = None
        if de_raw is not None:
            try:
                def_f = float(de_raw)
                if math.isfinite(def_f) and def_f >= 0:
                    # yfinance reports debtToEquity in percentage points (e.g. 44.2 -> 0.44x)
                    de_ratio = def_f / 100.0 if def_f > 5.0 else (def_f / 100.0 if def_f > 0 else 0.0)
                    # Note: yfinance ALWAYS returns debtToEquity in % (e.g. 15.2 means 0.152x, 0.5 means 0.005x)
                    de_ratio = def_f / 100.0
                    if 0.0 <= de_ratio <= 50.0:
                        de_val = round(de_ratio, 2)
            except Exception:
                pass

        roe_raw = info.get("returnOnEquity")
        roe_val = None
        if roe_raw is not None:
            try:
                rf = float(roe_raw) * 100.0
                if math.isfinite(rf) and -200.0 <= rf <= 300.0:
                    roe_val = round(rf, 2)
            except Exception:
                pass

        if mcap_cr is None and pe_val is None and de_val is None and pb_val is None and roe_val is None:
            return None

        return {
            "symbol": sym,
            "market_cap_cr": mcap_cr,
            "pe": pe_val,
            "pb": pb_val,
            "debt_to_equity": de_val,
            "roe": roe_val,
        }
    except Exception:
        return None


def _run_fundamentals_sync_worker(batch_limit: int = 400) -> None:
    global _TAXONOMY_CACHE
    try:
        ensure_custom_sector_map()
        with db.get_db_connection() as conn:
            # Prioritize classified stocks with largest market cap that are missing PE or D/E
            rows = conn.execute(
                """
                SELECT c.symbol, COALESCE(f.market_cap_cr, 0) AS mc
                FROM custom_sector_map c
                LEFT JOIN fundamentals f ON f.symbol = c.symbol
                WHERE (f.pe IS NULL OR f.debt_to_equity IS NULL OR f.market_cap_cr IS NULL OR f.market_cap_cr <= 0)
                  AND c.custom_sector NOT LIKE 'Not Classified%'
                  AND c.custom_sector != 'Unclassified'
                ORDER BY mc DESC, c.symbol ASC
                LIMIT ?
                """,
                (batch_limit,),
            ).fetchall()
        targets = [str(r["symbol"]).upper() for r in rows]

        with _FUND_SYNC_LOCK:
            _FUND_SYNC_STATE.update(
                {
                    "running": True,
                    "started_at": datetime.utcnow().isoformat(),
                    "finished_at": None,
                    "total_target": len(targets),
                    "processed": 0,
                    "updated": 0,
                    "failed": 0,
                    "last_error": None,
                }
            )

        if not targets:
            with _FUND_SYNC_LOCK:
                _FUND_SYNC_STATE["running"] = False
                _FUND_SYNC_STATE["finished_at"] = datetime.utcnow().isoformat()
            return

        pending_writes: List[Dict[str, Any]] = []
        today_str = datetime.utcnow().strftime("%Y-%m-%d")

        def _flush_writes(batch: List[Dict[str, Any]]) -> None:
            global _TAXONOMY_CACHE
            if not batch:
                return
            now_iso = datetime.utcnow().isoformat()
            with db.get_db_connection() as conn:
                for item in batch:
                    conn.execute(
                        """
                        INSERT INTO fundamentals (symbol, market_cap_cr, pe, pb, roe, debt_to_equity, source, as_of, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, 'yfinance_fresh', ?, ?)
                        ON CONFLICT(symbol) DO UPDATE SET
                            market_cap_cr = COALESCE(excluded.market_cap_cr, fundamentals.market_cap_cr),
                            pe = COALESCE(excluded.pe, fundamentals.pe),
                            pb = COALESCE(excluded.pb, fundamentals.pb),
                            roe = COALESCE(excluded.roe, fundamentals.roe),
                            debt_to_equity = COALESCE(excluded.debt_to_equity, fundamentals.debt_to_equity),
                            as_of = excluded.as_of,
                            updated_at = excluded.updated_at
                        """,
                        (
                            item["symbol"],
                            item["market_cap_cr"],
                            item["pe"],
                            item["pb"],
                            item["roe"],
                            item["debt_to_equity"],
                            today_str,
                            now_iso,
                        ),
                    )
                conn.commit()
            _TAXONOMY_CACHE = None
            _TRACKER_CACHE.clear()

        with ThreadPoolExecutor(max_workers=6) as ex:
            fut_map = {ex.submit(_fetch_single_stock_fundamentals, sym): sym for sym in targets}
            for fut in as_completed(fut_map):
                res = None
                try:
                    res = fut.result()
                except Exception:
                    res = None
                with _FUND_SYNC_LOCK:
                    _FUND_SYNC_STATE["processed"] += 1
                    if res:
                        _FUND_SYNC_STATE["updated"] += 1
                        pending_writes.append(res)
                    else:
                        _FUND_SYNC_STATE["failed"] += 1
                if len(pending_writes) >= 25:
                    _flush_writes(pending_writes)
                    pending_writes.clear()

        if pending_writes:
            _flush_writes(pending_writes)
            pending_writes.clear()

    except Exception as exc:
        logger.warning(f"Fresh fundamentals sync worker error: {exc}")
        with _FUND_SYNC_LOCK:
            _FUND_SYNC_STATE["last_error"] = str(exc)
    finally:
        with _FUND_SYNC_LOCK:
            _FUND_SYNC_STATE["running"] = False
            _FUND_SYNC_STATE["finished_at"] = datetime.utcnow().isoformat()


def start_fundamentals_sync(batch_limit: int = 400) -> Dict[str, Any]:
    """Starts a non-blocking fresh fundamentals enrichment run if not already running."""
    with _FUND_SYNC_LOCK:
        if _FUND_SYNC_STATE["running"]:
            return {"started": False, "message": "Fundamentals sync already in progress", "status": get_fundamentals_sync_status()}
        _FUND_SYNC_STATE["running"] = True

    t = threading.Thread(
        target=_run_fundamentals_sync_worker,
        args=(batch_limit,),
        name="fresh-fundamentals-sync",
        daemon=True,
    )
    t.start()
    return {"started": True, "message": f"Started fresh fundamentals sync (up to {batch_limit} stocks)", "status": get_fundamentals_sync_status()}


def get_cached_sector_tracker_leaders(top_n: int = 4) -> Dict[str, Any]:
    """
    Strictly non-blocking cache reader returning top Custom Sectors by 10W price momentum,
    PAT YoY, and 40W EMA breadth for the Market Overview Terminal Pulse strip.
    """
    payload = None
    if "equal" in _TRACKER_CACHE:
        payload = _TRACKER_CACHE["equal"][1]
    if not payload:
        payload = _try_load_tracker_from_disk("equal")
        if payload:
            _TRACKER_CACHE["equal"] = (time.time(), payload)
    if not payload:
        return {"available": False, "top_momentum": [], "top_earnings": []}

    classified = [s for s in (payload.get("sectors") or []) if not s.get("is_unclassified")]
    top_mom = sorted(
        [s for s in classified if s.get("ret_10w") is not None],
        key=lambda x: float(x.get("ret_10w") or -999.0),
        reverse=True,
    )[:top_n]
    top_pat = sorted(
        [s for s in classified if s.get("median_pat_yoy") is not None],
        key=lambda x: float(x.get("median_pat_yoy") or -999.0),
        reverse=True,
    )[:top_n]

    def _compact(s: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "name": s.get("name"),
            "stock_count": s.get("stock_count"),
            "ret_10w": s.get("ret_10w"),
            "ret_40w": s.get("ret_40w"),
            "breadth_40w_pct": s.get("breadth_40w_pct"),
            "median_sales_yoy": s.get("median_sales_yoy"),
            "median_pat_yoy": s.get("median_pat_yoy"),
        }

    return {
        "available": True,
        "as_of_date": payload.get("as_of_date"),
        "classified_sectors": (payload.get("summary") or {}).get("classified_sectors"),
        "top_momentum": [_compact(s) for s in top_mom],
        "top_earnings": [_compact(s) for s in top_pat],
    }

