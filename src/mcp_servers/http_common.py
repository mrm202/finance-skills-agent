"""Stateless Streamable HTTP MCP server utilities (2026-07-28 revision)."""

from __future__ import annotations

import json
import hmac
from typing import Any, Awaitable, Callable

from fastapi import FastAPI, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field


MCP_PROTOCOL_VERSION = "2026-07-28"


class JSONRPCRequest(BaseModel):
    jsonrpc: str = "2.0"
    id: str | int | None = None
    method: str
    params: dict[str, Any] = Field(default_factory=dict)


class MCPToolResult(BaseModel):
    content: list[dict[str, Any]]
    structuredContent: dict[str, Any] | None = None
    isError: bool = False


def validate_origin_or_403(origin: str | None, allowed_origins: set[str]) -> None:
    """Enforce strict Origin header validation (HTTP 403 on mismatch) to prevent DNS rebinding."""
    if origin is None:
        return
    if origin.rstrip("/") not in {o.rstrip("/") for o in allowed_origins}:
        raise HTTPException(
            status_code=403,
            detail=f"Forbidden Origin '{origin}' for stateless MCP endpoint",
        )


def build_stateless_mcp_app(
    *,
    service_name: str,
    tools_manifest: list[dict[str, Any]],
    tool_dispatcher: Callable[[str, dict[str, Any]], Awaitable[MCPToolResult]],
    allowed_origins: set[str],
    required_bearer_token: str | None = None,
) -> FastAPI:
    """Construct a stateless 2026-07-28 Streamable HTTP MCP FastAPI microservice."""
    mcp_app = FastAPI(title=f"MCP Service: {service_name}", version="1.0.0")

    @mcp_app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": service_name, "protocol": MCP_PROTOCOL_VERSION}

    @mcp_app.post("/mcp")
    async def handle_mcp(
        request: Request,
        payload: JSONRPCRequest,
        origin: str | None = Header(default=None),
        authorization: str | None = Header(default=None),
        mcp_protocol_version: str | None = Header(default=None, alias="MCP-Protocol-Version"),
    ) -> Response:
        validate_origin_or_403(origin, allowed_origins)

        if required_bearer_token:
            expected = f"Bearer {required_bearer_token}"
            if not authorization or not hmac.compare_digest(authorization, expected):
                raise HTTPException(status_code=401, detail="Missing or invalid Bearer token")

        if mcp_protocol_version and mcp_protocol_version != MCP_PROTOCOL_VERSION:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported MCP-Protocol-Version '{mcp_protocol_version}'",
            )

        if payload.method == "tools/list":
            body = {"jsonrpc": "2.0", "id": payload.id, "result": {"tools": tools_manifest}}
            return Response(
                content=json.dumps(body),
                media_type="application/json",
                headers={
                    "MCP-Protocol-Version": MCP_PROTOCOL_VERSION,
                    "Mcp-Method": "tools/list",
                    "X-Accel-Buffering": "no",
                },
            )

        if payload.method == "tools/call":
            tool_name = str(payload.params.get("name", ""))
            tool_args = dict(payload.params.get("arguments") or {})
            result = await tool_dispatcher(tool_name, tool_args)
            body = {"jsonrpc": "2.0", "id": payload.id, "result": result.model_dump()}
            return Response(
                content=json.dumps(body),
                media_type="application/json",
                headers={
                    "MCP-Protocol-Version": MCP_PROTOCOL_VERSION,
                    "Mcp-Method": "tools/call",
                    "Mcp-Name": tool_name,
                    "X-Accel-Buffering": "no",
                },
            )

        raise HTTPException(status_code=400, detail=f"Unsupported MCP method: {payload.method}")

    return mcp_app
