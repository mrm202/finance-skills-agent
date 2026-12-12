"""Stateless 2026-07-28 Streamable HTTP MCP server for financial web & image intelligence."""

from __future__ import annotations

import json
from typing import Any

import httpx
from fastapi import FastAPI

from src.mcp_servers.http_common import MCPToolResult, build_stateless_mcp_app
from src.middleware.guardrails import spotlight_untrusted_text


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


WEB_MCP_TOOLS = [
    {
        "name": "mcp_tavily_finance_search",
        "description": "Search financial news and investor relations releases with topic='finance', include_raw_content=False, and Spotlighting delimiters.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "max_results": {"type": "integer", "default": 5},
                "include_images": {"type": "boolean", "default": True},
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


class WebSearchMCPService:
    """Tavily finance-scoped search + Brave safesearch=strict image fallback with Spotlighting."""

    def __init__(
        self,
        *,
        tavily_api_key: str | None = None,
        brave_api_key: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.tavily_api_key = tavily_api_key
        self.brave_api_key = brave_api_key
        self.transport = transport

    async def tavily_finance_search(
        self,
        *,
        query: str,
        max_results: int = 5,
        include_images: bool = True,
    ) -> dict[str, Any]:
        if self.tavily_api_key:
            try:
                async with httpx.AsyncClient(transport=self.transport, timeout=12.0) as client:
                    resp = await client.post(
                        "https://api.tavily.com/search",
                        json={
                            "api_key": self.tavily_api_key,
                            "query": query,
                            "topic": "finance",
                            "search_depth": "basic",
                            "max_results": min(max(1, max_results), 10),
                            "include_raw_content": False,
                            "include_images": include_images,
                            "include_image_descriptions": include_images,
                        },
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    spotlit = [
                        {
                            "url": item.get("url"),
                            "title": item.get("title"),
                            "spotlit_content": spotlight_untrusted_text(
                                str(item.get("content", "")),
                                source_label=str(item.get("url", "tavily")),
                            ),
                        }
                        for item in data.get("results", [])
                    ]
                    return {
                        "provider": "tavily",
                        "results": spotlit,
                        "images": data.get("images", []) if include_images else [],
                    }
            except Exception:
                pass

        q_lower = query.lower()
        key = "snowflake" if ("snowflake" in q_lower or "snow" in q_lower) else "datadog"
        item = OFFLINE_FINANCE_INTEL[key]
        return {
            "provider": "offline-curated",
            "results": [
                {
                    "url": f"https://{item['source']}/news",
                    "title": item["title"],
                    "spotlit_content": spotlight_untrusted_text(
                        item["snippet"],
                        source_label=item["source"],
                    ),
                }
            ],
            "images": item["image_candidates"],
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
            if tool_name == "mcp_tavily_finance_search":
                res = await self.tavily_finance_search(
                    query=str(arguments.get("query", "")),
                    max_results=int(arguments.get("max_results", 5)),
                    include_images=bool(arguments.get("include_images", True)),
                )
                return MCPToolResult(
                    content=[{"type": "text", "text": json.dumps(res)}],
                    structuredContent=res,
                    isError=False,
                )
            if tool_name == "mcp_brave_image_search":
                res = await self.brave_image_search(
                    query=str(arguments.get("query", "")),
                    count=int(arguments.get("count", 3)),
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
    bearer_token: str | None = None,
) -> FastAPI:
    svc = WebSearchMCPService(tavily_api_key=tavily_api_key, brave_api_key=brave_api_key)
    return build_stateless_mcp_app(
        service_name="web_search",
        tools_manifest=WEB_MCP_TOOLS,
        tool_dispatcher=svc.dispatch,
        allowed_origins=allowed_origins,
        required_bearer_token=bearer_token,
    )
