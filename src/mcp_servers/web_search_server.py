"""Stateless 2026-07-28 Streamable HTTP MCP server for generic market data & Spotlit financial web search."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

import httpx
from fastapi import FastAPI

from src.mcp_servers.http_common import MCPToolResult, build_stateless_mcp_app
from src.middleware.guardrails import spotlight_untrusted_text
from src.tools.dataset_store import SignedDatasetStore
from src.tools.market_data import (
    fetch_financial_statements,
    fetch_price_history,
    search_market_entities,
)


OFFLINE_FINANCE_INTEL = {
    "datadog": {
        "source": "ir.datadoghq.com",
        "title": "Datadog Q4 & Full Year 2025 Financial Results",
        "snippet": "Datadog reported Q4 2025 GAAP revenue growth driven by enterprise observability consolidation and AI workload adoption.",
        "image_candidates": [],
    },
    "snowflake": {
        "source": "investors.snowflake.com",
        "title": "Snowflake FY2026 Q4 & Full Year Financial Results",
        "snippet": "Snowflake product revenue expanded across Global 2000 accounts with strong NRR stabilization in FY2026.",
        "image_candidates": [],
    },
}

MULTI_PIPE_RE = re.compile(r"(?:\s*\|\s*){2,}")
SINGLE_PIPE_RE = re.compile(r"\s*\|\s*")
WHITESPACE_RE = re.compile(r"\s+")
NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")

NON_US_QUERY_RE = re.compile(
    r"(?:\.(?:ns|bo)\b|\b(?:nse|bse|nifty|sensex|india|indian|inr|crore|crores|ltd|limited|lse|ftse|midcap|smallcap)\b)",
    re.IGNORECASE,
)


WEB_MCP_TOOLS = [
    {
        "name": "mcp_market_resolve_entities",
        "description": "Dynamically resolve any company name to verified ticker symbols (mode='search') or screen equities globally by region, exchange, market_cap_tier, and sector (mode='screen').",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "default": ""},
                "mode": {"type": "string", "enum": ["search", "screen"], "default": "search"},
                "region": {"type": "string"},
                "exchange": {"type": "string"},
                "market_cap_tier": {"type": "string", "enum": ["any", "large", "mid", "small"], "default": "any"},
                "sector": {"type": "string"},
                "limit": {"type": "integer", "default": 10},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "mcp_market_fetch_financials",
        "description": "Fetch standardized quarterly or annual Revenue, Net Income, EBITDA, Operating Income, Total Debt, Cash, and Free Cash Flow for ANY list of global ticker symbols, offloading full frames to SignedDatasetStore.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbols": {"type": "array", "items": {"type": "string"}},
                "period": {"type": "string", "enum": ["quarterly", "annual"], "default": "quarterly"},
                "limit": {"type": "integer", "default": 6},
            },
            "required": ["symbols"],
            "additionalProperties": False,
        },
    },
    {
        "name": "mcp_market_fetch_prices",
        "description": "Fetch OHLCV price history and deterministic return/range metrics for ANY list of global ticker symbols, offloading full frames to SignedDatasetStore.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbols": {"type": "array", "items": {"type": "string"}},
                "range_str": {"type": "string", "default": "1y"},
                "interval": {"type": "string", "default": "1wk"},
            },
            "required": ["symbols"],
            "additionalProperties": False,
        },
    },
    {
        "name": "mcp_tavily_finance_search",
        "description": "Search qualitative financial news, earnings commentary, and investor releases with deduplication and Spotlighting delimiters.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "max_results": {"type": "integer", "default": 5},
                "include_images": {"type": "boolean", "default": False},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "mcp_brave_image_search",
        "description": "Search corporate visuals via Brave safesearch=strict fallback endpoint.",
        "inputSchema": {
            "type": "object",
            "properties": {"query": {"type": "string"}, "count": {"type": "integer", "default": 3}},
            "required": ["query"],
            "additionalProperties": False,
        },
    },
]


def _opt_int(value: Any, default: int) -> int:
    return default if value is None else int(value)


def _clean_scraped_snippet(raw_text: str) -> str:
    text = raw_text or ""
    text = MULTI_PIPE_RE.sub(" · ", text)
    text = SINGLE_PIPE_RE.sub(" · ", text)
    text = text.replace("· . ·", "·").replace(". ·", " ·").replace("· .", ".")
    text = WHITESPACE_RE.sub(" ", text).strip(" ·|-")
    return text


def _content_fingerprint(text: str) -> str:
    norm = NON_ALNUM_RE.sub("", (text or "").lower())[:140]
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


class WebSearchMCPService:
    """Generic global market data primitives + Spotlit Tavily/Brave web intelligence."""

    def __init__(
        self,
        *,
        tavily_api_key: str | None = None,
        brave_api_key: str | None = None,
        dataset_store: SignedDatasetStore | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.tavily_api_key = tavily_api_key
        self.brave_api_key = brave_api_key
        self.dataset_store = dataset_store
        self.transport = transport

    def _offline_match_key(self, query: str) -> str | None:
        q_lower = query.lower()
        if "datadog" in q_lower or "ddog" in q_lower:
            return "datadog"
        if "snowflake" in q_lower or "snow" in q_lower:
            return "snowflake"
        return None

    async def tavily_finance_search(
        self,
        *,
        query: str,
        max_results: int = 5,
        include_images: bool = False,
    ) -> dict[str, Any]:
        # Tavily's topic="finance" heavily skews toward US Yahoo tickers; use "general" for non-US markets.
        is_non_us = bool(NON_US_QUERY_RE.search(query))
        tavily_topic = "general" if is_non_us else "finance"

        live_error: str | None = None
        if self.tavily_api_key:
            try:
                async with httpx.AsyncClient(transport=self.transport, timeout=15.0) as client:
                    resp = await client.post(
                        "https://api.tavily.com/search",
                        json={
                            "api_key": self.tavily_api_key,
                            "query": query,
                            "topic": tavily_topic,
                            "search_depth": "basic",
                            "max_results": min(max(1, max_results) + 2, 10),
                            "include_raw_content": False,
                            "include_images": include_images,
                            "include_image_descriptions": include_images,
                        },
                    )
                    resp.raise_for_status()
                    data = resp.json()

                spotlit: list[dict[str, Any]] = []
                seen_fp: set[str] = set()
                seen_titles: set[str] = set()
                for item in data.get("results", []):
                    title = str(item.get("title") or "").strip()
                    url = str(item.get("url") or "").strip()
                    cleaned = _clean_scraped_snippet(str(item.get("content", "")))
                    fp = _content_fingerprint(cleaned)
                    tkey = NON_ALNUM_RE.sub("", title.lower())[:64]
                    if fp in seen_fp or (tkey and tkey in seen_titles):
                        continue
                    seen_fp.add(fp)
                    if tkey:
                        seen_titles.add(tkey)
                    spotlit.append(
                        {
                            "url": url,
                            "title": title,
                            "spotlit_content": spotlight_untrusted_text(cleaned, source_label=url or "tavily"),
                        }
                    )
                    if len(spotlit) >= max_results:
                        break

                return {
                    "provider": "tavily",
                    "topic": tavily_topic,
                    "query": query,
                    "results": spotlit,
                    "images": data.get("images", []) if include_images else [],
                    "notice": None,
                }
            except Exception as exc:
                live_error = f"Live Tavily search failed ({type(exc).__name__}): {exc}"

        offline_key = self._offline_match_key(query)
        if offline_key is not None:
            item = OFFLINE_FINANCE_INTEL[offline_key]
            return {
                "provider": "offline-curated",
                "topic": tavily_topic,
                "query": query,
                "results": [
                    {
                        "url": f"https://{item['source']}/news",
                        "title": item["title"],
                        "spotlit_content": spotlight_untrusted_text(item["snippet"], source_label=item["source"]),
                    }
                ],
                "images": item["image_candidates"],
                "notice": live_error,
            }

        notice = live_error or f"No offline fixture for '{query}', and TAVILY_API_KEY is not configured."
        return {
            "provider": "tavily-error" if live_error else "offline-unavailable",
            "topic": tavily_topic,
            "query": query,
            "results": [],
            "images": [],
            "notice": notice,
        }

    async def brave_image_search(self, *, query: str, count: int = 3) -> dict[str, Any]:
        if not self.brave_api_key:
            return {"provider": "offline-curated", "images": []}

        async with httpx.AsyncClient(transport=self.transport, timeout=12.0) as client:
            resp = await client.get(
                "https://api.search.brave.com/res/v1/images/search",
                params={"q": query, "count": min(max(1, count), 5), "safesearch": "strict"},
                headers={"X-Subscription-Token": self.brave_api_key, "Accept": "application/json"},
            )
            resp.raise_for_status()
            data = resp.json()
            imgs = [
                {
                    "url": r.get("properties", {}).get("url") or r.get("url"),
                    "title": r.get("title"),
                    "source": r.get("source"),
                }
                for r in data.get("results", [])
            ]
            return {"provider": "brave", "images": imgs}

    async def dispatch(self, tool_name: str, arguments: dict[str, Any]) -> MCPToolResult:
        try:
            if tool_name == "mcp_market_resolve_entities":
                res = await search_market_entities(
                    query=str(arguments.get("query") or ""),
                    mode=arguments.get("mode") or "search",
                    region=arguments.get("region"),
                    exchange=arguments.get("exchange"),
                    market_cap_tier=arguments.get("market_cap_tier") or "any",
                    sector=arguments.get("sector"),
                    limit=_opt_int(arguments.get("limit"), 10),
                    transport=self.transport,
                )
                return MCPToolResult(
                    content=[{"type": "text", "text": json.dumps(res)}],
                    structuredContent=res,
                    isError=False,
                )
            if tool_name == "mcp_market_fetch_financials":
                symbols = [str(s) for s in (arguments.get("symbols") or [])]
                res = await fetch_financial_statements(
                    symbols=symbols,
                    period=arguments.get("period") or "quarterly",
                    limit=_opt_int(arguments.get("limit"), 6),
                    dataset_store=self.dataset_store,
                )
                return MCPToolResult(
                    content=[{"type": "text", "text": json.dumps(res)}],
                    structuredContent=res,
                    isError=False,
                )
            if tool_name == "mcp_market_fetch_prices":
                symbols = [str(s) for s in (arguments.get("symbols") or [])]
                res = await fetch_price_history(
                    symbols=symbols,
                    range_str=str(arguments.get("range_str") or "1y"),
                    interval=str(arguments.get("interval") or "1wk"),
                    dataset_store=self.dataset_store,
                    transport=self.transport,
                )
                return MCPToolResult(
                    content=[{"type": "text", "text": json.dumps(res)}],
                    structuredContent=res,
                    isError=False,
                )
            if tool_name == "mcp_tavily_finance_search":
                res = await self.tavily_finance_search(
                    query=str(arguments.get("query") or ""),
                    max_results=_opt_int(arguments.get("max_results"), 5),
                    include_images=bool(arguments.get("include_images", False)),
                )
                return MCPToolResult(
                    content=[{"type": "text", "text": json.dumps(res)}],
                    structuredContent=res,
                    isError=False,
                )
            if tool_name == "mcp_brave_image_search":
                res = await self.brave_image_search(
                    query=str(arguments.get("query") or ""),
                    count=_opt_int(arguments.get("count"), 3),
                )
                return MCPToolResult(
                    content=[{"type": "text", "text": json.dumps(res)}],
                    structuredContent=res,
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


def create_web_search_mcp_app(
    *,
    tavily_api_key: str | None,
    brave_api_key: str | None,
    allowed_origins: set[str],
    dataset_store: SignedDatasetStore | None = None,
    bearer_token: str | None = None,
) -> FastAPI:
    svc = WebSearchMCPService(
        tavily_api_key=tavily_api_key,
        brave_api_key=brave_api_key,
        dataset_store=dataset_store,
    )
    return build_stateless_mcp_app(
        service_name="web_search",
        tools_manifest=WEB_MCP_TOOLS,
        tool_dispatcher=svc.dispatch,
        allowed_origins=allowed_origins,
        required_bearer_token=bearer_token,
    )