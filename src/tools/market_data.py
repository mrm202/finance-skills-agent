"""Generic global market-data primitives, deterministic dataset aggregation, and declarative Plotly builder."""

from __future__ import annotations

import asyncio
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


async def search_market_entities(
    *,
    query: str = "",
    mode: Literal["search", "screen"] = "search",
    region: str | None = None,
    exchange: str | None = None,
    market_cap_tier: Literal["any", "large", "mid", "small"] = "any",
    sector: str | None = None,
    limit: int = 10,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Resolve any company name to verified ticker symbols, or dynamically screen equities globally."""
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

    clean_q = (query or "").strip()
    if not clean_q:
        return {"mode": "search", "query": clean_q, "entities": [], "notice": "Empty entity search query."}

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
        return {
            "mode": "search",
            "query": clean_q,
            "entities": [],
            "notice": f"Live ticker lookup failed ({type(exc).__name__}): {exc}",
        }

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
        for item in quotes:
            sym = str(item.get("symbol") or "").upper().strip()
            if not sym or not VALID_SYMBOL_RE.match(sym):
                continue
            if str(item.get("quoteType") or "").upper() != "EQUITY":
                continue
            entities.append(
                {
                    "symbol": sym,
                    "name": str(item.get("longname") or item.get("shortname") or sym),
                    "exchange": str(item.get("exchDisp") or item.get("exchange") or ""),
                    "exchange_code": str(item.get("exchange") or "").upper(),
                    "quote_type": "EQUITY",
                    "sector": item.get("sectorDisp") or item.get("sector") or None,
                    "industry": item.get("industryDisp") or item.get("industry") or None,
                }
            )
            if len(entities) >= limit:
                break

    return {
        "mode": "search",
        "query": clean_q,
        "entities": entities,
        "notice": None if entities else f"No matching public equity tickers found for '{clean_q}'.",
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

    operands: list[Any] = [yf.EquityQuery("eq", ["region", region.lower()])]
    if exchange:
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
    raw = yf.screen(eq_query, sortField="intradaymarketcap", sortAsc=False, size=limit)
    quotes = raw.get("quotes") if isinstance(raw, dict) else []

    entities: list[dict[str, Any]] = []
    for item in quotes or []:
        sym = str(item.get("symbol") or "").upper().strip()
        if not sym or not VALID_SYMBOL_RE.match(sym):
            continue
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
        fi = ticker.fast_info
        if fi and getattr(fi, "currency", None):
            currency = str(fi.currency).upper()
    except Exception:
        pass
    try:
        info = ticker.info or {}
        company = str(info.get("shortName") or info.get("longName") or symbol)
        # Prefer financial statement reporting currency over trading currency (critical for ADRs)
        fin_currency = info.get("financialCurrency") or info.get("currency")
        if fin_currency:
            currency = str(fin_currency).upper()
        sector = info.get("sector")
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


async def fetch_financial_statements(
    *,
    symbols: list[str],
    period: Literal["quarterly", "annual"] = "quarterly",
    limit: int = 6,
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
    sem = asyncio.Semaphore(4)
    cache_hits = 0

    async def _bounded(sym: str) -> tuple[str, dict[str, Any] | None, str | None, bool]:
        cache_key = f"fin:{sym}:{period}:{limit}"
        if cache is not None:
            cached = cache.get(cache_key)
            if cached is not None:
                return sym, cached, None, True
        async with sem:
            try:
                data = await asyncio.to_thread(_fetch_single_statement_sync, sym, period, limit)
                if cache is not None and data.get("rows"):
                    cache.set(cache_key, data)
                return sym, data, None, False
            except Exception as exc:
                return sym, None, f"{sym}: {type(exc).__name__}: {exc}", False

    results = await asyncio.gather(*(_bounded(s) for s in clean_syms))

    all_rows: list[dict[str, Any]] = []
    companies: list[dict[str, Any]] = []
    errors: list[str] = []

    for sym, data, err, hit in results:
        if hit:
            cache_hits += 1
        if err or data is None:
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
            }
        )
        all_rows.extend(data["rows"])

    unique_periods = sorted({r["period"] for r in all_rows})
    selected_periods = unique_periods[-limit:] if len(unique_periods) > limit else unique_periods
    selected_set = set(selected_periods)
    filtered_rows = [r for r in all_rows if r["period"] in selected_set]

    currencies = sorted({r["currency"] for r in filtered_rows})
    units = sorted({r["unit"] for r in filtered_rows})
    max_avail = max((c["periods_available"] for c in companies), default=0)

    notice: str | None = None
    if not filtered_rows:
        notice = f"No {period} financial statement rows returned for {', '.join(clean_syms)}."
    elif max_avail < limit:
        notice = (
            f"Requested {limit} {period} periods; Yahoo Finance currently exposes up to {max_avail} "
            f"recent {period} periods per ticker (reported transparently without fabricating missing history)."
        )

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

    async def _fetch_one(sym: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]], str | None]:
        async with sem:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}"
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
            except Exception as exc:
                return None, [], f"{sym}: {type(exc).__name__}: {exc}"

            chart = payload.get("chart")
            results = (chart or {}).get("result") or [] if isinstance(chart, dict) else []
            if not results:
                return None, [], f"{sym}: no price series returned"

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
                return None, [], f"{sym}: insufficient price points"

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
            return summary, pts, None

    fetched = await asyncio.gather(*(_fetch_one(s) for s in clean_syms))
    summaries: list[dict[str, Any]] = []
    all_rows: list[dict[str, Any]] = []
    errors: list[str] = []

    for summary, pts, err in fetched:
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

    return {
        "provider": "yahoo-chart",
        "dataset_kind": "price_history",
        "dataset_ref_id": dataset_ref_id,
        "range": range_str,
        "interval": interval,
        "summaries": summaries,
        "row_count": len(all_rows),
        "columns": columns,
        "errors": errors,
        "notice": None if summaries else "No price history retrieved for the requested symbols.",
    }


ALLOWED_AGGS = frozenset({"sum", "mean", "min", "max", "median", "count"})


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
        for r in rows:
            ent = str(r.get(entity_key) or "")
            per = str(r.get("period") or "")
            if ent and per:
                periods_by_entity.setdefault(ent, set()).add(per)
        if periods_by_entity:
            shared = set.intersection(*periods_by_entity.values())
            if shared:
                common_periods_used = sorted(shared)
                rows = [r for r in rows if str(r.get("period") or "") in shared]
            else:
                period_coverage_warning = (
                    "common_periods_only=True requested, but entities share 0 overlapping periods; "
                    "retaining full dataset."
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
            periods_in_group = sorted({str(r["period"]) for r in group_rows if r.get("period")})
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
            f"Unequal period counts across groups ({sorted(distinct_period_counts)} periods); "
            "pass common_periods_only=True for strict apples-to-apples cumulative sums."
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

    # Auto-detect currency/unit prefixes and suffixes for monetary/percentage metrics only
    is_count_or_vol = all(
        c in NON_MONETARY_Y_COLS or c.endswith("_count") for c in target_y_cols
    )
    if not unit_prefix and not unit_suffix and not is_count_or_vol:
        currencies = {r.get("currency") for r in rows if r.get("currency")}
        units = {r.get("unit") for r in rows if r.get("unit")}
        if all(c.endswith("_pct") or "margin" in c or "return" in c for c in target_y_cols):
            unit_suffix = "%"
        elif len(currencies) == 1:
            curr = next(iter(currencies))
            _, _, pfx, sfx = _currency_scale(str(curr))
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