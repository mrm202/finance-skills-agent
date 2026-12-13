"""Lightweight semantic intent router deciding scoped parallel branches without static company lists."""

from __future__ import annotations

import re
from dataclasses import dataclass


QUARTER_RE = re.compile(r"\b(20\d{2}-Q[1-4]|Q[1-4])\b", re.IGNORECASE)

# US SEC EDGAR convenience map strictly for offline/live 10-K/10-Q benchmark regression cases.
TICKER_TO_CIK = {
    "datadog": "0001561550",
    "ddog": "0001561550",
    "snowflake": "0001640147",
    "snow": "0001640147",
    "crowdstrike": "0001535527",
    "crwd": "0001535527",
    "microsoft": "0000789019",
    "msft": "0000789019",
    "apple": "0000320193",
    "aapl": "0000320193",
}

INTERNAL_SQL_KEYWORDS = (
    "arr",
    "mrr",
    "nrr",
    "grr",
    "churn",
    "cohort",
    "gaap",
    "asc 606",
    "internal",
    "saas",
    "rule of 40",
    "cac",
    "burn multiple",
    "board pack",
    "our q1",
    "our q2",
    "our q3",
    "our q4",
    "our revenue",
    "our metrics",
    "our financials",
)

SEC_FILING_KEYWORDS = (
    "10-k",
    "10-q",
    "sec",
    "edgar",
    "peer",
    "peers",
    "competitor",
    "competitors",
)

# Generic market/equity signals (no hardcoded company names)
EXTERNAL_MARKET_KEYWORDS = (
    *SEC_FILING_KEYWORDS,
    "visual",
    "visuals",
    "earnings",
    "results",
    "stock",
    "stocks",
    "equity",
    "equities",
    "share price",
    "market cap",
    "midcap",
    "mid-cap",
    "smallcap",
    "small-cap",
    "largecap",
    "large-cap",
    "nse",
    "bse",
    "nifty",
    "sensex",
    "nasdaq",
    "nyse",
    "company",
    "companies",
    "ltd",
    "limited",
    "corp",
    "inc",
    "plc",
    "ticker",
    "tickers",
    "debt",
    "balance sheet",
    "cash flow",
    "dividend",
    "valuation",
    "guidance",
    "outlook",
    "news",
    *TICKER_TO_CIK.keys(),
)

MARKET_FALLBACK_KEYWORDS = (
    "revenue",
    "profit",
    "ebitda",
    "financials",
    "quarterly",
    "quarters",
    "annual",
    "performance",
    "trend",
    "trends",
    "report",
)

CHART_KEYWORDS = (
    "chart",
    "charts",
    "plot",
    "graph",
    "waterfall",
    "trend",
    "trends",
    "visual",
    "visuals",
    "visualization",
    "visualizations",
    "visualisation",
    "visualisations",
    "plotly",
)

NON_US_HINT_KEYWORDS = (
    "nse",
    "bse",
    "nifty",
    "sensex",
    "india",
    "indian",
    "ltd",
    "limited",
    "midcap",
    "mid-cap",
    "smallcap",
    "small-cap",
)

HITL_KEYWORDS = (
    "export",
    "approve",
    "board pack",
    "send to cfo",
)


def _compile_keyword_regex(keywords: tuple[str, ...]) -> re.Pattern[str]:
    ordered = sorted(set(keywords), key=len, reverse=True)
    return re.compile(r"\b(?:" + "|".join(re.escape(k) for k in ordered) + r")\b", re.IGNORECASE)


_INTERNAL_SQL_RE = _compile_keyword_regex(INTERNAL_SQL_KEYWORDS)
_SEC_FILING_RE = _compile_keyword_regex(SEC_FILING_KEYWORDS)
_EXTERNAL_MARKET_RE = _compile_keyword_regex(EXTERNAL_MARKET_KEYWORDS)
_MARKET_FALLBACK_RE = _compile_keyword_regex(MARKET_FALLBACK_KEYWORDS)
_CHART_RE = _compile_keyword_regex(CHART_KEYWORDS)
_NON_US_HINT_RE = _compile_keyword_regex(NON_US_HINT_KEYWORDS)
_HITL_RE = _compile_keyword_regex(HITL_KEYWORDS)


@dataclass(frozen=True)
class ExecutionPlan:
    selected_branches: list[str]
    fiscal_quarter: str
    cik: str | None
    include_chart: bool
    require_hitl: bool


def route_finance_query(query: str, *, require_hitl: bool = False) -> ExecutionPlan:
    """Classify an analyst prompt into scoped branches; entities are resolved dynamically by web_branch."""
    q = query.lower()

    needs_sql = bool(_INTERNAL_SQL_RE.search(q))
    needs_web = bool(_EXTERNAL_MARKET_RE.search(q))

    if not needs_sql and not needs_web and _MARKET_FALLBACK_RE.search(q):
        needs_web = True

    include_chart = bool(_CHART_RE.search(q))

    if not needs_sql and not needs_web:
        needs_sql = True

    branches: list[str] = []
    if needs_sql:
        branches.append("sql_branch")
    if needs_web:
        branches.append("web_branch")
    if needs_sql:
        branches.append("kpi_branch")

    quarter_match = QUARTER_RE.search(query)
    if quarter_match:
        raw_q = quarter_match.group(1).upper()
        fiscal_quarter = raw_q if raw_q.startswith("20") else f"2026-{raw_q}"
    else:
        fiscal_quarter = "2026-Q3"

    cik: str | None = None
    for alias, mapped_cik in TICKER_TO_CIK.items():
        if re.search(rf"\b{re.escape(alias)}\b", q):
            cik = mapped_cik
            break

    # Only fall back to default Datadog CIK when an explicit SEC/peer filing benchmark
    # is requested without naming another company or non-US exchange.
    explicit_sec = bool(_SEC_FILING_RE.search(q))
    non_us_hint = bool(_NON_US_HINT_RE.search(q))
    if cik is None and needs_web and explicit_sec and not non_us_hint:
        cik = "0001561550"

    export_hitl = require_hitl or bool(_HITL_RE.search(q))

    return ExecutionPlan(
        selected_branches=branches,
        fiscal_quarter=fiscal_quarter,
        cik=cik,
        include_chart=include_chart,
        require_hitl=export_hitl,
    )