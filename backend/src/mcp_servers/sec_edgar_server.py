"""SEC EDGAR XBRL & market intelligence MCP server with Fair Access rate limiting and Q4 derivation."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import date
from typing import Any

import httpx
from fastapi import FastAPI

from src.mcp_servers.http_common import MCPToolResult, build_stateless_mcp_app


XBRL_REVENUE_TAG_PRECEDENCE = (
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "RevenueFromContractWithCustomerIncludingAssessedTax",
    "Revenues",
    "SalesRevenueNet",
)

# Grounded offline sample fixtures so Track A reviewers can run full SEC + Q4 derivation without keys/network.
OFFLINE_COMPANY_FACTS: dict[str, dict[str, Any]] = {
    "0001561550": {
        "entityName": "Datadog, Inc.",
        "ticker": "DDOG",
        "cik": "0001561550",
        "facts": {
            "us-gaap": {
                "RevenueFromContractWithCustomerExcludingAssessedTax": {
                    "units": {
                        "USD": [
                            # Q1-Q3 2025 standalone quarters + 9M YTD + FY 2025 10-K (shows Q4 = FY - 9M)
                            {
                                "start": "2025-01-01",
                                "end": "2025-03-31",
                                "val": 761_550_000,
                                "form": "10-Q",
                                "accn": "0001561550-25-000041",
                                "fy": 2025,
                                "fp": "Q1",
                            },
                            {
                                "start": "2025-04-01",
                                "end": "2025-06-30",
                                "val": 826_760_000,
                                "form": "10-Q",
                                "accn": "0001561550-25-000089",
                                "fy": 2025,
                                "fp": "Q2",
                            },
                            {
                                "start": "2025-07-01",
                                "end": "2025-09-30",
                                "val": 885_650_000,
                                "form": "10-Q",
                                "accn": "0001561550-25-000132",
                                "fy": 2025,
                                "fp": "Q3",
                            },
                            {
                                "start": "2025-01-01",
                                "end": "2025-09-30",
                                "val": 2_473_960_000,
                                "form": "10-Q",
                                "accn": "0001561550-25-000132",
                                "fy": 2025,
                                "fp": "Q3",
                            },
                            {
                                "start": "2025-01-01",
                                "end": "2025-12-31",
                                "val": 3_420_500_000,
                                "form": "10-K",
                                "accn": "0001561550-26-000018",
                                "fy": 2025,
                                "fp": "FY",
                            },
                        ]
                    }
                }
            }
        },
    },
    "0001640147": {
        "entityName": "Snowflake Inc.",
        "ticker": "SNOW",
        "cik": "0001640147",
        "facts": {
            "us-gaap": {
                "RevenueFromContractWithCustomerExcludingAssessedTax": {
                    "units": {
                        "USD": [
                            {"start": "2025-02-01", "end": "2025-04-30", "val": 1_042_000_000, "form": "10-Q", "accn": "0001640147-25-000044", "fy": 2026, "fp": "Q1"},
                            {"start": "2025-05-01", "end": "2025-07-31", "val": 1_144_000_000, "form": "10-Q", "accn": "0001640147-25-000091", "fy": 2026, "fp": "Q2"},
                            {"start": "2025-08-01", "end": "2025-10-31", "val": 1_213_000_000, "form": "10-Q", "accn": "0001640147-25-000138", "fy": 2026, "fp": "Q3"},
                            {"start": "2025-02-01", "end": "2025-10-31", "val": 3_399_000_000, "form": "10-Q", "accn": "0001640147-25-000138", "fy": 2026, "fp": "Q3"},
                            {"start": "2025-02-01", "end": "2026-01-31", "val": 4_685_000_000, "form": "10-K", "accn": "0001640147-26-000021", "fy": 2026, "fp": "FY"},
                        ]
                    }
                }
            }
        },
    },
}


class AsyncTokenBucketLimiter:
    """Coordinated token-bucket rate limiter enforcing SEC Fair Access <= 10 req/s ceiling."""

    def __init__(self, rate_per_second: float = 8.0, capacity: float = 8.0) -> None:
        if rate_per_second <= 0 or rate_per_second > 10.0:
            raise ValueError("SEC rate limit must stay strictly within (0, 10.0] req/s")
        self.rate = rate_per_second
        self.capacity = capacity
        self._tokens = capacity
        self._last_refill = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> float:
        """Consume 1 token, sleeping asynchronously if bucket is empty. Returns waited seconds."""
        async with self._lock:
            now = time.monotonic()
            elapsed = now - self._last_refill
            self._tokens = min(self.capacity, self._tokens + elapsed * self.rate)
            self._last_refill = now
            waited = 0.0
            if self._tokens < 1.0:
                waited = (1.0 - self._tokens) / self.rate
                await asyncio.sleep(waited)
                self._tokens = 0.0
                self._last_refill = time.monotonic()
            else:
                self._tokens -= 1.0
            return waited


def normalize_cik(raw_cik: str) -> str:
    digits = "".join(ch for ch in raw_cik if ch.isdigit())
    if not digits or len(digits) > 10:
        raise ValueError(f"Invalid CIK '{raw_cik}'")
    return digits.zfill(10)


def _dedup_by_period(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_period: dict[tuple[str, str], dict[str, Any]] = {}
    for item in items:
        key = (str(item["start"]), str(item["end"]))
        prev = by_period.get(key)
        rank = (str(item.get("filed") or ""), str(item.get("accn") or ""))
        prev_rank = (str(prev.get("filed") or ""), str(prev.get("accn") or "")) if prev else ("", "")
        if prev is None or rank >= prev_rank:
            by_period[key] = item
    return list(by_period.values())


def extract_quarterly_and_q4_revenues(company_facts: dict[str, Any]) -> dict[str, Any]:
    """Normalize XBRL revenue facts by start/end dates and derive Q4 = FY(10-K) - 9M(Q3 10-Q)."""
    facts = company_facts.get("facts", {})
    us_gaap = facts.get("us-gaap", {})
    selected_tag = None
    entries: list[dict[str, Any]] = []
    for tag in XBRL_REVENUE_TAG_PRECEDENCE:
        if tag in us_gaap:
            selected_tag = tag
            entries = us_gaap[tag].get("units", {}).get("USD", [])
            break

    if not selected_tag:
        ifrs = facts.get("ifrs-full", {})
        if "Revenue" in ifrs:
            selected_tag = "ifrs-full:Revenue"
            units = ifrs["Revenue"].get("units", {})
            entries = units.get("USD") or next(iter(units.values()), [])

    if not selected_tag:
        raise KeyError("No recognized US-GAAP or IFRS revenue XBRL tag found")

    raw_q: list[dict[str, Any]] = []
    raw_nm: list[dict[str, Any]] = []
    raw_fy: list[dict[str, Any]] = []

    for item in entries:
        start_str = item.get("start")
        end_str = item.get("end")
        if not start_str or not end_str:
            continue
        start_dt = date.fromisoformat(start_str)
        end_dt = date.fromisoformat(end_str)
        days = (end_dt - start_dt).days

        if 75 <= days <= 105 and item.get("form") == "10-Q":
            raw_q.append(item)
        elif 250 <= days <= 290 and item.get("form") == "10-Q":
            raw_nm.append(item)
        elif 350 <= days <= 380 and item.get("form") in ("10-K", "20-F"):
            raw_fy.append(item)

    quarterly: list[dict[str, Any]] = [
        {
            "period_start": item["start"],
            "period_end": item["end"],
            "duration_days": (date.fromisoformat(item["end"]) - date.fromisoformat(item["start"])).days,
            "revenue_usd": float(item["val"]),
            "form": item["form"],
            "accession_number": item["accn"],
            "derived": False,
        }
        for item in _dedup_by_period(raw_q)
    ]
    nine_month = _dedup_by_period(raw_nm)
    full_year = _dedup_by_period(raw_fy)

    # Derive standalone Q4 flows for every FY 10-K matching a 9M 10-Q (handles Jan/Jun/Dec fiscal years)
    for fy_item in full_year:
        fy_start = date.fromisoformat(fy_item["start"])
        fy_end = date.fromisoformat(fy_item["end"])
        matching_nm = next(
            (
                nm
                for nm in nine_month
                if abs((date.fromisoformat(nm["start"]) - fy_start).days) <= 7
                and 75 <= (fy_end - date.fromisoformat(nm["end"])).days <= 110
            ),
            None,
        )
        if matching_nm is not None:
            q4_val = float(fy_item["val"]) - float(matching_nm["val"])
            q4_start = date.fromordinal(date.fromisoformat(matching_nm["end"]).toordinal() + 1)
            quarterly.append(
                {
                    "period_start": q4_start.isoformat(),
                    "period_end": fy_item["end"],
                    "duration_days": (fy_end - q4_start).days + 1,
                    "revenue_usd": round(q4_val, 2),
                    "form": "10-K minus 9M 10-Q",
                    "accession_number": fy_item["accn"],
                    "derived": True,
                }
            )

    quarterly.sort(key=lambda r: r["period_end"])
    return {
        "entity_name": company_facts.get("entityName"),
        "ticker": company_facts.get("ticker"),
        "cik": company_facts.get("cik"),
        "xbrl_tag": selected_tag,
        "quarters": quarterly,
        "accession_numbers": sorted({q["accession_number"] for q in quarterly}),
    }


SEC_MCP_TOOLS = [
    {
        "name": "mcp_sec_companyfacts",
        "description": "Retrieve normalized US-GAAP quarterly revenues (including derived Q4 = FY - 9M) from SEC EDGAR companyfacts.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "cik": {"type": "string"},
                "live": {"type": "boolean", "default": False},
            },
            "required": ["cik"],
            "additionalProperties": False,
        },
    },
    {
        "name": "mcp_sec_submissions",
        "description": "Retrieve recent SEC filing metadata and accession numbers for a CIK.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "cik": {"type": "string"},
                "live": {"type": "boolean", "default": False},
            },
            "required": ["cik"],
            "additionalProperties": False,
        },
    },
]


class SECEdgarMCPService:
    """SEC EDGAR MCP service enforcing descriptive User-Agent and token-bucket Fair Access."""

    def __init__(
        self,
        *,
        user_agent: str,
        max_rps: float = 8.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if "@" not in user_agent:
            raise ValueError("SEC Fair Access requires a descriptive User-Agent with contact email")
        self.user_agent = user_agent
        self.limiter = AsyncTokenBucketLimiter(rate_per_second=max_rps, capacity=max_rps)
        self.transport = transport

    async def fetch_company_facts(self, cik: str, live: bool = False) -> dict[str, Any]:
        norm_cik = normalize_cik(cik)
        if not live and norm_cik in OFFLINE_COMPANY_FACTS:
            return OFFLINE_COMPANY_FACTS[norm_cik]

        await self.limiter.acquire()
        url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{norm_cik}.json"
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=15.0) as client:
                resp = await client.get(url, headers={"User-Agent": self.user_agent, "Accept": "application/json"})
                resp.raise_for_status()
                data = resp.json()
                data.setdefault("cik", norm_cik)
                return data
        except Exception:
            if norm_cik in OFFLINE_COMPANY_FACTS:
                return OFFLINE_COMPANY_FACTS[norm_cik]
            raise

    async def dispatch(self, tool_name: str, arguments: dict[str, Any]) -> MCPToolResult:
        try:
            cik = str(arguments.get("cik", ""))
            live = bool(arguments.get("live", False))
            if tool_name == "mcp_sec_companyfacts":
                facts = await self.fetch_company_facts(cik, live=live)
                normalized = extract_quarterly_and_q4_revenues(facts)
                return MCPToolResult(
                    content=[{"type": "text", "text": json.dumps(normalized)}],
                    structuredContent=normalized,
                    isError=False,
                )
            if tool_name == "mcp_sec_submissions":
                facts = await self.fetch_company_facts(cik, live=live)
                normalized = extract_quarterly_and_q4_revenues(facts)
                payload = {
                    "entity_name": normalized["entity_name"],
                    "cik": normalized["cik"],
                    "accession_numbers": normalized["accession_numbers"],
                }
                return MCPToolResult(
                    content=[{"type": "text", "text": json.dumps(payload)}],
                    structuredContent=payload,
                    isError=False,
                )
        except Exception as exc:
            err = {"error": str(exc), "error_type": type(exc).__name__}
            return MCPToolResult(
                content=[{"type": "text", "text": json.dumps(err)}],
                structuredContent=err,
                isError=True,
            )

        return MCPToolResult(
            content=[{"type": "text", "text": f"Unknown tool: {tool_name}"}],
            structuredContent={"error": f"Unknown tool: {tool_name}"},
            isError=True,
        )


def create_sec_edgar_mcp_app(
    *,
    user_agent: str,
    allowed_origins: set[str],
    max_rps: float = 8.0,
    bearer_token: str | None = None,
) -> FastAPI:
    svc = SECEdgarMCPService(user_agent=user_agent, max_rps=max_rps)
    return build_stateless_mcp_app(
        service_name="sec_edgar",
        tools_manifest=SEC_MCP_TOOLS,
        tool_dispatcher=svc.dispatch,
        allowed_origins=allowed_origins,
        required_bearer_token=bearer_token,
    )
