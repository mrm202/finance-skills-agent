"""LangGraph-native pre_model pinning and ToolNode awrap_tool_call deterministic guards."""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Awaitable, Callable

from langchain_core.messages import AnyMessage, SystemMessage, ToolMessage
from langgraph.config import get_stream_writer
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command

from src.middleware.sql_ast_guard import SQLSecurityError, validate_and_normalize_sql
from src.tools.ssrf_image_proxy import SSRFSecurityError, canonicalize_https_url


logger = logging.getLogger("finops.hooks")


def _emit_tool_log(stage: str, message: str) -> None:
    logger.info("[%s] %s", stage, message)
    try:
        writer = get_stream_writer()
        writer({"event": "trace_log", "data": {"stage": stage, "message": message}})
    except Exception:
        pass


HOST_BRANCH_RBAC: dict[str, frozenset[str]] = {
    "sql_analyst": frozenset(
        {
            "activate_skill",
            "read_skill_reference",
            "mcp_pg_list_views",
            "mcp_pg_execute_readonly_sql",
        }
    ),
    "web_researcher": frozenset(
        {
            "activate_skill",
            "read_skill_reference",
            "mcp_sec_companyfacts",
            "mcp_sec_submissions",
            "mcp_tavily_finance_search",
            "proxy_validate_image",
        }
    ),
    "synthesizer": frozenset(
        {
            "activate_skill",
            "read_skill_reference",
            "calc_saas_kpis",
            "calc_variance_bridge",
            "build_validated_plotly_spec",
        }
    ),
}


def compact_langchain_messages_preserving_skills(
    messages: list[AnyMessage],
    *,
    max_unpinned: int = 8,
) -> list[AnyMessage]:
    """Pin active SKILL.md messages against conversation summarization/compaction."""
    if len(messages) <= max_unpinned:
        return list(messages)

    pinned: list[AnyMessage] = []
    unpinned: list[AnyMessage] = []
    for msg in messages:
        if getattr(msg, "additional_kwargs", {}).get("pinned_skill") is True:
            pinned.append(msg)
        else:
            unpinned.append(msg)

    kept_tail = unpinned[-max_unpinned:]
    dropped_count = max(0, len(unpinned) - len(kept_tail))
    if dropped_count == 0:
        return [*pinned, *kept_tail]

    marker = SystemMessage(
        content=f"[Compacted {dropped_count} earlier messages; {len(pinned)} active skill messages pinned]",
        additional_kwargs={"compaction_marker": True},
    )
    return [*pinned, marker, *kept_tail]


def make_awrap_tool_call(
    *,
    branch_scope: str,
    max_tool_calls: int = 10,
) -> Callable[[ToolCallRequest, Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]]], Awaitable[ToolMessage | Command]]:
    """Create a LangGraph ToolNode awrap_tool_call hook enforcing deterministic boundaries.

    Enforces outside model control:
    1. Static branch RBAC allowlist (`HOST_BRANCH_RBAC[branch_scope]`).
    2. Narrowing intersection with activated skill `effective_tools` if present in state.
    3. Per-run tool-call step cap (`max_tool_calls`).
    4. Pre-execution `sqlglot[c]` AST guard on `mcp_pg_execute_readonly_sql`.
    5. Pre-execution SSRF URI canonicalization on `proxy_validate_image`.
    """

    async def awrap_tool_call(
        request: ToolCallRequest,
        execute: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]],
    ) -> ToolMessage | Command:
        call = request.tool_call
        tool_name = call["name"]
        tool_id = call.get("id") or "call_unknown"
        args = dict(call.get("args") or {})
        state = request.state if isinstance(request.state, dict) else {}

        host_allowed = HOST_BRANCH_RBAC.get(branch_scope, frozenset())
        if tool_name not in host_allowed:
            return ToolMessage(
                content=json.dumps(
                    {
                        "error": f"RBAC blocked tool '{tool_name}' on branch '{branch_scope}'",
                        "error_type": "BranchRBACDenied",
                    }
                ),
                name=tool_name,
                tool_call_id=tool_id,
                status="error",
            )

        # If a skill has been activated, enforce intersection (Markdown can narrow, never escalate)
        activated_tools = state.get("effective_tools")
        if activated_tools and tool_name not in {"activate_skill", "read_skill_reference"}:
            allowed_intersection = host_allowed.intersection(set(activated_tools))
            if tool_name not in allowed_intersection:
                return ToolMessage(
                    content=json.dumps(
                        {
                            "error": f"Tool '{tool_name}' is outside skill/host intersection {sorted(allowed_intersection)}",
                            "error_type": "SkillToolScopeDenied",
                        }
                    ),
                    name=tool_name,
                    tool_call_id=tool_id,
                    status="error",
                )

        prior_calls = sum(
            len(getattr(m, "tool_calls", []) or [])
            for m in state.get("messages", [])
        )
        if prior_calls > max_tool_calls:
            return ToolMessage(
                content=json.dumps(
                    {
                        "error": f"Per-branch tool call cap ({max_tool_calls}) exceeded",
                        "error_type": "ToolStepCapExceeded",
                    }
                ),
                name=tool_name,
                tool_call_id=tool_id,
                status="error",
            )

        _emit_tool_log(f"tool:{branch_scope}", f"Invoking {tool_name} (prior_calls={prior_calls})")

        if tool_name == "mcp_pg_execute_readonly_sql":
            raw_sql = str(args.get("sql", ""))
            try:
                normalized_sql = validate_and_normalize_sql(
                    raw_sql,
                    input_dialect="postgres",
                    output_dialect="sqlite",
                    max_limit=500,
                )
            except SQLSecurityError as exc:
                _emit_tool_log("sql_ast_guard", f"BLOCKED: {exc}")
                return ToolMessage(
                    content=json.dumps({"error": str(exc), "error_type": "SQLSecurityError"}),
                    name=tool_name,
                    tool_call_id=tool_id,
                    status="error",
                )
            _emit_tool_log("sql_ast_guard", "AST validated read-only SQL (LIMIT <= 500)")
            args["sql"] = normalized_sql
            request = ToolCallRequest(
                tool_call={**call, "args": args},
                tool=request.tool,
                state=request.state,
                runtime=request.runtime,
            )

        if tool_name == "proxy_validate_image":
            raw_url = str(args.get("image_url", ""))
            if raw_url and raw_url != "offline://sample_ir_visual":
                try:
                    canonical, _, _ = canonicalize_https_url(raw_url)
                    args["image_url"] = canonical
                    request = ToolCallRequest(
                        tool_call={**call, "args": args},
                        tool=request.tool,
                        state=request.state,
                        runtime=request.runtime,
                    )
                except SSRFSecurityError as exc:
                    _emit_tool_log("ssrf_proxy", f"BLOCKED: {exc}")
                    return ToolMessage(
                        content=json.dumps({"error": str(exc), "error_type": "SSRFSecurityError"}),
                        name=tool_name,
                        tool_call_id=tool_id,
                        status="error",
                    )

        t0 = time.perf_counter()
        result = await execute(request)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        _emit_tool_log(f"tool:{branch_scope}", f"Completed {tool_name} in {elapsed_ms:.1f}ms")
        return result

    return awrap_tool_call
