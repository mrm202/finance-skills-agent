"""Read-only semantic-views MCP server with AST SQL guard and out-of-band dataset offloading."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from src.data.seed_db import execute_readonly_query, list_semantic_views
from src.mcp_servers.http_common import MCPToolResult, build_stateless_mcp_app
from src.middleware.sql_ast_guard import SQLSecurityError, validate_and_normalize_sql
from src.tools.dataset_store import SignedDatasetStore


POSTGRES_MCP_TOOLS = [
    {
        "name": "mcp_pg_list_views",
        "description": "List curated sem_finance semantic views and their column schemas.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "mcp_pg_execute_readonly_sql",
        "description": "Validate and execute a single read-only SELECT/CTE query against sem_finance views, offloading full frames to dataset_ref_id.",
        "inputSchema": {
            "type": "object",
            "properties": {"sql": {"type": "string"}},
            "required": ["sql"],
            "additionalProperties": False,
        },
    },
]


class PostgresViewsMCPService:
    """Stateless read-only SQL analytics service backed by AST guard + signed dataset offloading."""

    def __init__(self, db_path: Path, dataset_store: SignedDatasetStore, max_limit: int = 500) -> None:
        self.db_path = db_path
        self.dataset_store = dataset_store
        self.max_limit = max_limit

    async def dispatch(self, tool_name: str, arguments: dict[str, Any]) -> MCPToolResult:
        if tool_name == "mcp_pg_list_views":
            views = list_semantic_views(self.db_path)
            payload = {"views": views}
            return MCPToolResult(
                content=[{"type": "text", "text": json.dumps(payload)}],
                structuredContent=payload,
                isError=False,
            )

        if tool_name == "mcp_pg_execute_readonly_sql":
            raw_sql = str(arguments.get("sql", ""))
            try:
                normalized_sql = validate_and_normalize_sql(
                    raw_sql,
                    input_dialect="postgres",
                    output_dialect="sqlite",
                    max_limit=self.max_limit,
                )
                rows = execute_readonly_query(self.db_path, normalized_sql)
            except SQLSecurityError as exc:
                err = {"error": str(exc), "error_type": "SQLSecurityError"}
                return MCPToolResult(
                    content=[{"type": "text", "text": json.dumps(err)}],
                    structuredContent=err,
                    isError=True,
                )
            except Exception as exc:
                err = {"error": str(exc), "error_type": type(exc).__name__}
                return MCPToolResult(
                    content=[{"type": "text", "text": json.dumps(err)}],
                    structuredContent=err,
                    isError=True,
                )

            offloaded = self.dataset_store.put(rows, source_sql=normalized_sql)
            result_payload = {
                "validated_sql": normalized_sql,
                **offloaded,
            }
            return MCPToolResult(
                content=[{"type": "text", "text": json.dumps(result_payload)}],
                structuredContent=result_payload,
                isError=False,
            )

        return MCPToolResult(
            content=[{"type": "text", "text": f"Unknown tool: {tool_name}"}],
            structuredContent={"error": f"Unknown tool: {tool_name}"},
            isError=True,
        )


def create_postgres_mcp_app(
    db_path: Path,
    dataset_store: SignedDatasetStore,
    allowed_origins: set[str],
    bearer_token: str | None = None,
) -> FastAPI:
    svc = PostgresViewsMCPService(db_path=db_path, dataset_store=dataset_store)
    return build_stateless_mcp_app(
        service_name="postgres_views",
        tools_manifest=POSTGRES_MCP_TOOLS,
        tool_dispatcher=svc.dispatch,
        allowed_origins=allowed_origins,
        required_bearer_token=bearer_token,
    )
