"""Generic global market-data primitives, deterministic dataset aggregation, and declarative Plotly builder."""

from __future__ import annotations

import asyncio
import calendar
import html as html_lib
import json
import math
import re
import statistics
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import httpx

from src.tools.dataset_store import SignedDatasetStore

import sqlite3
import time
from contextlib import closing

from src.config import settings as default_settings


VALID_SYMBOL_RE = re.compile(r"^[A-Z0-9^.=_-]{1,20}$")
CURRENCY_SYMBOLS = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥"}
TEMPORAL_X_COLS = frozenset({"period", "date", "period_end", "fiscal_quarter"})
NON_MONETARY_Y_COLS = frozenset({"row_count", "volume", "point_count"})

PALETTE = (
    "#38bdf8",
    "#10b981",
    "#f59e0b",
    "#a78bfa",
    "#fb7185",
    "#2dd4bf",
    "#60a5fa",
    "#facc15",
    "#f472b6",
    "#34d399",
    "#c084fc",
    "#fb923c",
)

REVENUE_ROWS = (
    "Total Revenue",
    "Operating Revenue",
    "Total Operating Income As Reported",
    "Interest Income",
)
NET_INCOME_ROWS = (
    "Net Income",
    "Net Income Common Stockholders",
    "Net Income Continuous Operations",
    "Net Income From Continuing Operation Net Minority Interest",
)
EBITDA_ROWS = ("EBITDA", "Normalized EBITDA")
OPERATING_INCOME_ROWS = ("Operating Income", "EBIT", "Total Operating Income As Reported")
TOTAL_DEBT_ROWS = (
    "Total Debt",
    "Long Term Debt And Capital Lease Obligation",
    "Long Term Debt",
)
CASH_ROWS = (
    "Cash And Cash Equivalents",
    "Cash Cash Equivalents And Short Term Investments",
    "Cash Financial",
)
FCF_ROWS = ("Free Cash Flow",)
OCF_ROWS = ("Operating Cash Flow", "Cash Flow From Continuing Operating Activities")
CAPEX_ROWS = ("Capital Expenditure",)

EXCHANGE_ALIAS_MAP = {
    "NSE": "NSI",
    "NSI": "NSI",
    "BSE": "BSE",
    "BOM": "BSE",
    "NASDAQ": "NMS",
    "NMS": "NMS",
    "NYSE": "NYQ",
    "NYQ": "NYQ",
    "LSE": "LSE",
}

MARKET_CACHE_SCHEMA = """
CREATE TABLE IF NOT EXISTS market_data_cache (
    cache_key TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
"""


class MarketDataSQLiteCache:
    """TTL-bounded SQLite cache protecting live market queries from Yahoo Finance latency & 429s."""

    def __init__(self, db_path: Path, ttl_seconds: int = 900) -> None:
        self.db_path = db_path
        self.ttl_seconds = ttl_seconds
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.db_path, timeout=5.0)) as conn:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA busy_timeout = 5000;")
            conn.executescript(MARKET_CACHE_SCHEMA)

    def get(self, cache_key: str) -> dict[str, Any] | None:
        now = time.time()
        try:
            with closing(sqlite3.connect(self.db_path, timeout=5.0)) as conn:
                row = conn.execute(
                    "SELECT payload_json, expires_at FROM market_data_cache WHERE cache_key = ?",
                    (cache_key,),
                ).fetchone()
                if row is None:
                    return None
                payload_json, expires_at = row
                if now > expires_at:
                    conn.execute("DELETE FROM market_data_cache WHERE cache_key = ?", (cache_key,))
                    conn.commit()
                    return None
                return json.loads(payload_json)
        except Exception:
            return None

    def set(self, cache_key: str, payload: dict[str, Any], ttl_seconds: int | None = None) -> None:
        now = time.time()
        ttl = ttl_seconds if ttl_seconds is not None else self.ttl_seconds
        try:
            with closing(sqlite3.connect(self.db_path, timeout=5.0)) as conn:
                conn.execute("DELETE FROM market_data_cache WHERE expires_at < ?", (now,))
                conn.execute(
                    "INSERT OR REPLACE INTO market_data_cache VALUES (?, ?, ?, ?)",
                    (cache_key, json.dumps(payload), now, now + ttl),
                )
                conn.commit()
        except Exception:
            pass


def _default_market_cache() -> MarketDataSQLiteCache:
    return MarketDataSQLiteCache(
        db_path=default_settings.market_cache_db_path,
        ttl_seconds=default_settings.market_cache_ttl_seconds,
    )

def _currency_scale(currency: str) -> tuple[float, str, str, str]:
    """Return (divisor, unit_label, prefix, suffix) for a given currency."""
    code = (currency or "USD").upper()
    prefix = CURRENCY_SYMBOLS.get(code, f"{code} ")
    if code == "INR":
        return 1e7, "INR Crores (₹ Cr)", prefix, " Cr"
    return 1e6, f"{code} Millions", prefix, "M"


def _scale_value(raw: Any, divisor: float) -> float | None:
    if raw is None:
        return None
    if hasattr(raw, "dropna"):
        non_null = raw.dropna()
        if non_null.empty:
            return None
        raw = non_null.iloc[0]
    try:
        num = float(raw)
    except (TypeError, ValueError):
        return None
    if math.isnan(num) or math.isinf(num):
        return None
    return round(num / divisor, 2)


