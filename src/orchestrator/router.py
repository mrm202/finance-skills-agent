"""Lightweight semantic intent router deciding scoped parallel branches and SEC tickers."""

from __future__ import annotations

import re
from dataclasses import dataclass


QUARTER_RE = re.compile(r"\b(20\d{2}-Q[1-4]|Q[1-4])\b", re.IGNORECASE)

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


@dataclass(frozen=True)
class ExecutionPlan:
    selected_branches: list[str]
    fiscal_quarter: str
    cik: str | None
    include_chart: bool
    require_hitl: bool


def route_finance_query(query: str, *, require_hitl: bool = False) -> ExecutionPlan:
    """Classify an analyst prompt into scoped branches without invoking heavyweight models."""
    q = query.lower()

    needs_sql = any(
        kw in q
        for kw in ("arr", "mrr", "nrr", "grr", "churn", "cohort", "gaap", "asc 606", "internal", "saas", "rule of 40")
    )
    needs_web = any(
        kw in q
        for kw in (
            "10-k",
            "10-q",
            "sec",
            "edgar",
            "peer",
            "competitor",
            "visual",
            "earnings",
            *TICKER_TO_CIK.keys(),
        )
    )
    include_chart = any(
        kw in q
        for kw in ("chart", "plot", "graph", "waterfall", "trend", "visual", "plotly")
    )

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
    if cik is None and needs_web:
        cik = "0001561550"

    export_hitl = require_hitl or any(kw in q for kw in ("export", "approve", "board pack", "send to cfo"))

    return ExecutionPlan(
        selected_branches=branches,
        fiscal_quarter=fiscal_quarter,
        cik=cik,
        include_chart=include_chart,
        require_hitl=export_hitl,
    )
