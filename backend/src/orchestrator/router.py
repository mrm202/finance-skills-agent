"""Structured-output LLM semantic router with cross-contamination-safe deterministic fallback."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Literal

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
        "Get", "List", "Give", "Find", "What", "How", "Why", "Which", "Who", "Where", "When", "Can", "Could",
        "Would", "Should", "Will", "Please", "Tell", "Recommend", "Better", "Best", "Worst", "Bank", "Banks",
        "Stock", "Price", "Prices", "Share", "Shares", "Valuation", "Momentum", "Comparing", "Invest",
        "Buying", "Buy", "Sell", "Hold", "Top", "Internal", "Enterprise",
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
        "LSE", "India", "Indian", "Global", "Companies", "Stocks", "Stockes", "Results", "Performance",
        "Visualisation", "Visualisations", "Visualization", "Visualizations",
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

    scope: Literal["internal", "external", "blended", "ambiguous"]
    fiscal_quarters: list[str] = Field(default_factory=list)
    external_entities: list[str] = Field(default_factory=list)
    needs_sec_filing: bool = False
    needs_clarification: bool = False
    include_chart: bool = False
    require_hitl: bool = False


_EXPLICIT_LISTING_RE = re.compile(
    r"\b(?:NSE|BSE|NYSE|NASDAQ|NSI|LSE|India|Indian|US|USA|INR|USD|ADR|ADRs|"
    r"HDFCBANK|ICICIBANK|HDFCLIFE|HDFCAMC|ICICIGI|ICICIPRULI|TCS|TATAMOTORS|TATASTEEL|"
    r"INFY|WIPRO|HDB|IBN)\b|\.(?:NS|BO|L)\b",
    re.IGNORECASE,
)
_AMBIGUOUS_DUAL_OR_GROUP_RE = re.compile(
    r"\b(hdfc|icici|tata|adani|bajaj|mahindra|birla|infosys|wipro|kotak)\b",
    re.IGNORECASE,
)
_INVESTMENT_ADVICE_RE = re.compile(
    r"\b(?:should\s+i\s+buy|which\s+(?:one|stock|bank|company)?\s*(?:to|should\s+i)\s*buy|"
    r"worth\s+buying|better\s+buy|recommend(?:ation)?\s+(?:to\s+)?buy|invest\s+in)\b",
    re.IGNORECASE,
)
_METRIC_OR_HORIZON_RE = re.compile(
    r"\b(?:momentum|price|prices|share\s+price|return|returns|fundamental|fundamentals|"
    r"valuation|p/e|pe\s+ratio|revenue|profit|net\s+income|ebitda|quarter|quarters|"
    r"6q|1y|2y|52-week|dividend|growth|debt|cash\s+flow)\b",
    re.IGNORECASE,
)


def detect_clarification_needed(
    query: str,
    *,
    scope: str,
    prior_turns: list[dict[str, Any]] | None = None,
    external_entities: list[str] | None = None,
    cik: str | None = None,
    needs_sec_filing: bool = False,
) -> list[dict[str, Any]]:
    """Return structured clarifying questions instead of falling back to unrelated defaults."""
    if prior_turns:
        last_turn = prior_turns[-1]
        if last_turn.get("resolved_symbols"):
            return []
        if last_turn.get("clarification_asked"):
            # Only bypass re-asking if the user's latest turn actually supplied clarification
            tail_reply = query.rsplit("|", 1)[-1].strip() if "|" in query else query
            has_clarification_answer = bool(
                _EXPLICIT_LISTING_RE.search(tail_reply)
                or _METRIC_OR_HORIZON_RE.search(tail_reply)
                or _INTERNAL_OWNERSHIP_RE.search(tail_reply)
                or _INTERNAL_METRIC_RE.search(tail_reply)
                or _NON_US_HINT_RE.search(tail_reply)
                or _SEC_FILING_RE.search(tail_reply)
                or _detect_proper_entities(tail_reply)
                or _resolve_known_cik(tail_reply, [])
            )
            if has_clarification_answer:
                return []

    has_prior_entities = bool(
        prior_turns
        and any(
            t.get("external_entities") or t.get("resolved_symbols")
            for t in prior_turns
        )
    )
    has_entities = bool(external_entities) or bool(cik) or has_prior_entities
    has_explicit_listing = bool(_EXPLICIT_LISTING_RE.search(query))
    ambig_entities = list(
        dict.fromkeys(m.lower() for m in _AMBIGUOUS_DUAL_OR_GROUP_RE.findall(query))
    )
    is_buy_advice = bool(_INVESTMENT_ADVICE_RE.search(query))
    has_metric_lens = bool(_METRIC_OR_HORIZON_RE.search(query))

    questions: list[dict[str, Any]] = []

    # 1. Completely ambiguous/unrecognized scope -> ask instead of defaulting to internal SaaS
    if scope == "ambiguous":
        questions.append(
            {
                "id": "scope_choice",
                "question": "Which data scope or entities should I analyze instead of guessing?",
                "options": [
                    {
                        "label": "Internal SaaS Metrics (2026-Q3 ARR, NRR, GRR & segment churn)",
                        "reply": "Calculate our 2026-Q3 internal SaaS ARR, NRR, GRR, GAAP revenue, and segment KPIs with an ARR waterfall chart",
                    },
                    {
                        "label": "Indian Equities (NSE Large-Cap / Bank Comparison in ₹)",
                        "reply": "Top 5 NSE largecap companies quarterly revenue, net profit, and 1Y price momentum with charts",
                    },
                    {
                        "label": "Compare HDFC Bank vs ICICI Bank on NSE (HDFCBANK.NS vs ICICIBANK.NS)",
                        "reply": "Compare HDFCBANK.NS and ICICIBANK.NS on NSE (INR): 6-quarter fundamentals, 1-year share price momentum, and risk trade-offs",
                    },
                    {
                        "label": "US Public Equities / SEC EDGAR Filings (10-K / 10-Q)",
                        "reply": "Compare Datadog (DDOG) and Snowflake (SNOW) SEC 10-K/10-Q quarterly revenue trends",
                    },
                ],
            }
        )
        if ambig_entities and not has_explicit_listing:
            joined = ", ".join(e.upper() for e in ambig_entities)
            questions.append(
                {
                    "id": "listing_scope",
                    "question": f"Which exchange should I use for {joined}?",
                    "options": [
                        {
                            "label": f"{joined} — Primary NSE India listings (.NS in ₹)",
                            "reply": f"{query.strip()} — use primary NSE India (.NS, INR) flagship companies and compare 6Q fundamentals + 1Y price momentum",
                        },
                        {
                            "label": f"{joined} — US / NYSE ADR listings (USD $)",
                            "reply": f"{query.strip()} — use US / NYSE ADR (USD) listings and compare fundamentals + 1Y price momentum",
                        },
                    ],
                }
            )
        return questions

    if scope not in ("external", "blended"):
        return []

    # 2. Ambiguous dual-listed / multi-subsidiary corporate groups (e.g., HDFC, ICICI, Tata)
    if ambig_entities and not has_explicit_listing:
        if "hdfc" in ambig_entities and "icici" in ambig_entities:
            options = [
                {
                    "label": "HDFC Bank & ICICI Bank — NSE India (HDFCBANK.NS vs ICICIBANK.NS in ₹)",
                    "reply": "Compare HDFCBANK.NS and ICICIBANK.NS on NSE (INR): 6-quarter fundamentals, 1-year share price momentum, and risk/valuation trade-offs",
                },
                {
                    "label": "HDFC Bank & ICICI Bank — NYSE ADRs (HDB vs IBN in $)",
                    "reply": "Compare HDB and IBN NYSE ADRs (USD): quarterly fundamentals, 1-year share price momentum, and risk/valuation trade-offs",
                },
                {
                    "label": "HDFC Life & ICICI Lombard — NSE Insurance (HDFCLIFE.NS vs ICICIGI.NS in ₹)",
                    "reply": "Compare HDFCLIFE.NS and ICICIGI.NS on NSE (INR): fundamentals and 1-year share price momentum",
                },
            ]
        else:
            joined = ", ".join(e.upper() for e in ambig_entities)
            options = [
                {
                    "label": f"{joined} — Primary NSE India listings (.NS in ₹)",
                    "reply": f"{query.strip()} — use primary NSE India (.NS, INR) flagship companies and compare 6Q fundamentals + 1Y price momentum",
                },
                {
                    "label": f"{joined} — US / NYSE ADR listings (USD $)",
                    "reply": f"{query.strip()} — use US / NYSE ADR (USD) listings and compare fundamentals + 1Y price momentum",
                },
            ]
        questions.append(
            {
                "id": "listing_scope",
                "question": "Which market listing / group entities should I analyze instead of guessing?",
                "options": options,
            }
        )
    elif needs_sec_filing and not has_entities:
        # 3. SEC 10-K/10-Q query named NO company -> ask instead of falling back to Datadog (0001561550)
        questions.append(
            {
                "id": "sec_entity",
                "question": "Which public company's SEC EDGAR 10-K / 10-Q filings should I analyze instead of guessing?",
                "options": [
                    {
                        "label": "Datadog (DDOG — CIK 0001561550)",
                        "reply": f"{query.strip()} — specifically for Datadog (DDOG)",
                    },
                    {
                        "label": "Snowflake (SNOW — CIK 0001640147)",
                        "reply": f"{query.strip()} — specifically for Snowflake (SNOW)",
                    },
                    {
                        "label": "Apple (AAPL — CIK 0000320193)",
                        "reply": f"{query.strip()} — specifically for Apple (AAPL)",
                    },
                ],
            }
        )
    elif not has_entities and not has_explicit_listing:
        # 4. Generic external query with neither companies nor market/exchange (e.g., "which stock should i buy?")
        questions.append(
            {
                "id": "market_target",
                "question": "Which market exchange or specific companies/tickers should I compare?",
                "options": [
                    {
                        "label": "Top 5 NSE India Large-Cap Companies (₹ INR)",
                        "reply": "Analyze top 5 NSE largecap companies across 6 quarters revenue, net profit, and 1Y price momentum with charts",
                    },
                    {
                        "label": "HDFC Bank vs ICICI Bank on NSE (HDFCBANK.NS vs ICICIBANK.NS)",
                        "reply": "Compare HDFCBANK.NS and ICICIBANK.NS on NSE (INR): 6-quarter fundamentals and 1-year price momentum",
                    },
                    {
                        "label": "Compare Datadog (DDOG) vs Snowflake (SNOW) on US Market ($ USD)",
                        "reply": "Compare Datadog (DDOG) and Snowflake (SNOW) quarterly revenue, profitability, and 1Y price momentum",
                    },
                ],
            }
        )

    if is_buy_advice and not has_metric_lens:
        questions.append(
            {
                "id": "evaluation_lens",
                "question": "What comparison lens should I prioritize? (I provide factual data & risk trade-offs, not personalized buy/sell advice.)",
                "options": [
                    {
                        "label": "Full scorecard (6Q fundamentals + 1Y price momentum)",
                        "reply": "Use NSE primary listings (.NS, INR) and compare 6-quarter revenue/net profit + 1-year share price momentum",
                    },
                    {
                        "label": "Share price momentum & 52-week trend only",
                        "reply": "Compare 1-year share price momentum and 52-week high/low performance on NSE (.NS, INR)",
                    },
                    {
                        "label": "Quarterly fundamentals & profit margins",
                        "reply": "Compare 6-quarter revenue, net income, and operating profitability on NSE (.NS, INR)",
                    },
                ],
            }
        )

    return questions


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
    clarification_questions: list[dict[str, Any]] = field(default_factory=list)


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
    clarification_questions: list[dict[str, Any]] | None = None,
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

    return ExecutionPlan(
        selected_branches=branches,
        fiscal_quarter=quarters[-1],
        fiscal_quarters=quarters,
        external_entities=decision.external_entities,
        cik=cik,
        include_chart=decision.include_chart or bool(_CHART_RE.search(query)),
        require_hitl=force_hitl or decision.require_hitl,
        router_mode=router_mode,
        clarification_questions=list(clarification_questions or []),
    )


_FOLLOWUP_CUE_RE = re.compile(
    r"\b(what about|how about|why|break\s*(?:it|that)?\s*down|drill\s*down|instead|"
    r"compare\s+(?:it|that|them|those|share|price|momentum|valuation|fundamentals)|"
    r"vs\.?\s+(?:it|that|them)|also|follow[\s-]?up|momentum|share\s+prices?|valuation|"
    r"explain\s+(?:that|it|why)|plot\s+(?:it|that)|chart\s+(?:it|that)|"
    r"same\s+(?:for|in)|prior\s+quarter|earlier\s+quarter|those\s+metrics|that\s+number)\b",
    re.IGNORECASE,
)


def _apply_followup_context(
    query: str,
    *,
    prior_turns: list[dict[str, Any]] | None,
) -> tuple[bool, bool, list[str], list[str], bool]:
    """Infer whether a short/elliptical query inherits entities/branches from the last turn."""
    if not prior_turns:
        return False, False, [], [], False

    last_turn = prior_turns[-1]
    prev_branches = [str(b) for b in (last_turn.get("selected_branches") or [])]
    prev_entities = [str(e) for e in (last_turn.get("external_entities") or [])]
    prev_quarter = str(last_turn.get("fiscal_quarter") or "").strip()

    prev_had_sql = "sql_branch" in prev_branches
    prev_had_web = "web_branch" in prev_branches
    default_quarters = [prev_quarter] if prev_quarter else []

    if last_turn.get("clarification_asked"):
        return prev_had_sql, prev_had_web or True, prev_entities, default_quarters, True

    stripped = query.strip()
    is_short_quarter_only = bool(QUARTER_RE.search(stripped)) and len(stripped.split()) <= 7
    has_cue = bool(_FOLLOWUP_CUE_RE.search(stripped)) or is_short_quarter_only
    if not has_cue:
        return False, False, [], [], False

    return prev_had_sql, prev_had_web, prev_entities, default_quarters, True


def _build_clarified_query(
    query: str,
    prior_turns: list[dict[str, Any]] | None,
) -> str:
    """Preserve the original ambiguous question across 1+ clarification turns."""
    if not prior_turns or not prior_turns[-1].get("clarification_asked"):
        return query
    origin_query = ""
    for turn in reversed(prior_turns):
        if turn.get("clarification_asked"):
            candidate = str(turn.get("query") or "").strip()
            if candidate:
                origin_query = candidate
        else:
            break
    if not origin_query or origin_query.lower() == query.strip().lower():
        return query
    return f"{origin_query} | {query}"


def route_finance_query(
    query: str,
    *,
    require_hitl: bool = False,
    prior_turns: list[dict[str, Any]] | None = None,
) -> ExecutionPlan:
    """Cross-contamination-safe deterministic router (offline mode & LLM router fallback)."""
    effective_query = _build_clarified_query(query, prior_turns)
    q = effective_query.lower()
    has_ownership = bool(_INTERNAL_OWNERSHIP_RE.search(q))
    has_strong_internal = bool(_INTERNAL_METRIC_RE.search(q))
    has_generic_saas = bool(_GENERIC_SAAS_RE.search(q))
    has_external_kw = bool(_EXTERNAL_MARKET_RE.search(q))
    has_compare = bool(COMPARE_AGAINST_RE.search(q))
    ambig_group_matches = [m.upper() for m in _AMBIGUOUS_DUAL_OR_GROUP_RE.findall(effective_query)]
    proper_entities = (
        []
        if (has_ownership and not has_compare and not has_external_kw and not ambig_group_matches)
        else _detect_proper_entities(effective_query)
    )
    for grp in ambig_group_matches:
        if grp not in [e.upper() for e in proper_entities]:
            proper_entities.append(grp)

    # Known/detected public company or investment-buy intent -> external market scope
    looks_external_company = (
        has_external_kw
        or bool(proper_entities)
        or bool(_INVESTMENT_ADVICE_RE.search(q))
    )

    prev_sql, prev_web, prev_entities, prev_quarters, is_followup = _apply_followup_context(
        query,
        prior_turns=prior_turns,
    )

    needs_sql = (
        has_ownership
        or (has_strong_internal and (not looks_external_company or has_compare))
        or (has_generic_saas and not looks_external_company)
    )
    needs_web = looks_external_company or (not needs_sql and bool(_MARKET_FALLBACK_RE.search(q)))

    explicit_new_external = bool(proper_entities) and not has_compare and not has_ownership
    explicit_internal_only = has_ownership and not has_compare and not looks_external_company
    if is_followup:
        # Elliptical follow-ups inherit prior thread entities/branches unless user pivots cleanly.
        if not explicit_new_external and not explicit_internal_only:
            if not proper_entities and prev_entities:
                proper_entities = list(prev_entities)
            if prev_sql:
                needs_sql = True
            if prev_web and (proper_entities or not needs_sql):
                needs_web = True
        elif explicit_new_external and prev_sql and has_compare:
            needs_sql = True

    quarters = _extract_quarters(query)
    if is_followup and not QUARTER_RE.search(query) and prev_quarters:
        quarters = prev_quarters

    # Never fall back to internal SQL on unrecognized/ambiguous queries — ask instead.
    if not needs_sql and not needs_web:
        scope: Literal["internal", "external", "blended", "ambiguous"] = "ambiguous"
    else:
        scope = "blended" if (needs_sql and needs_web) else "internal" if needs_sql else "external"

    needs_sec = bool(_SEC_FILING_RE.search(q)) or (
        is_followup
        and prev_web
        and not explicit_new_external
        and any(e.lower() in TICKER_TO_CIK for e in proper_entities)
    )
    resolved_cik = _resolve_known_cik(effective_query, proper_entities)

    decision = RouterDecision(
        scope=scope,
        fiscal_quarters=quarters,
        external_entities=proper_entities,
        needs_sec_filing=needs_sec,
        needs_clarification=(scope == "ambiguous"),
        include_chart=bool(_CHART_RE.search(query)),
        require_hitl=bool(HITL_ACTION_RE.search(q)),
    )
    clarifications = detect_clarification_needed(
        effective_query,
        scope=scope,
        prior_turns=prior_turns,
        external_entities=proper_entities,
        cik=resolved_cik,
        needs_sec_filing=needs_sec,
    )
    return _plan_from_decision(
        decision,
        query=effective_query,
        force_hitl=require_hitl,
        router_mode="deterministic",
        clarification_questions=clarifications,
    )


ROUTER_SYSTEM_PROMPT = """You are a financial query intent router. Output ONLY valid JSON matching this schema:
{
  "scope": "internal" | "external" | "blended" | "ambiguous",
  "fiscal_quarters": ["YYYY-Q1", ...],
  "external_entities": ["Company Name or Ticker", ...],
  "needs_sec_filing": true | false,
  "needs_clarification": true | false,
  "include_chart": true | false,
  "require_hitl": true | false
}
Rules:
- "internal": ONLY when clearly asking about the user's own company warehouse metrics (our ARR/MRR/NRR/GRR, internal ASC 606 revenue, Enterprise/Mid-Market segments, board packs).
- "external": Public companies, stock markets, NSE/BSE/US equities, SEC 10-K/10-Q of public companies (e.g., "Analyze Salesforce SaaS GAAP revenue" is EXTERNAL, NOT internal).
- "blended": Explicitly compares internal company metrics against one or more public peers/benchmarks.
- "ambiguous": Use (and set "needs_clarification": true) when it is UNCLEAR whether the user means internal SaaS metrics vs public stocks, OR when no companies/market/criteria are clear. NEVER fall back to "internal" or invent a default company when unsure.
- "fiscal_quarters": Extract ALL quarters mentioned (normalize bare Q1..Q4 to 2026-Q1..2026-Q4). Leave [] if asking for rolling/all quarters or no quarter specified.
- "require_hitl": True ONLY when user explicitly asks to export/send a board pack, report, or deck for approval — NOT for queries about "export revenues" or "board approval of buybacks".
"""


async def aroute_finance_query(
    query: str,
    *,
    require_hitl: bool = False,
    prior_turns: list[dict[str, Any]] | None = None,
    llm_api_key: str | None = None,
    llm_base_url: str = "https://api.openai.com/v1",
    llm_model: str = "gpt-4o-mini",
    llm_fallback_model: str | None = None,
    gateway: ResilientLLMGateway | None = None,
) -> ExecutionPlan:
    """Use a fast structured-output LLM call when configured; fail over cleanly to deterministic routing."""
    if not llm_api_key:
        return route_finance_query(query, require_hitl=require_hitl, prior_turns=prior_turns)

    url = f"{llm_base_url.rstrip('/')}/chat/completions"
    headers = {"Authorization": f"Bearer {llm_api_key}", "Content-Type": "application/json"}
    gw = gateway or ResilientLLMGateway()

    effective_query = _build_clarified_query(query, prior_turns)
    user_prompt = effective_query
    if prior_turns:
        context_lines = []
        for idx, turn in enumerate(prior_turns[-3:], start=1):
            context_lines.append(
                f"Turn {idx}: query={turn.get('query', '')!r}, "
                f"branches={turn.get('selected_branches') or []}, "
                f"entities={turn.get('external_entities') or []}, "
                f"symbols={turn.get('resolved_symbols') or []}, "
                f"currencies={turn.get('currencies') or []}, "
                f"quarter={turn.get('fiscal_quarter') or ''}"
            )
        user_prompt = (
            "ACTIVE CONVERSATION HISTORY:\n"
            + "\n".join(context_lines)
            + f"\n\nCURRENT FOLLOW-UP QUERY:\n{effective_query}\n"
            "Resolve elliptical references (e.g. 'What about Q2?', 'Compare that to Snowflake', "
            "'Break down by segment') using the active conversation history unless the query switches to a standalone new topic."
        )

    async def _invoke(selected_model: str) -> RouterDecision:
        payload = {
            "model": selected_model,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": ROUTER_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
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
        resolved_cik = _resolve_known_cik(effective_query, decision.external_entities)
        effective_scope = "ambiguous" if (decision.needs_clarification or decision.scope == "ambiguous") else decision.scope
        clarifications = detect_clarification_needed(
            effective_query,
            scope=effective_scope,
            prior_turns=prior_turns,
            external_entities=decision.external_entities,
            cik=resolved_cik,
            needs_sec_filing=decision.needs_sec_filing,
        )
        if decision.scope == "ambiguous" and not clarifications:
            return route_finance_query(query, require_hitl=require_hitl, prior_turns=prior_turns)
        return _plan_from_decision(
            decision,
            query=effective_query,
            force_hitl=require_hitl,
            router_mode=f"llm:{llm_model}",
            clarification_questions=clarifications,
        )
    except Exception:
        return route_finance_query(query, require_hitl=require_hitl, prior_turns=prior_turns)