def _period_label(col_dt: Any, period: str) -> str:
    year = int(getattr(col_dt, "year", 0))
    month = int(getattr(col_dt, "month", 0))
    if not year or not month:
        return str(col_dt)[:10]
    if period == "annual":
        return f"FY{year}"
    q = ((month - 1) // 3) + 1
    return f"{year}-Q{q}"


def _cell_value(df: Any, label: str, col: Any) -> Any:
    raw = df.loc[label, col]
    if hasattr(raw, "dropna"):
        non_null = raw.dropna()
        return non_null.iloc[0] if not non_null.empty else None
    return raw


def _pick_row(df: Any, candidates: tuple[str, ...], col: Any, divisor: float) -> float | None:
    if df is None or getattr(df, "empty", True) or col not in df.columns:
        return None
    for label in candidates:
        if label in df.index:
            val = _scale_value(_cell_value(df, label, col), divisor)
            if val is not None:
                return val
    return None


def _pick_debt(bs: Any, col: Any, divisor: float) -> float | None:
    val = _pick_row(bs, TOTAL_DEBT_ROWS, col, divisor)
    if val is not None:
        return val
    if bs is None or getattr(bs, "empty", True) or col not in bs.columns:
        return None
    lt = _scale_value(_cell_value(bs, "Long Term Debt", col), divisor) if "Long Term Debt" in bs.index else None
    st = _scale_value(_cell_value(bs, "Current Debt", col), divisor) if "Current Debt" in bs.index else None
    if lt is not None or st is not None:
        return round((lt or 0.0) + (st or 0.0), 2)
    return None


def _pick_fcf(cf: Any, col: Any, divisor: float) -> float | None:
    val = _pick_row(cf, FCF_ROWS, col, divisor)
    if val is not None:
        return val
    ocf = _pick_row(cf, OCF_ROWS, col, divisor)
    capex = _pick_row(cf, CAPEX_ROWS, col, divisor)
    if ocf is not None and capex is not None:
        return round(ocf + capex, 2) if capex < 0 else round(ocf - capex, 2)
    return None


async def _search_single_entity(
    *,
    clean_q: str,
    norm_region: str | None,
    norm_exch: str | None,
    limit: int,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    url = "https://query2.finance.yahoo.com/v1/finance/search"
    try:
        async with httpx.AsyncClient(transport=transport, timeout=12.0) as client:
            resp = await client.get(
                url,
                params={"q": clean_q, "quotesCount": max(limit * 2, 10), "newsCount": 0},
                headers={
                    "User-Agent": "Mozilla/5.0 (compatible; DamcoFinanceAudit/1.0)",
                    "Accept": "application/json",
                },
            )
            resp.raise_for_status()
            payload = resp.json()
    except Exception as exc:
        return [], f"Live ticker lookup failed for '{clean_q}' ({type(exc).__name__}): {exc}"

    quotes = payload.get("quotes") or []
    entities: list[dict[str, Any]] = []
    for item in quotes:
        qtype = str(item.get("quoteType") or "").upper()
        if qtype not in ("EQUITY", "ETF", "INDEX", ""):
            continue
        sym = str(item.get("symbol") or "").upper().strip()
        if not sym or not VALID_SYMBOL_RE.match(sym):
            continue
        exch = str(item.get("exchange") or "").upper()
        if norm_exch and exch != norm_exch:
            continue
        if norm_region == "in" and not (sym.endswith((".NS", ".BO")) or exch in ("NSI", "BSE")):
            continue
        entities.append(
            {
                "symbol": sym,
                "name": str(item.get("longname") or item.get("shortname") or sym),
                "exchange": str(item.get("exchDisp") or exch),
                "exchange_code": exch,
                "quote_type": qtype or "EQUITY",
                "sector": item.get("sectorDisp") or item.get("sector") or None,
                "industry": item.get("industryDisp") or item.get("industry") or None,
            }
        )
        if len(entities) >= limit:
            break

    if not entities and (norm_exch or norm_region):
        return (
            [],
            f"No matching equity tickers found for '{clean_q}' on {norm_exch or norm_region}. Clarify ticker symbol or exchange.",
        )

    return entities, None


async def search_market_entities(
    *,
    query: str = "",
    queries: list[str] | None = None,
    mode: Literal["search", "screen"] = "search",
    region: str | None = None,
    exchange: str | None = None,
    market_cap_tier: Literal["any", "large", "mid", "small"] = "any",
    sector: str | None = None,
    limit: int = 10,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Resolve one or many company names to verified tickers, or dynamically screen equities globally."""
    limit = max(1, min(15, int(limit or 10)))
    norm_exch = EXCHANGE_ALIAS_MAP.get((exchange or "").upper().strip(), (exchange or "").upper().strip() or None)
    norm_region = (region or "").lower().strip() or None
    if norm_region is None and norm_exch in ("NSI", "BSE"):
        norm_region = "in"

    if mode == "screen":
        return await _screen_equities(
            region=norm_region or "in",
            exchange=norm_exch,
            market_cap_tier=market_cap_tier or "any",
            sector=sector,
            limit=limit,
        )

    batch_queries = [str(q).strip() for q in (queries or []) if str(q).strip()][:15]
    if batch_queries:
        sem = asyncio.Semaphore(4)

        async def _resolve_one(q_text: str) -> tuple[str, list[dict[str, Any]], str | None]:
            async with sem:
                ents, err = await _search_single_entity(
                    clean_q=q_text,
                    norm_region=norm_region,
                    norm_exch=norm_exch,
                    limit=1,
                    transport=transport,
                )
                return q_text, ents, err

        resolved = await asyncio.gather(*(_resolve_one(q) for q in batch_queries))
        merged: list[dict[str, Any]] = []
        seen_syms: set[str] = set()
        unresolved: list[str] = []
        for q_text, ents, err in resolved:
            if not ents:
                unresolved.append(err or q_text)
                continue
            top = ents[0]
            if top["symbol"] not in seen_syms:
                seen_syms.add(top["symbol"])
                merged.append(top)

        return {
            "mode": "search",
            "queries": batch_queries,
            "entities": merged[:limit],
            "unresolved": unresolved,
            "notice": (
                f"Resolved {len(merged)}/{len(batch_queries)} companies. Unresolved: {', '.join(unresolved)}"
                if unresolved
                else None
            ),
        }

    clean_q = (query or "").strip()
    if not clean_q:
        return {"mode": "search", "query": clean_q, "entities": [], "notice": "Empty entity search query."}

    entities, err = await _search_single_entity(
        clean_q=clean_q,
        norm_region=norm_region,
        norm_exch=norm_exch,
        limit=limit,
        transport=transport,
    )
    return {
        "mode": "search",
        "query": clean_q,
        "entities": entities,
        "notice": err or (None if entities else f"No matching public equity tickers found for '{clean_q}'."),
    }


def _screen_equities_sync(
    *,
    region: str,
    exchange: str | None,
    market_cap_tier: str,
    sector: str | None,
    limit: int,
) -> dict[str, Any]:
    import yfinance as yf

    def _run_screen(include_exchange: bool) -> list[dict[str, Any]]:
        operands: list[Any] = [yf.EquityQuery("eq", ["region", region.lower()])]
        if include_exchange and exchange:
            operands.append(yf.EquityQuery("eq", ["exchange", exchange]))
        if sector:
            operands.append(yf.EquityQuery("eq", ["sector", sector]))

        if region.lower() == "in":
            if market_cap_tier == "large":
                operands.append(yf.EquityQuery("gte", ["intradaymarketcap", 200_000_000_000]))
            elif market_cap_tier == "mid":
                operands.append(yf.EquityQuery("btwn", ["intradaymarketcap", 50_000_000_000, 200_000_000_000]))
            elif market_cap_tier == "small":
                operands.append(yf.EquityQuery("lt", ["intradaymarketcap", 50_000_000_000]))
        else:
            if market_cap_tier == "large":
                operands.append(yf.EquityQuery("gte", ["intradaymarketcap", 10_000_000_000]))
            elif market_cap_tier == "mid":
                operands.append(yf.EquityQuery("btwn", ["intradaymarketcap", 2_000_000_000, 10_000_000_000]))
            elif market_cap_tier == "small":
                operands.append(yf.EquityQuery("lt", ["intradaymarketcap", 2_000_000_000]))

        eq_query = yf.EquityQuery("and", operands) if len(operands) > 1 else operands[0]
        fetch_size = limit if include_exchange else min(50, limit * 3)
        raw = yf.screen(eq_query, sortField="intradaymarketcap", sortAsc=False, size=fetch_size)
        return (raw.get("quotes") if isinstance(raw, dict) else []) or []

    quotes = _run_screen(include_exchange=True)
    # Fallback: if Yahoo screener drops rows on strict exchange filter, screen by region and filter suffix
    if len(quotes) < limit and exchange in ("NSI", "BSE"):
        suffix = ".NS" if exchange == "NSI" else ".BO"
        broad_quotes = _run_screen(include_exchange=False)
        filtered = [q for q in broad_quotes if str(q.get("symbol") or "").upper().endswith(suffix)]
        if len(filtered) > len(quotes):
            quotes = filtered

    entities: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in quotes:
        sym = str(item.get("symbol") or "").upper().strip()
        if not sym or sym in seen or not VALID_SYMBOL_RE.match(sym):
            continue
        seen.add(sym)
        entities.append(
            {
                "symbol": sym,
                "name": str(item.get("longName") or item.get("shortName") or sym),
                "exchange": str(item.get("fullExchangeName") or item.get("exchange") or ""),
                "exchange_code": str(item.get("exchange") or "").upper(),
                "currency": str(item.get("currency") or ""),
                "market_cap": item.get("marketCap"),
                "price": item.get("regularMarketPrice"),
                "sector": item.get("sector"),
            }
        )
        if len(entities) >= limit:
            break

    return {
        "mode": "screen",
        "filters": {
            "region": region.lower(),
            "exchange": exchange,
            "market_cap_tier": market_cap_tier,
            "sector": sector,
            "limit": limit,
        },
        "entities": entities,
        "notice": None if entities else "Screener returned 0 equities for the requested filters.",
    }


async def _screen_equities(
    *,
    region: str,
    exchange: str | None,
    market_cap_tier: str,
    sector: str | None,
    limit: int,
) -> dict[str, Any]:
    try:
        import yfinance  # noqa: F401
    except ImportError:
        return {
            "mode": "screen",
            "entities": [],
            "notice": "Python package `yfinance` is not installed. Run `pip install yfinance` to enable live equity screening.",
        }
    try:
        return await asyncio.to_thread(
            _screen_equities_sync,
            region=region,
            exchange=exchange,
            market_cap_tier=market_cap_tier,
            sector=sector,
            limit=limit,
        )
    except Exception as exc:
        return {
            "mode": "screen",
            "entities": [],
            "notice": f"Live equity screening failed ({type(exc).__name__}): {exc}",
        }


def _fetch_single_statement_sync(symbol: str, period: Literal["quarterly", "annual"], limit: int) -> dict[str, Any]:
    import yfinance as yf

    ticker = yf.Ticker(symbol)
    currency = "INR" if symbol.endswith((".NS", ".BO")) else "USD"
    company = symbol
    sector = None
    try:
        info = ticker.info or {}
        company = str(info.get("shortName") or info.get("longName") or symbol)
        fin_currency = info.get("financialCurrency") or info.get("currency")
        if fin_currency:
            currency = str(fin_currency).upper()
        sector = info.get("sector")
    except Exception:
        try:
            fi = ticker.fast_info
            if fi and getattr(fi, "currency", None):
                currency = str(fi.currency).upper()
        except Exception:
            pass

    divisor, unit_label, _, _ = _currency_scale(currency)

    inc = ticker.quarterly_income_stmt if period == "quarterly" else ticker.income_stmt
    bs = ticker.quarterly_balance_sheet if period == "quarterly" else ticker.balance_sheet
    cf = ticker.quarterly_cashflow if period == "quarterly" else ticker.cashflow

    period_map: dict[str, dict[str, Any]] = {}

    def _ensure_bucket(col_dt: Any) -> dict[str, Any]:
        p_label = _period_label(col_dt, period)
        return period_map.setdefault(
            p_label,
            {
                "symbol": symbol,
                "company": company,
                "sector": sector,
                "currency": currency,
                "unit": unit_label,
                "period": p_label,
                "period_end": str(col_dt)[:10],
                "revenue": None,
                "net_income": None,
                "ebitda": None,
                "operating_income": None,
                "total_debt": None,
                "cash_and_equivalents": None,
                "free_cash_flow": None,
                "profit_margin_pct": None,
            },
        )

    if inc is not None and not inc.empty:
        for col in sorted(inc.columns, reverse=True):
            rev = _pick_row(inc, REVENUE_ROWS, col, divisor)
            ni = _pick_row(inc, NET_INCOME_ROWS, col, divisor)
            ebitda = _pick_row(inc, EBITDA_ROWS, col, divisor)
            op_inc = _pick_row(inc, OPERATING_INCOME_ROWS, col, divisor)
            if rev is None and ni is None and ebitda is None:
                continue
            entry = _ensure_bucket(col)
            if entry["revenue"] is None:
                entry["revenue"] = rev
            if entry["net_income"] is None:
                entry["net_income"] = ni
            if entry["ebitda"] is None:
                entry["ebitda"] = ebitda
            if entry["operating_income"] is None:
                entry["operating_income"] = op_inc

    if bs is not None and not bs.empty:
        for col in sorted(bs.columns, reverse=True):
            debt = _pick_debt(bs, col, divisor)
            cash = _pick_row(bs, CASH_ROWS, col, divisor)
            if debt is None and cash is None:
                continue
            entry = _ensure_bucket(col)
            if entry["total_debt"] is None:
                entry["total_debt"] = debt
            if entry["cash_and_equivalents"] is None:
                entry["cash_and_equivalents"] = cash

    if cf is not None and not cf.empty:
        for col in sorted(cf.columns, reverse=True):
            fcf = _pick_fcf(cf, col, divisor)
            if fcf is None:
                continue
            entry = _ensure_bucket(col)
            if entry["free_cash_flow"] is None:
                entry["free_cash_flow"] = fcf

    for entry in period_map.values():
        rev = entry.get("revenue")
        ni = entry.get("net_income")
        if rev and ni is not None and rev != 0:
            entry["profit_margin_pct"] = round((ni / rev) * 100.0, 2)

    selected_keys = sorted(period_map.keys(), reverse=True)[:limit]
    rows = [period_map[k] for k in sorted(selected_keys)]
    return {
        "symbol": symbol,
        "company": company,
        "sector": sector,
        "currency": currency,
        "unit": unit_label,
        "periods_available": len(rows),
        "rows": rows,
    }


MONETARY_STATEMENT_COLS = (
    "revenue",
    "net_income",
    "ebitda",
    "operating_income",
    "total_debt",
    "cash_and_equivalents",
    "free_cash_flow",
)


async def _fetch_fx_rate(
    from_ccy: str,
    to_ccy: str,
    *,
    cache: MarketDataSQLiteCache | None = None,
) -> float | None:
    src = from_ccy.upper().strip()
    dst = to_ccy.upper().strip()
    if src == dst:
        return 1.0
    cache_key = f"fx:{src}{dst}"
    if cache is not None:
        cached = cache.get(cache_key)
        if cached and cached.get("rate"):
            return float(cached["rate"])

    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{src}{dst}=X"
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(
                url,
                params={"range": "5d", "interval": "1d"},
                headers={"User-Agent": "Mozilla/5.0 (compatible; DamcoFinanceAudit/1.0)"},
            )
            resp.raise_for_status()
            results = ((resp.json().get("chart") or {}).get("result") or [])
            if not results:
                return None
            meta = results[0].get("meta") or {}
            rate = meta.get("regularMarketPrice")
            if rate is None:
                closes = (((results[0].get("indicators") or {}).get("quote") or [{}])[0]).get("close") or []
                non_null = [float(c) for c in closes if c is not None]
                rate = non_null[-1] if non_null else None
            if rate is not None and float(rate) > 0:
                rate_f = float(rate)
                if cache is not None:
                    cache.set(cache_key, {"rate": rate_f}, ttl_seconds=3600)
                return rate_f
    except Exception:
        return None
    return None


_MONTH_ABBR_TO_NUM = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}


def _parse_screener_period_header(raw_header: str, *, period: str = "quarterly") -> tuple[str, str] | None:
    """Convert Screener header like 'Sep 2025' or 'Mar 2026' into normalized period keys."""
    match = re.match(r"^\s*([A-Za-z]{3,9})\s+(20\d{2})\s*$", raw_header or "")
    if not match:
        return None
    month = _MONTH_ABBR_TO_NUM.get(match.group(1)[:3].lower())
    if not month:
        return None
    year = int(match.group(2))
    last_day = calendar.monthrange(year, month)[1]
    p_end = f"{year:04d}-{month:02d}-{last_day:02d}"
    if period == "annual":
        return f"FY{year}", p_end
    quarter = ((month - 1) // 3) + 1
    return f"{year}-Q{quarter}", p_end


def _parse_screener_number(raw: str) -> float | None:
    cleaned = (raw or "").replace(",", "").replace("%", "").strip()
    if not cleaned or cleaned in ("-", "—", "NA", "N/A"):
        return None
    try:
        val = float(cleaned)
        return None if (math.isnan(val) or math.isinf(val)) else round(val, 2)
    except ValueError:
        return None


def _parse_screener_section_table(
    html_text: str,
    *,
    section_id: str,
    label_map: dict[str, str],
    period: str = "quarterly",
) -> dict[str, dict[str, Any]]:
    """Extract period -> metric dict from any Screener.in HTML table section."""
    sec_match = re.search(
        rf'<section\s+id=["\']{re.escape(section_id)}["\'].*?</section>',
        html_text or "",
        re.S | re.I,
    )
    if not sec_match:
        return {}
    block = sec_match.group(0)

    raw_ths = [
        re.sub(r"<[^>]+>", "", html_lib.unescape(th)).strip()
        for th in re.findall(r"<th[^>]*>(.*?)</th>", block, re.S | re.I)
    ]
    if len(raw_ths) < 2:
        return {}

    col_periods: dict[int, tuple[str, str]] = {}
    for idx, hdr in enumerate(raw_ths[1:], start=1):
        parsed = _parse_screener_period_header(hdr, period=period)
        if parsed is not None:
            p_label, _ = parsed
            # In annual tables, Screener sometimes appends a trailing 'Sep YYYY' H1 balance-sheet
            # column alongside 'Mar YYYY'; never let H1 overwrite the full-year Mar fiscal column.
            if period == "annual" and p_label in {v[0] for v in col_periods.values()} and not hdr.strip().lower().startswith("mar"):
                continue
            col_periods[idx] = parsed
    if not col_periods:
        return {}

    out: dict[str, dict[str, Any]] = {
        p_label: {"period": p_label, "period_end": p_end}
        for p_label, p_end in col_periods.values()
    }
    seen_keys: set[str] = set()
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", block, re.S | re.I):
        tds = [
            re.sub(r"<[^>]+>", "", html_lib.unescape(td)).strip()
            for td in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)
        ]
        if len(tds) < 2:
            continue
        label = re.sub(r"[\+\s\xa0]+$", "", tds[0]).strip().lower()
        key_name = label_map.get(label)
        if not key_name or key_name in seen_keys:
            continue
        seen_keys.add(key_name)
        for idx, (p_label, _) in col_periods.items():
            if idx < len(tds):
                val = _parse_screener_number(tds[idx])
                if val is not None:
                    out[p_label][key_name] = val
    return out


def parse_screener_statements_html(
    html_text: str,
    *,
    symbol: str,
    period: Literal["quarterly", "annual"] = "quarterly",
    company: str | None = None,
    sector: str | None = None,
) -> list[dict[str, Any]]:
    """Parse Screener.in P&L, balance sheet (debt), and cash flow (FCF) HTML tables into INR Crores rows."""
    comp_name = company or symbol
    h1_match = re.search(r"<h1[^>]*>(.*?)</h1>", html_text or "", re.S | re.I)
    if h1_match and comp_name == symbol:
        parsed_name = re.sub(r"<[^>]+>", "", html_lib.unescape(h1_match.group(1))).strip()
        if parsed_name:
            comp_name = parsed_name

    pnl_labels = {
        "sales": "revenue",
        "revenue": "revenue",
        "operating profit": "operating_profit",
        "depreciation": "depreciation",
        "net profit": "net_income",
    }
    bs_labels = {
        "borrowings": "total_debt",
        "borrowing": "total_debt",
    }
    cf_labels = {
        "free cash flow": "free_cash_flow",
    }

    pnl_section = "profit-loss" if period == "annual" else "quarters"
    pnl_map = _parse_screener_section_table(
        html_text,
        section_id=pnl_section,
        label_map=pnl_labels,
        period=period,
    )
    bs_map = _parse_screener_section_table(
        html_text,
        section_id="balance-sheet",
        label_map=bs_labels,
        period=period,
    )
    cf_map = (
        _parse_screener_section_table(
            html_text,
            section_id="cash-flow",
            label_map=cf_labels,
            period="annual",
        )
        if period == "annual"
        else {}
    )

    all_periods = sorted(pnl_map.keys()) if pnl_map else sorted(set(bs_map.keys()) | set(cf_map.keys()))
    rows: list[dict[str, Any]] = []
    for p_label in all_periods:
        pnl = pnl_map.get(p_label, {})
        bs = bs_map.get(p_label, {})
        cf = cf_map.get(p_label, {})
        rev = pnl.get("revenue")
        ni = pnl.get("net_income")
        debt = bs.get("total_debt")
        fcf = cf.get("free_cash_flow")
        if rev is None and ni is None and debt is None and fcf is None:
            continue
        ebitda = pnl.get("operating_profit")
        dep = pnl.get("depreciation")
        op_inc = round(ebitda - dep, 2) if (ebitda is not None and dep is not None) else ebitda
        margin = round((ni / rev) * 100.0, 2) if (rev and ni is not None and rev != 0) else None
        p_end = pnl.get("period_end") or bs.get("period_end") or cf.get("period_end") or ""
        rows.append(
            {
                "symbol": symbol,
                "company": comp_name,
                "sector": sector,
                "currency": "INR",
                "unit": "INR Crores (₹ Cr)",
                "period": p_label,
                "period_end": p_end,
                "revenue": rev,
                "net_income": ni,
                "ebitda": ebitda,
                "operating_income": op_inc,
                "total_debt": debt,
                "cash_and_equivalents": None,
                "free_cash_flow": fcf,
                "profit_margin_pct": margin,
            }
        )
    return rows


def parse_screener_quarters_html(
    html_text: str,
    *,
    symbol: str,
    company: str | None = None,
    sector: str | None = None,
) -> list[dict[str, Any]]:
    """Quarterly wrapper preserving existing parser interface."""
    return parse_screener_statements_html(
        html_text,
        symbol=symbol,
        period="quarterly",
        company=company,
        sector=sector,
    )


async def _fetch_screener_india_statements(
    symbol: str,
    *,
    period: Literal["quarterly", "annual"] = "quarterly",
    company: str | None = None,
    sector: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[dict[str, Any]]:
    """Fetch public Screener.in consolidated/standalone P&L, debt, and FCF for Indian NSE/BSE stocks."""
    if "." not in symbol:
        return []
    slug, suffix = symbol.rsplit(".", 1)
    if suffix.upper() not in ("NS", "BO") or not re.match(r"^[A-Z0-9&-]{1,20}$", slug.upper()):
        return []

    headers = {
        "User-Agent": "FinOpsBoundaryAI/1.0 (+https://github.com/mrm202/finance-skills-agent)"
    }
    urls = (
        f"https://www.screener.in/company/{slug.upper()}/consolidated/",
        f"https://www.screener.in/company/{slug.upper()}/",
    )
    async with httpx.AsyncClient(
        headers=headers,
        timeout=12.0,
        follow_redirects=True,
        transport=transport,
    ) as client:
        for url in urls:
            try:
                resp = await client.get(url)
                if resp.status_code != 200:
                    continue
                parsed = parse_screener_statements_html(
                    resp.text,
                    symbol=symbol,
                    period=period,
                    company=company,
                    sector=sector,
                )
                if parsed:
                    return parsed
            except Exception:
                continue
    return []


async def _fetch_screener_india_quarterly(
    symbol: str,
    *,
    company: str | None = None,
    sector: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[dict[str, Any]]:
    """Quarterly convenience alias for Screener.in Indian equity backfill."""
    return await _fetch_screener_india_statements(
        symbol,
        period="quarterly",
        company=company,
        sector=sector,
        transport=transport,
    )


async def fetch_financial_statements(
    *,
    symbols: list[str],
    period: Literal["quarterly", "annual"] = "quarterly",
    limit: int = 6,
    target_currency: str | None = None,
    dataset_store: SignedDatasetStore | None = None,
    use_cache: bool = True,
) -> dict[str, Any]:
    """Fetch standardized financial statement rows for ANY global ticker list and offload to dataset_store."""
    clean_syms: list[str] = []
    for raw in symbols[:15]:
        s = str(raw or "").upper().strip()
        if s and VALID_SYMBOL_RE.match(s) and s not in clean_syms:
            clean_syms.append(s)

    if not clean_syms:
        return {"provider": "yfinance", "rows": [], "companies": [], "notice": "No valid ticker symbols provided."}

    try:
        import yfinance  # noqa: F401
    except ImportError:
        return {
            "provider": "yfinance-missing",
            "rows": [],
            "companies": [],
            "notice": "Python package `yfinance` is not installed. Run `pip install yfinance` in your backend venv.",
        }

    limit = max(1, min(12, int(limit or 6)))
    cache = _default_market_cache() if use_cache else None
    sem = asyncio.Semaphore(2)
    cache_hits = 0

    async def _bounded(sym: str) -> tuple[str, dict[str, Any] | None, str | None, bool]:
        cache_key = f"fin3:{sym}:{period}:{limit}"
        if cache is not None:
            cached = cache.get(cache_key)
            if cached is not None and cached.get("rows"):
                return sym, cached, None, True
        async with sem:
            data: dict[str, Any] | None = None
            last_err: str | None = None
            for attempt in range(3):
                try:
                    candidate = await asyncio.to_thread(_fetch_single_statement_sync, sym, period, limit)
                    if candidate.get("rows"):
                        data = candidate
                        break
                    last_err = f"{sym}: 0 {period} statement periods returned"
                except Exception as exc:
                    last_err = f"{sym}: {type(exc).__name__}: {exc}"
                if attempt < 2:
                    await asyncio.sleep(0.6 * (attempt + 1))

            existing_rows = list(data.get("rows", [])) if data else []
            complete_inc_count = sum(
                1
                for r in existing_rows
                if r.get("revenue") is not None and r.get("net_income") is not None
            )
            has_missing_fields = any(
                r.get("revenue") is None
                or r.get("net_income") is None
                or (
                    period == "annual"
                    and (r.get("total_debt") is None or r.get("free_cash_flow") is None)
                )
                or (
                    period == "quarterly"
                    and str(r.get("period", "")).endswith(("-Q1", "-Q3"))
                    and r.get("total_debt") is None
                )
                for r in existing_rows
            )

            screener_used = False
            if sym.endswith((".NS", ".BO")) and (complete_inc_count < limit or has_missing_fields):
                screener_rows = await _fetch_screener_india_statements(
                    sym,
                    period=period,
                    company=(data or {}).get("company"),
                    sector=(data or {}).get("sector"),
                )
                if screener_rows:
                    by_period: dict[str, dict[str, Any]] = {
                        str(r["period"]): dict(r) for r in existing_rows if r.get("period")
                    }
                    for s_row in screener_rows:
                        p_key = str(s_row["period"])
                        cur = by_period.get(p_key)
                        if cur is None:
                            by_period[p_key] = dict(s_row)
                            screener_used = True
                        elif str(cur.get("currency") or "").upper() == "INR":
                            for field_name in (
                                "revenue",
                                "net_income",
                                "ebitda",
                                "operating_income",
                                "total_debt",
                                "free_cash_flow",
                                "profit_margin_pct",
                            ):
                                if cur.get(field_name) is None and s_row.get(field_name) is not None:
                                    cur[field_name] = s_row[field_name]
                                    screener_used = True

                    selected_keys = sorted(by_period.keys(), reverse=True)[:limit]
                    merged_rows = [by_period[k] for k in sorted(selected_keys)]
                    first_s = screener_rows[-1]
                    if data is None:
                        data = {
                            "symbol": sym,
                            "company": first_s.get("company") or sym,
                            "sector": first_s.get("sector"),
                            "currency": "INR",
                            "unit": "INR Crores (₹ Cr)",
                            "periods_available": len(merged_rows),
                            "rows": merged_rows,
                        }
                    else:
                        data["rows"] = merged_rows
                        data["periods_available"] = len(merged_rows)
                    data["screener_augmented"] = screener_used

            if data and data.get("rows"):
                if cache is not None:
                    cache.set(cache_key, data)
                return sym, data, None, False
            return sym, None, last_err or f"{sym}: empty response", False

    results = await asyncio.gather(*(_bounded(s) for s in clean_syms))

    all_rows: list[dict[str, Any]] = []
    companies: list[dict[str, Any]] = []
    errors: list[str] = []

    for sym, data, err, hit in results:
        if hit:
            cache_hits += 1
        if err or data is None or not data.get("rows"):
            errors.append(err or f"{sym}: empty response")
            continue
        companies.append(
            {
                "symbol": data["symbol"],
                "company": data["company"],
                "sector": data["sector"],
                "currency": data["currency"],
                "unit": data["unit"],
                "periods_available": data["periods_available"],
                "screener_augmented": bool(data.get("screener_augmented")),
            }
        )
        all_rows.extend(dict(r) for r in data["rows"])

    unique_periods = sorted({r["period"] for r in all_rows})
    selected_periods = unique_periods[-limit:] if len(unique_periods) > limit else unique_periods
    selected_set = set(selected_periods)
    filtered_rows = [r for r in all_rows if r["period"] in selected_set]

    # Auto-normalize mixed currencies for homogeneous Indian NSE/BSE baskets (e.g. INFY.NS reporting in USD)
    norm_target = target_currency.upper().strip() if target_currency else None
    present_ccys = sorted({str(r["currency"]).upper() for r in filtered_rows if r.get("currency")})
    if norm_target is None and len(present_ccys) > 1 and all(s.endswith((".NS", ".BO")) for s in clean_syms):
        norm_target = "INR"

    fx_notes: list[str] = []
    if norm_target and filtered_rows:
        tgt_div, tgt_unit, _, _ = _currency_scale(norm_target)
        rates: dict[str, float] = {}
        for ccy in present_ccys:
            if ccy != norm_target:
                rate = await _fetch_fx_rate(ccy, norm_target, cache=cache)
                if rate is not None:
                    rates[ccy] = rate
                    fx_notes.append(f"{ccy}->{norm_target} @ {rate:.2f}")

        if rates:
            for r in filtered_rows:
                orig_ccy = str(r.get("currency") or "").upper()
                if orig_ccy in rates:
                    orig_div, _, _, _ = _currency_scale(orig_ccy)
                    scale_factor = (orig_div / tgt_div) * rates[orig_ccy]
                    for col in MONETARY_STATEMENT_COLS:
                        if r.get(col) is not None:
                            r[col] = round(float(r[col]) * scale_factor, 2)
                    r["original_currency"] = orig_ccy
                    r["fx_rate_applied"] = round(rates[orig_ccy], 4)
                    r["currency"] = norm_target
                    r["unit"] = tgt_unit

            for c in companies:
                orig_ccy = str(c.get("currency") or "").upper()
                if orig_ccy in rates:
                    c["original_currency"] = orig_ccy
                    c["fx_rate_applied"] = round(rates[orig_ccy], 4)
                    c["currency"] = norm_target
                    c["unit"] = tgt_unit

    currencies = sorted({r["currency"] for r in filtered_rows})
    units = sorted({r["unit"] for r in filtered_rows})
    rows_by_sym: dict[str, list[dict[str, Any]]] = {}
    for r in filtered_rows:
        rows_by_sym.setdefault(str(r["symbol"]), []).append(r)

    stale_or_partial: list[str] = []
    for comp in companies:
        sym_rows = rows_by_sym.get(str(comp["symbol"]), [])
        inc_rows = [
            r
            for r in sym_rows
            if r.get("revenue") is not None or r.get("net_income") is not None
        ]
        comp["periods_available"] = len(inc_rows)
        comp["total_statement_rows"] = len(sym_rows)
        comp["latest_income_period"] = inc_rows[-1]["period"] if inc_rows else None
        if len(inc_rows) < limit:
            stale_or_partial.append(
                f"{comp['symbol']}={len(inc_rows)}/{limit}"
                + (f" (latest {comp['latest_income_period']})" if comp["latest_income_period"] else "")
            )

    min_inc_avail = min((int(c["periods_available"]) for c in companies), default=0)
    max_inc_avail = max((int(c["periods_available"]) for c in companies), default=0)

    augmented_syms = [c["symbol"] for c in companies if c.get("screener_augmented")]
    notices: list[str] = []
    if not filtered_rows:
        notices.append(f"No {period} financial statement rows returned for {', '.join(clean_syms)}.")
    else:
        if errors:
            notices.append(
                f"Retrieved {len(companies)}/{len(clean_syms)} requested tickers. Failed/unavailable: {'; '.join(errors)}."
            )
        if augmented_syms:
            notices.append(
                f"Backfilled missing quarterly income periods for {', '.join(augmented_syms)} from Screener.in consolidated INR Crores filings."
            )
        if min_inc_avail < limit or len(stale_or_partial) > 0:
            notices.append(
                f"Requested {limit} {period} periods; partial quarterly income statements remain for "
                f"({', '.join(stale_or_partial)}; max complete={max_inc_avail}/{limit}). "
                "Compare quarterly averages ('mean') or per-period trend lines rather than summing unequal quarter counts."
            )
        if fx_notes:
            notices.append(
                f"Normalized mixed reporting currencies to {norm_target} ({', '.join(fx_notes)}) for apples-to-apples comparison."
            )
    notice = " | ".join(notices) if notices else None

    dataset_ref_id: str | None = None
    columns = list(filtered_rows[0].keys()) if filtered_rows else []
    if dataset_store is not None and filtered_rows:
        offloaded = dataset_store.put(
            filtered_rows,
            source_sql=f"market:financial_statements(symbols={','.join(clean_syms)},period={period},limit={limit})",
            preview_limit=12,
        )
        dataset_ref_id = offloaded["dataset_ref_id"]

    return {
        "provider": "yfinance",
        "dataset_kind": "financial_statements",
        "dataset_ref_id": dataset_ref_id,
        "requested_symbols": clean_syms,
        "period_type": period,
        "periods": selected_periods,
        "currencies": currencies,
        "units": units,
        "companies": companies,
        "row_count": len(filtered_rows),
        "cache_hits": cache_hits,
        "columns": columns,
        "preview_rows": filtered_rows[:20],
        "errors": errors,
        "notice": notice,
    }


async def fetch_price_history(
    *,
    symbols: list[str],
    range_str: str = "1y",
    interval: str = "1wk",
    dataset_store: SignedDatasetStore | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    use_cache: bool = True,
) -> dict[str, Any]:
    """Fetch deterministic OHLCV price history for ANY global ticker(s) and offload to dataset_store."""
    clean_syms: list[str] = []
    for raw in symbols[:10]:
        s = str(raw or "").upper().strip()
        if s and VALID_SYMBOL_RE.match(s) and s not in clean_syms:
            clean_syms.append(s)

    if not clean_syms:
        return {"provider": "yahoo-chart", "summaries": [], "row_count": 0, "notice": "No valid ticker symbols."}

    sem = asyncio.Semaphore(4)
    cache = _default_market_cache() if use_cache and transport is None else None
    cache_hits = 0

    async def _fetch_one(sym: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]], str | None, bool]:
        cache_key = f"price:{sym}:{range_str}:{interval}"
        if cache is not None:
            cached = cache.get(cache_key)
            if cached and cached.get("summary") and cached.get("points"):
                return dict(cached["summary"]), [dict(p) for p in cached["points"]], None, True
        async with sem:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}"
            last_error: Exception | None = None
            payload: dict[str, Any] | None = None
            for attempt in range(3):
                try:
                    async with httpx.AsyncClient(transport=transport, timeout=12.0) as client:
                        resp = await client.get(
                            url,
                            params={"range": range_str, "interval": interval},
                            headers={
                                "User-Agent": "Mozilla/5.0 (compatible; DamcoFinanceAudit/1.0)",
                                "Accept": "application/json",
                            },
                        )
                        resp.raise_for_status()
                        payload = resp.json()
                    break
                except Exception as exc:
                    last_error = exc
                    if attempt < 2:
                        await asyncio.sleep(0.25 * (2**attempt))
            if payload is None:
                return None, [], f"{sym}: {type(last_error).__name__}: {last_error}", False

            chart = payload.get("chart")
            results = (chart or {}).get("result") or [] if isinstance(chart, dict) else []
            if not results:
                return None, [], f"{sym}: no price series returned", False

            node = results[0]
            meta = node.get("meta") or {}
            timestamps = node.get("timestamp") or []
            quotes = ((node.get("indicators") or {}).get("quote") or [{}])[0]
            closes = quotes.get("close") or []
            volumes = quotes.get("volume") or []

            currency = str(meta.get("currency") or ("INR" if sym.endswith((".NS", ".BO")) else "USD")).upper()
            company = str(meta.get("shortName") or meta.get("longName") or sym)
            exchange = str(meta.get("exchangeName") or "")

            pts: list[dict[str, Any]] = []
            for idx, ts in enumerate(timestamps):
                if idx >= len(closes) or closes[idx] is None:
                    continue
                try:
                    raw_close = float(closes[idx])
                except (TypeError, ValueError):
                    continue
                if math.isnan(raw_close) or math.isinf(raw_close):
                    continue
                close_val = round(raw_close, 2)
                dt = datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%d")
                vol = int(volumes[idx]) if idx < len(volumes) and volumes[idx] is not None else 0
                pts.append(
                    {
                        "symbol": sym,
                        "company": company,
                        "currency": currency,
                        "date": dt,
                        "close": close_val,
                        "volume": vol,
                    }
                )

            if len(pts) < 2:
                return None, [], f"{sym}: insufficient price points", False

            first_close = pts[0]["close"]
            for p in pts:
                p["indexed_return_pct"] = (
                    round(((p["close"] - first_close) / first_close) * 100.0, 2) if first_close else 0.0
                )

            latest = float(meta.get("regularMarketPrice") or pts[-1]["close"])
            ret_pct = round(((latest - first_close) / first_close) * 100.0, 2) if first_close else 0.0
            summary = {
                "symbol": sym,
                "company": company,
                "exchange": exchange,
                "currency": currency,
                "range": range_str,
                "interval": interval,
                "latest_price": round(latest, 2),
                "period_start_price": first_close,
                "period_return_pct": ret_pct,
                "period_high": round(max(p["close"] for p in pts), 2),
                "period_low": round(min(p["close"] for p in pts), 2),
                "fifty_two_week_high": (
                    round(float(meta["fiftyTwoWeekHigh"]), 2)
                    if meta.get("fiftyTwoWeekHigh") is not None
                    else round(max(p["close"] for p in pts), 2)
                ),
                "fifty_two_week_low": (
                    round(float(meta["fiftyTwoWeekLow"]), 2)
                    if meta.get("fiftyTwoWeekLow") is not None
                    else round(min(p["close"] for p in pts), 2)
                ),
                "point_count": len(pts),
            }
            if cache is not None:
                cache.set(cache_key, {"summary": summary, "points": pts})
            return summary, pts, None, False

    fetched = await asyncio.gather(*(_fetch_one(s) for s in clean_syms))
    summaries: list[dict[str, Any]] = []
    all_rows: list[dict[str, Any]] = []
    errors: list[str] = []

    for summary, pts, err, hit in fetched:
        if hit:
            cache_hits += 1
        if err or summary is None:
            errors.append(err or "unknown error")
            continue
        summaries.append(summary)
        all_rows.extend(pts)

    dataset_ref_id: str | None = None
    columns = list(all_rows[0].keys()) if all_rows else []
    if dataset_store is not None and all_rows:
        offloaded = dataset_store.put(
            all_rows,
            source_sql=f"market:price_history(symbols={','.join(clean_syms)},range={range_str},interval={interval})",
            preview_limit=10,
        )
        dataset_ref_id = offloaded["dataset_ref_id"]

    result = {
        "provider": "yahoo-chart",
        "dataset_kind": "price_history",
        "dataset_ref_id": dataset_ref_id,
        "range": range_str,
        "interval": interval,
        "summaries": summaries,
        "row_count": len(all_rows),
        "cache_hits": cache_hits,
        "columns": columns,
        "errors": errors,
        "notice": None if summaries else "No price history retrieved for the requested symbols.",
    }
    return result



def _sort_key_value(val: Any) -> tuple[int, int, Any]:
    if val is None:
        return (1, 0, "")
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return (0, 0, float(val))
    return (0, 1, str(val))


SUPPORTED_AGGS = frozenset({"sum", "mean", "min", "max", "median", "count"})

def _matches_filter(value: Any, condition: Any) -> bool:
    if isinstance(condition, list):
        return any(_matches_filter(value, item) for item in condition)
    if isinstance(condition, dict):
        for op, target in condition.items():
            if value is None:
                return False
            if op == "eq" and str(value).lower() != str(target).lower():
                return False
            elif op == "ne" and str(value).lower() == str(target).lower():
                return False
            elif op == "contains" and str(target).lower() not in str(value).lower():
                return False
            elif op in ("gt", "gte", "lt", "lte"):
                try:
                    num, tgt = float(value), float(target)
                except (TypeError, ValueError):
                    return False
                if op == "gt" and not (num > tgt):
                    return False
                if op == "gte" and not (num >= tgt):
                    return False
                if op == "lt" and not (num < tgt):
                    return False
                if op == "lte" and not (num <= tgt):
                    return False
            else:
                raise ValueError(f"Unsupported filter operator '{op}'")
        return True
    if value is None:
        return condition is None
    if isinstance(value, str) and isinstance(condition, str):
        return value.lower() == condition.lower()
    return value == condition


def query_verified_dataset(
    *,
    store: SignedDatasetStore,
    dataset_ref_id: str,
    filters: dict[str, Any] | None = None,
    columns: list[str] | None = None,
    sort_by: str | None = None,
    descending: bool = False,
    limit: int = 50,
) -> dict[str, Any]:
    """Deterministically filter, project, and sort any SignedDatasetStore frame without exec()."""
    stored = store.get(dataset_ref_id)
    rows = list(stored.rows)
    if not rows:
        return {
            "dataset_ref_id": dataset_ref_id,
            "total_rows": 0,
            "matched_rows": 0,
            "returned_rows": 0,
            "columns": [],
            "rows": [],
        }

    available_cols = set(rows[0].keys())
    for col in (filters or {}).keys():
        if col not in available_cols:
            raise ValueError(f"Filter column '{col}' not found in dataset columns {sorted(available_cols)}")
    if columns:
        missing = [c for c in columns if c not in available_cols]
        if missing:
            raise ValueError(f"Requested columns {missing} not found in {sorted(available_cols)}")
    if sort_by and sort_by not in available_cols:
        raise ValueError(f"sort_by column '{sort_by}' not found in {sorted(available_cols)}")

    matched = [
        r for r in rows
        if all(_matches_filter(r.get(col), cond) for col, cond in (filters or {}).items())
    ]

    if sort_by:
        matched.sort(key=lambda r: _sort_key_value(r.get(sort_by)), reverse=descending)

    safe_limit = max(1, min(100, int(limit or 50)))
    sliced = matched[:safe_limit]
    if columns:
        sliced = [{c: r.get(c) for c in columns} for r in sliced]

    return {
        "dataset_ref_id": dataset_ref_id,
        "total_rows": len(rows),
        "matched_rows": len(matched),
        "returned_rows": len(sliced),
        "columns": columns or list(rows[0].keys()),
        "rows": sliced,
    }
def aggregate_verified_dataset(
    *,
    store: SignedDatasetStore,
    dataset_ref_id: str,
    group_by: list[str],
    metrics: dict[str, str],
    sort_by: str | None = None,
    descending: bool = False,
    common_periods_only: bool = False,
) -> dict[str, Any]:
    """Deterministically group/aggregate a verified dataset with period-coverage parity checks."""
    stored = store.get(dataset_ref_id)
    rows = list(stored.rows)
    if not rows:
        raise ValueError(f"Dataset '{dataset_ref_id}' contains 0 rows")

    for col, fn in metrics.items():
        if fn.lower() not in SUPPORTED_AGGS:
            raise ValueError(f"Unsupported aggregation '{fn}' for '{col}'; allowed: {sorted(SUPPORTED_AGGS)}")

    has_period_col = any("period" in r and r.get("period") for r in rows)
    has_entity_col = any(("symbol" in r or "company" in r) for r in rows)
    entity_key = "symbol" if any("symbol" in r for r in rows) else "company"

    common_periods_used: list[str] | None = None
    period_coverage_warning: str | None = None

    if common_periods_only and has_period_col and has_entity_col and "period" not in group_by:
        periods_by_entity: dict[str, set[str]] = {}
        metric_cols = [c for c in metrics.keys() if c]
        for r in rows:
            ent = str(r.get(entity_key) or "")
            per = str(r.get("period") or "")
            has_metric = (
                any(r.get(c) is not None for c in metric_cols) if metric_cols else True
            )
            if ent and per and has_metric:
                periods_by_entity.setdefault(ent, set()).add(per)
        if periods_by_entity:
            shared = set.intersection(*periods_by_entity.values())
            if shared:
                common_periods_used = sorted(shared)
                rows = [r for r in rows if str(r.get("period") or "") in shared]
            else:
                period_coverage_warning = (
                    "common_periods_only=True requested, but entities share 0 overlapping periods "
                    "with non-null metrics; retaining full dataset."
                )

    buckets: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for row in rows:
        key = tuple(row.get(col) for col in group_by)
        buckets.setdefault(key, []).append(row)

    out_rows: list[dict[str, Any]] = []
    distinct_period_counts: set[int] = set()

    for key, group_rows in buckets.items():
        rec: dict[str, Any] = {col: val for col, val in zip(group_by, key)}
        rec["row_count"] = len(group_rows)

        group_currencies = {str(r.get("currency")).upper() for r in group_rows if r.get("currency")}
        if len(group_currencies) > 1 and "currency" not in group_by:
            raise ValueError(
                f"Cannot aggregate mixed currencies {sorted(group_currencies)} in group {key}; "
                "include 'currency' in group_by."
            )
        if len(group_currencies) == 1 and "currency" not in rec:
            rec["currency"] = next(iter(group_currencies))

        group_units = {str(r.get("unit")) for r in group_rows if r.get("unit")}
        if len(group_units) == 1 and "unit" not in rec:
            rec["unit"] = next(iter(group_units))

        if has_period_col and "period" not in group_by:
            metric_cols = [c for c in metrics.keys() if c]
            periods_in_group = sorted(
                {
                    str(r["period"])
                    for r in group_rows
                    if r.get("period")
                    and (any(r.get(c) is not None for c in metric_cols) if metric_cols else True)
                }
            )
            rec["period_count"] = len(periods_in_group)
            distinct_period_counts.add(len(periods_in_group))

        for col, fn_raw in metrics.items():
            fn = fn_raw.lower()
            out_col = f"{col}_{fn}"
            vals: list[float] = []
            for r in group_rows:
                raw_v = r.get(col)
                if raw_v is None:
                    continue
                try:
                    num = float(raw_v)
                    if not (math.isnan(num) or math.isinf(num)):
                        vals.append(num)
                except (TypeError, ValueError):
                    continue

            if fn == "count":
                rec[out_col] = len(vals)
            elif not vals:
                rec[out_col] = None
            elif fn == "sum":
                rec[out_col] = round(sum(vals), 2)
            elif fn == "mean":
                rec[out_col] = round(statistics.fmean(vals), 2)
            elif fn == "min":
                rec[out_col] = round(min(vals), 2)
            elif fn == "max":
                rec[out_col] = round(max(vals), 2)
            elif fn == "median":
                rec[out_col] = round(statistics.median(vals), 2)

        out_rows.append(rec)

    if not common_periods_only and len(distinct_period_counts) > 1:
        period_coverage_warning = (
            f"Unequal non-null period counts across groups ({sorted(distinct_period_counts)} quarters); "
            "do NOT present unequal multi-quarter sums side by side as comparable totals—use quarterly 'mean' or common_periods_only=True."
        )

    if sort_by and out_rows and sort_by in out_rows[0]:
        non_null = [r for r in out_rows if r.get(sort_by) is not None]
        nulls = [r for r in out_rows if r.get(sort_by) is None]
        non_null.sort(key=lambda r: _sort_key_value(r.get(sort_by)), reverse=descending)
        out_rows = [*non_null, *nulls]
    elif group_by:
        out_rows.sort(
            key=lambda r: tuple(_sort_key_value(r.get(c)) for c in group_by),
            reverse=descending,
        )
    offloaded = store.put(
        out_rows,
        source_sql=f"aggregate({dataset_ref_id}, group_by={group_by}, common_periods_only={common_periods_only})",
        preview_limit=20,
    )
    return {
        "source_dataset_ref_id": dataset_ref_id,
        "dataset_ref_id": offloaded["dataset_ref_id"],
        "row_count": len(out_rows),
        "columns": offloaded["columns"],
        "rows": out_rows,
        "common_periods_only": common_periods_only,
        "common_periods_used": common_periods_used,
        "period_coverage_warning": period_coverage_warning,
    }


def _load_theme_layout(theme_path: Path | None) -> dict[str, Any]:
    if theme_path is None:
        return {}
    try:
        if theme_path.exists():
            loaded = json.loads(theme_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                return dict(loaded.get("layout") or loaded)
    except Exception:
        pass
    return {}


def build_generic_plotly_spec(
    *,
    store: SignedDatasetStore,
    dataset_ref_id: str,
    chart_type: Literal["bar", "grouped_bar", "stacked_bar", "line", "area", "bar_line_combo"],
    x_col: str,
    title: str,
    y_col: str | None = None,
    y_cols: list[str] | None = None,
    series_col: str | None = None,
    y_label: str = "",
    unit_prefix: str = "",
    unit_suffix: str = "",
    theme_path: Path | None = None,
) -> dict[str, Any]:
    """Hydrate any verified dataset_ref_id into a declarative Plotly Figure JSON (zero exec)."""
    dataset = store.get(dataset_ref_id)
    rows = dataset.rows
    if not rows:
        raise ValueError(f"Dataset '{dataset_ref_id}' contains zero rows")

    target_y_cols: list[str] = [c for c in (y_cols or []) if c]
    if not target_y_cols and y_col:
        target_y_cols = [y_col]
    if not target_y_cols:
        raise ValueError("Must specify either 'y_col' or 'y_cols'")

    if series_col and len(target_y_cols) > 1:
        raise ValueError("Cannot combine 'series_col' with multiple 'y_cols'; choose one.")

    cols = set(rows[0].keys())
    for col_name in (x_col, *target_y_cols):
        if col_name not in cols:
            raise ValueError(f"Column '{col_name}' not found in dataset columns {sorted(cols)}")
    if series_col and series_col not in cols:
        raise ValueError(f"series_col '{series_col}' not found in dataset columns {sorted(cols)}")

    primary_y = target_y_cols[0]

    # Auto-detect currency/unit prefixes and suffixes; refuse mixed monetary currencies on one Y-axis
    is_count_or_vol = all(
        c in NON_MONETARY_Y_COLS or c.endswith("_count") for c in target_y_cols
    )
    is_pct_metric = all(
        c.endswith("_pct") or "margin" in c or "return" in c for c in target_y_cols
    )
    currencies = sorted({str(r.get("currency")).upper() for r in rows if r.get("currency")})
    if not is_count_or_vol and not is_pct_metric and len(currencies) > 1:
        raise ValueError(
            f"Refusing to plot mixed monetary currencies {currencies} on a single Y-axis "
            f"in '{dataset_ref_id}'. Normalize to one currency or filter via query_dataset first."
        )
    if not unit_prefix and not unit_suffix and not is_count_or_vol:
        units = {r.get("unit") for r in rows if r.get("unit")}
        if is_pct_metric:
            unit_suffix = "%"
        elif len(currencies) == 1:
            curr = currencies[0]
            _, _, pfx, sfx = _currency_scale(curr)
            unit_prefix = pfx
            if units:
                unit_suffix = sfx

    theme_layout = _load_theme_layout(theme_path)
    paper_bg = theme_layout.get("paper_bgcolor", "#0b1220")
    plot_bg = theme_layout.get("plot_bgcolor", "#0f172a")
    font = theme_layout.get("font", {"color": "#e2e8f0", "family": "Inter, sans-serif"})

    # Sort temporal axes chronologically; preserve existing dataset order for categorical/ranked axes
    x_values: list[str] = []
    for r in rows:
        xv = str(r.get(x_col))
        if xv not in x_values:
            x_values.append(xv)
    if x_col in TEMPORAL_X_COLS:
        x_values.sort()

    traces: list[dict[str, Any]] = []

    if series_col:
        series_names: list[str] = []
        for r in rows:
            sv = str(r.get(series_col) or "Series")
            if sv not in series_names:
                series_names.append(sv)

        lookup = {(str(r.get(series_col) or "Series"), str(r.get(x_col))): r.get(primary_y) for r in rows}
        for idx, sname in enumerate(series_names):
            y_vals = [lookup.get((sname, xv)) for xv in x_values]
            if not any(v is not None for v in y_vals):
                continue
            color = PALETTE[idx % len(PALETTE)]
            if chart_type in ("line", "area"):
                trace: dict[str, Any] = {
                    "type": "scatter",
                    "mode": "lines+markers",
                    "name": sname,
                    "x": x_values,
                    "y": y_vals,
                    "line": {"color": color, "width": 2.2},
                    "marker": {"size": 5, "color": color},
                    "hovertemplate": f"{sname}<br>%{{x}}: {unit_prefix}%{{y:,.2f}}{unit_suffix}<extra></extra>",
                }
                if chart_type == "area":
                    trace["fill"] = "tozeroy"
                traces.append(trace)
            else:
                traces.append(
                    {
                        "type": "bar",
                        "name": sname,
                        "x": x_values,
                        "y": y_vals,
                        "marker": {"color": color},
                        "hovertemplate": f"{sname}<br>%{{x}}: {unit_prefix}%{{y:,.2f}}{unit_suffix}<extra></extra>",
                    }
                )
    elif len(target_y_cols) > 1:
        if len(x_values) < len(rows):
            raise ValueError(
                f"Duplicate '{x_col}' values detected for multi-metric chart in '{dataset_ref_id}'. "
                f"Call aggregate_dataset(group_by=['{x_col}'], ...) first."
            )
        row_by_x = {str(r.get(x_col)): r for r in rows}
        for idx, col_name in enumerate(target_y_cols):
            y_vals = [row_by_x.get(xv, {}).get(col_name) for xv in x_values]
            if not any(v is not None for v in y_vals):
                continue
            color = PALETTE[idx % len(PALETTE)]
            display_name = col_name.replace("_sum", "").replace("_mean", "").replace("_", " ").title()
            if chart_type in ("line", "area"):
                trace = {
                    "type": "scatter",
                    "mode": "lines+markers",
                    "name": display_name,
                    "x": x_values,
                    "y": y_vals,
                    "line": {"color": color, "width": 2.4},
                    "marker": {"size": 6, "color": color},
                    "hovertemplate": f"{display_name}<br>%{{x}}: {unit_prefix}%{{y:,.2f}}{unit_suffix}<extra></extra>",
                }
                if chart_type == "area":
                    trace["fill"] = "tozeroy"
                traces.append(trace)
            else:
                traces.append(
                    {
                        "type": "bar",
                        "name": display_name,
                        "x": x_values,
                        "y": y_vals,
                        "marker": {"color": color},
                        "hovertemplate": f"{display_name}<br>%{{x}}: {unit_prefix}%{{y:,.2f}}{unit_suffix}<extra></extra>",
                    }
                )
    else:
        if len(x_values) < len(rows):
            raise ValueError(
                f"Duplicate '{x_col}' values detected without series_col in '{dataset_ref_id}'. "
                f"Specify series_col (e.g., 'company' or 'symbol') or call aggregate_dataset first."
            )
        lookup_single = {str(r.get(x_col)): r.get(primary_y) for r in rows}
        y_vals = [lookup_single.get(xv) for xv in x_values]
        if any(v is not None for v in y_vals):
            if chart_type in ("line", "area"):
                trace = {
                    "type": "scatter",
                    "mode": "lines+markers",
                    "name": y_label or primary_y,
                    "x": x_values,
                    "y": y_vals,
                    "line": {"color": "#38bdf8", "width": 2.5},
                    "marker": {"size": 6, "color": "#38bdf8"},
                    "hovertemplate": f"%{{x}}<br>{unit_prefix}%{{y:,.2f}}{unit_suffix}<extra></extra>",
                }
                if chart_type == "area":
                    trace["fill"] = "tozeroy"
                    trace["fillcolor"] = "rgba(56, 189, 248, 0.12)"
                traces.append(trace)
            elif chart_type == "bar_line_combo":
                traces.append(
                    {
                        "type": "bar",
                        "name": y_label or primary_y,
                        "x": x_values,
                        "y": y_vals,
                        "marker": {"color": "#10b981"},
                        "text": [
                            f"{unit_prefix}{v:,.0f}{unit_suffix}" if isinstance(v, (int, float)) else ""
                            for v in y_vals
                        ],
                        "textposition": "outside",
                        "hovertemplate": f"%{{x}}<br>{unit_prefix}%{{y:,.2f}}{unit_suffix}<extra></extra>",
                    }
                )
                traces.append(
                    {
                        "type": "scatter",
                        "mode": "lines+markers",
                        "name": "Trend",
                        "x": x_values,
                        "y": y_vals,
                        "line": {"color": "#38bdf8", "width": 2.5},
                        "marker": {"size": 7, "color": "#38bdf8"},
                        "hoverinfo": "skip",
                    }
                )
            else:
                traces.append(
                    {
                        "type": "bar",
                        "name": y_label or primary_y,
                        "x": x_values,
                        "y": y_vals,
                        "marker": {"color": "#38bdf8"},
                        "hovertemplate": f"%{{x}}<br>{unit_prefix}%{{y:,.2f}}{unit_suffix}<extra></extra>",
                    }
                )

    if not traces:
        raise ValueError(f"No plottable numeric values found for {target_y_cols} in '{dataset_ref_id}'")

    barmode = "stack" if chart_type == "stacked_bar" else "group"
    layout: dict[str, Any] = {
        "paper_bgcolor": paper_bg,
        "plot_bgcolor": plot_bg,
        "font": font,
        "title": {"text": title, "x": 0.02},
        "barmode": barmode,
        "xaxis": {"title": x_col.replace("_", " ").title(), "gridcolor": "rgba(148, 163, 184, 0.12)"},
        "yaxis": {
            "title": y_label or primary_y.replace("_", " ").title(),
            "tickprefix": unit_prefix,
            "ticksuffix": unit_suffix,
            "gridcolor": "rgba(148, 163, 184, 0.15)",
        },
        "legend": {"orientation": "h", "y": -0.22, "font": {"size": 10}},
        "margin": {"l": 76, "r": 24, "t": 56, "b": 84},
        "hovermode": "x unified",
        "showlegend": len(traces) > 1,
    }

    return {
        "data": traces,
        "layout": layout,
        "provenance": {
            "dataset_ref_id": dataset_ref_id,
            "x_col": x_col,
            "y_col": primary_y,
            "y_cols": target_y_cols,
            "series_col": series_col,
        },
    }