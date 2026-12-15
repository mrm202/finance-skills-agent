"""Structured-output LLM semantic router with cross-contamination-safe deterministic fallback."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Literal

import httpx
from pydantic import BaseModel, Field

from src.orchestrator.llm_gateway import ResilientLLMGateway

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
    "nvidia": "0001045810",
    "nvda": "0001045810",
    "salesforce": "0001108524",
    "crm": "0001108524",
}

# Unambiguously internal ownership / warehouse terms
INTERNAL_OWNERSHIP_KEYWORDS = (
    "internal",
    "our q1",
    "our q2",
    "our q3",
    "our q4",
    "our arr",
    "our mrr",
    "our nrr",
    "our grr",
    "our revenue",
    "our metrics",
    "our financials",
    "our saas",
    "our churn",
    "sem_finance",
    "board pack",
    "warehouse",
)

# Strong internal SaaS operational metrics (only internal unless clearly asking about a public peer)
INTERNAL_METRIC_KEYWORDS = (
    "arr",
    "mrr",
    "nrr",
    "grr",
    "burn multiple",
    "cac payback",
    "rule of 40",
    "asc 606",
    "cohort",
    "waterfall",
)

# Generic terms that must NOT trigger sql_branch on external company queries
GENERIC_SAAS_TERMS = ("gaap", "saas", "churn", "cac")

SEC_FILING_KEYWORDS = (
    "10-k",
    "10-q",
    "20-f",
    "sec",
    "edgar",
    "peer",
    "peers",
    "competitor",
    "competitors",
)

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

# Action-oriented HITL triggers — avoids false triggers on "export revenue" or "board approval"
HITL_ACTION_RE = re.compile(
    r"\b(?:"
    r"export\s+(?:the\s+|this\s+|our\s+|q[1-4]\s+|20\d{2}-q[1-4]\s+)?(?:board\s+pack|brief|report|deck|csv|pdf|summary|saas\b)"
    r"|send\s+to\s+cfo"
    r"|board\s+pack"
    r"|require\s+(?:human\s+)?approval"
    r"|approve\s+(?:and\s+)?(?:export|send|publish)"
    r"|hitl"
    r")\b",
    re.IGNORECASE,
)

# Detects blended comparisons like "Compare 2026-Q2 ARR against Snowflake 10-K"
COMPARE_AGAINST_RE = re.compile(r"\b(?:compare|vs\.?|versus|against|benchmark)\b", re.IGNORECASE)

# Heuristic proper-noun external company detection (e.g. "Salesforce", "ServiceNow")
_NON_ENTITY_PROPER = frozenset(
    {
        "Break", "Segment", "Compare", "Show", "Analyze", "Analyse", "Plot", "Calculate", "Export", "Compute",
        "Get", "List", "Give", "Find", "What", "How", "Why", "Top", "Internal", "Enterprise",
        "Mid-Market", "Mid", "Market", "Subscription", "Professional", "Services", "Revenue", "Profit",
        "Debt", "Growth", "Rule", "GAAP", "SaaS", "ARR", "MRR", "NRR", "GRR", "CAC", "SEC",
        "EDGAR", "EBITDA", "FCF", "USD", "INR", "Q1", "Q2", "Q3", "Q4", "US", "UK", "EU",
        "Generate", "Build", "Create", "Summarize", "Review", "Check", "Explain", "Provide",
        "Gross", "Net", "Margin", "Burn", "Multiple", "Expansion", "Contraction", "Churn",
        "Retention", "Payback", "Starting", "Ending", "Quarterly", "Annual", "Waterfall",
        "Board", "Pack", "Report", "Summary", "Brief", "Chart", "Graph", "Trend", "Trends",
        "Cash", "Flow", "Operating", "Deferred", "Recognized", "Total", "New", "Active",
        "Customer", "Customers", "Cohort", "Cohorts", "Segment", "Segments", "Fiscal",
        "Quarter", "Quarters", "Year", "Month", "Months", "Non", "ASC", "Reg", "Plotly",
        "KPI", "KPIs", "CFO", "CEO", "HITL", "SQL", "API", "NSE", "BSE", "NYSE", "NASDAQ",
        "LSE", "India", "Indian", "Global", "Companies", "Stocks", "Results", "Performance",
        "Financials", "Analysis", "Comparison", "Benchmark", "Peer", "Peers", "Competitor",
        "Competitors",
    }
)


def _compile_keyword_regex(keywords: tuple[str, ...]) -> re.Pattern[str]:
    ordered = sorted(set(keywords), key=len, reverse=True)
    return re.compile(r"\b(?:" + "|".join(re.escape(k) for k in ordered) + r")\b", re.IGNORECASE)


_INTERNAL_OWNERSHIP_RE = _compile_keyword_regex(INTERNAL_OWNERSHIP_KEYWORDS)
_INTERNAL_METRIC_RE = _compile_keyword_regex(INTERNAL_METRIC_KEYWORDS)
_GENERIC_SAAS_RE = _compile_keyword_regex(GENERIC_SAAS_TERMS)
_SEC_FILING_RE = _compile_keyword_regex(SEC_FILING_KEYWORDS)
_EXTERNAL_MARKET_RE = _compile_keyword_regex(EXTERNAL_MARKET_KEYWORDS)
_MARKET_FALLBACK_RE = _compile_keyword_regex(MARKET_FALLBACK_KEYWORDS)
_CHART_RE = _compile_keyword_regex(CHART_KEYWORDS)
_NON_US_HINT_RE = _compile_keyword_regex(NON_US_HINT_KEYWORDS)


class RouterDecision(BaseModel):
    """Schema-validated structured output returned by the LLM semantic router."""

    scope: Literal["internal", "external", "blended"]
    fiscal_quarters: list[str] = Field(default_factory=list)
    external_entities: list[str] = Field(default_factory=list)
    needs_sec_filing: bool = False
    include_chart: bool = False
    require_hitl: bool = False


@dataclass(frozen=True)
class ExecutionPlan:
    selected_branches: list[str]
    fiscal_quarter: str
    cik: str | None
    include_chart: bool
    require_hitl: bool
    fiscal_quarters: list[str] = field(default_factory=list)
    external_entities: list[str] = field(default_factory=list)
    router_mode: str = "deterministic"


def _extract_quarters(query: str) -> list[str]:
    found: list[str] = []
    for raw in QUARTER_RE.findall(query):
        norm = raw.upper() if raw.upper().startswith("20") else f"2026-{raw.upper()}"
        if norm not in found:
            found.append(norm)
    return found


def _detect_proper_entities(query: str) -> list[str]:
    """Identify likely external company names outside sentence-initial verbs and finance acronyms."""
    candidates: list[str] = []
    tokens = re.findall(r"\b[A-Z][A-Za-z0-9&.-]{2,}\b", query)
    for idx, tok in enumerate(tokens):
        if idx == 0 and tok in _NON_ENTITY_PROPER:
            continue
        if tok in _NON_ENTITY_PROPER:
            continue
        if tok not in candidates:
            candidates.append(tok)
    return candidates


def _resolve_known_cik(query: str, entities: list[str]) -> str | None:
    q = query.lower()
    for alias, mapped_cik in TICKER_TO_CIK.items():
        if re.search(rf"\b{re.escape(alias)}\b", q):
            return mapped_cik
    for ent in entities:
        mapped = TICKER_TO_CIK.get(ent.lower().strip())
        if mapped:
            return mapped
    return None


def _plan_from_decision(
    decision: RouterDecision,
    *,
    query: str,
    force_hitl: bool,
    router_mode: str,
) -> ExecutionPlan:
    branches: list[str] = []
    if decision.scope in ("internal", "blended"):
        branches.append("sql_branch")
    if decision.scope in ("external", "blended"):
        branches.append("web_branch")
    if decision.scope in ("internal", "blended"):
        branches.append("kpi_branch")

    quarters = [
        q.upper() if q.upper().startswith("20") else f"2026-{q.upper()}"
        for q in decision.fiscal_quarters
        if QUARTER_RE.fullmatch(q.strip())
    ]
    if not quarters:
        quarters = _extract_quarters(query) or ["2026-Q3"]

    cik = _resolve_known_cik(query, decision.external_entities)
    # Only fall back to default Datadog benchmark if explicit SEC peer request named NO external company
    if (
        cik is None
        and "web_branch" in branches
        and decision.needs_sec_filing
        and not decision.external_entities
        and not _NON_US_HINT_RE.search(query)
    ):
        cik = "0001561550"

    return ExecutionPlan(
        selected_branches=branches,
        fiscal_quarter=quarters[-1],
        fiscal_quarters=quarters,
        external_entities=decision.external_entities,
        cik=cik,
        include_chart=decision.include_chart or bool(_CHART_RE.search(query)),
        require_hitl=force_hitl or decision.require_hitl,
        router_mode=router_mode,
    )


def route_finance_query(query: str, *, require_hitl: bool = False) -> ExecutionPlan:
    """Cross-contamination-safe deterministic router (offline mode & LLM router fallback)."""
    q = query.lower()
    has_ownership = bool(_INTERNAL_OWNERSHIP_RE.search(q))
    has_strong_internal = bool(_INTERNAL_METRIC_RE.search(q))
    has_generic_saas = bool(_GENERIC_SAAS_RE.search(q))
    has_external_kw = bool(_EXTERNAL_MARKET_RE.search(q))
    has_compare = bool(COMPARE_AGAINST_RE.search(q))
    proper_entities = (
        []
        if (has_ownership and not has_compare and not has_external_kw)
        else _detect_proper_entities(query)
    )

    # Known/detected public company without internal ownership cues -> external only
    looks_external_company = has_external_kw or bool(proper_entities)

    needs_sql = (
        has_ownership
        or (has_strong_internal and (not looks_external_company or has_compare))
        or (has_generic_saas and not looks_external_company)
    )
    needs_web = looks_external_company or (not needs_sql and bool(_MARKET_FALLBACK_RE.search(q)))

    if not needs_sql and not needs_web:
        needs_sql = True

    scope: Literal["internal", "external", "blended"] = (
        "blended" if (needs_sql and needs_web) else "internal" if needs_sql else "external"
    )
    decision = RouterDecision(
        scope=scope,
        fiscal_quarters=_extract_quarters(query),
        external_entities=proper_entities,
        needs_sec_filing=bool(_SEC_FILING_RE.search(q)),
        include_chart=bool(_CHART_RE.search(query)),
        require_hitl=bool(HITL_ACTION_RE.search(q)),
    )
    return _plan_from_decision(
        decision,
        query=query,
        force_hitl=require_hitl,
        router_mode="deterministic",
    )


ROUTER_SYSTEM_PROMPT = """You are a financial query intent router. Output ONLY valid JSON matching this schema:
{
  "scope": "internal" | "external" | "blended",
  "fiscal_quarters": ["YYYY-Q1", ...],
  "external_entities": ["Company Name or Ticker", ...],
  "needs_sec_filing": true | false,
  "include_chart": true | false,
  "require_hitl": true | false
}
Rules:
- "internal": ONLY when asking about the user's own company warehouse metrics (our ARR/MRR/NRR/GRR, internal ASC 606 revenue, Enterprise/Mid-Market segments, board packs).
- "external": Public companies, stock markets, NSE/BSE/US equities, SEC 10-K/10-Q of public companies (e.g., "Analyze Salesforce SaaS GAAP revenue" is EXTERNAL, NOT internal).
- "blended": Explicitly compares internal company metrics against one or more public peers/benchmarks.
- "fiscal_quarters": Extract ALL quarters mentioned (normalize bare Q1..Q4 to 2026-Q1..2026-Q4). Leave [] if asking for rolling/all quarters or no quarter specified.
- "require_hitl": True ONLY when user explicitly asks to export/send a board pack, report, or deck for approval — NOT for queries about "export revenues" or "board approval of buybacks".
"""


async def aroute_finance_query(
    query: str,
    *,
    require_hitl: bool = False,
    llm_api_key: str | None = None,
    llm_base_url: str = "https://api.openai.com/v1",
    llm_model: str = "gpt-4o-mini",
    llm_fallback_model: str | None = None,
    gateway: ResilientLLMGateway | None = None,
) -> ExecutionPlan:
    """Use a fast structured-output LLM call when configured; fail over cleanly to deterministic routing."""
    if not llm_api_key:
        return route_finance_query(query, require_hitl=require_hitl)

    url = f"{llm_base_url.rstrip('/')}/chat/completions"
    headers = {"Authorization": f"Bearer {llm_api_key}", "Content-Type": "application/json"}
    gw = gateway or ResilientLLMGateway()

    async def _invoke(selected_model: str) -> RouterDecision:
        payload = {
            "model": selected_model,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": ROUTER_SYSTEM_PROMPT},
                {"role": "user", "content": query},
            ],
        }
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            raw_content = resp.json()["choices"][0]["message"]["content"].strip()
            if raw_content.startswith("```"):
                raw_content = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_content, flags=re.IGNORECASE).strip()
            return RouterDecision.model_validate(json.loads(raw_content))

    try:
        decision = await gw.call_with_resilience(
            primary_model=llm_model,
            fallback_model=llm_fallback_model,
            invoker=_invoke,
        )
        return _plan_from_decision(
            decision,
            query=query,
            force_hitl=require_hitl,
            router_mode=f"llm:{llm_model}",
        )
    except Exception:
        return route_finance_query(query, require_hitl=require_hitl)