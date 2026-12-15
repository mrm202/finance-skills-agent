"""LangGraph-native pre_model pinning and ToolNode awrap_tool_call deterministic guards."""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Awaitable, Callable

from langchain_core.messages import AnyMessage, SystemMessage, ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command

from src.middleware.sql_ast_guard import SQLSecurityError, validate_and_normalize_sql
from src.tools.ssrf_image_proxy import SSRFSecurityError, canonicalize_https_url
from src.orchestrator.trace_events import emit_custom_event, emit_trace_log, redact_secrets



logger = logging.getLogger("finops.hooks")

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
            "mcp_market_resolve_entities",
            "mcp_market_fetch_financials",
            "mcp_market_fetch_prices",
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
            'query_dataset',
            "aggregate_dataset",
            "build_generic_plotly_chart",
        }
    ),
}

PINNED_COMPUTED_TOOLS = frozenset(
    {
        "activate_skill",
        "mcp_market_resolve_entities",
        "mcp_tavily_finance_search",
        "calc_saas_kpis",
        "calc_variance_bridge",
        "aggregate_dataset",
        "query_dataset",
        "mcp_pg_execute_readonly_sql",
        "mcp_sec_companyfacts",
        "mcp_market_fetch_financials",
        "mcp_market_fetch_prices",
    }
)

def _extract_tool_output(result: ToolMessage | Command) -> tuple[str, Any]:
    """Return (status, full_untruncated_output) including out-of-band artifacts."""
    if isinstance(result, ToolMessage):
        status = getattr(result, "status", None) or "success"
        raw = result.content
        parsed: Any = raw
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                parsed = raw
        artifact = getattr(result, "artifact", None)
        if artifact is not None:
            return status, {"llm_receipt": parsed, "out_of_band_artifact": artifact}
        return status, parsed
    return "success", str(result)



def compact_langchain_messages_preserving_skills(
    messages: list[AnyMessage],
    *,
    max_unpinned: int = 16,
) -> list[AnyMessage]:
    """Pin active SKILL.md rules AND preserve deterministic tool outputs across compaction."""
    if len(messages) <= max_unpinned:
        return list(messages)

    pinned: list[AnyMessage] = []
    unpinned: list[AnyMessage] = []
    for msg in messages:
        if getattr(msg, "additional_kwargs", {}).get("pinned_skill") is True:
            pinned.append(msg)
        else:
            unpinned.append(msg)

    if len(unpinned) <= max_unpinned:
        return [*pinned, *unpinned]

    start_idx = len(unpinned) - max_unpinned
    while start_idx > 0 and isinstance(unpinned[start_idx], ToolMessage):
        start_idx -= 1

    if start_idx == 0:
        return [*pinned, *unpinned]

    dropped = unpinned[:start_idx]
    kept_tail = unpinned[start_idx:]

    # Preserve exact deterministic outputs from dropped turns inside a pinned summary block
    preserved_artifacts: list[str] = []
    for msg in dropped:
        if (
            isinstance(msg, ToolMessage)
            and msg.name in PINNED_COMPUTED_TOOLS
            and getattr(msg, "status", None) != "error"
        ):
            raw = str(msg.content)
            try:
                parsed = json.loads(raw)
                # Keep full numeric payload, capping huge row arrays to top 20
                if isinstance(parsed, dict) and isinstance(parsed.get("rows"), list) and len(parsed["rows"]) > 20:
                    parsed = {**parsed, "rows": parsed["rows"][:20], "_rows_truncated_from": len(parsed["rows"])}
                compact_json = json.dumps(parsed, separators=(",", ":"))
            except json.JSONDecodeError:
                compact_json = raw[:1200]
            preserved_artifacts.append(f"- {msg.name}: {compact_json}")

    summary_parts = [
        f"[Compacted {len(dropped)} earlier messages; {len(pinned)} active skill messages pinned]"
    ]
    if preserved_artifacts:
        summary_parts.append("PINNED_VERIFIED_TOOL_ARTIFACTS (exact figures — do not approximate):\n" + "\n".join(preserved_artifacts))

    marker = SystemMessage(
        content="\n".join(summary_parts),
        additional_kwargs={
            "compaction_marker": True,
            "pinned_skill": True,
            "pinned_artifacts": bool(preserved_artifacts),
        },
    )
    return [*pinned, marker, *kept_tail]

def make_awrap_tool_call(
    *,
    branch_scope: str,
    max_tool_calls: int = 24,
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
        prior_calls = sum(len(getattr(m, "tool_calls", []) or []) for m in state.get("messages", []))

        def _blocked(guard: str, error_type: str, reason: str) -> ToolMessage:
            err_payload = {"error": reason, "error_type": error_type}
            emit_trace_log(
                f"guard:{guard}",
                f"BLOCKED {tool_name}: {reason}",
                level="security",
                details={"guard": guard, "branch": branch_scope, "tool": tool_name, "args": args, "output": err_payload},
            )
            emit_custom_event(
                "guardrail_blocked",
                {"guard": guard, "branch": branch_scope, "tool": tool_name, "reason": reason, "args": args, "output": err_payload},
            )
            emit_custom_event(
                "tool_call",
                {
                    "branch": branch_scope,
                    "tool": tool_name,
                    "tool_call_id": tool_id,
                    "call_index": prior_calls,
                    "status": "blocked",
                    "duration_ms": 0.0,
                    "args": args,
                    "output": err_payload,
                },
            )
            return ToolMessage(
                content=json.dumps(err_payload),
                name=tool_name,
                tool_call_id=tool_id,
                status="error",
            )

        host_allowed = HOST_BRANCH_RBAC.get(branch_scope, frozenset())
        if tool_name not in host_allowed:
            return _blocked(
                "HOST_BRANCH_RBAC",
                "BranchRBACDenied",
                f"RBAC blocked tool '{tool_name}' on branch '{branch_scope}'",
            )

        activated_tools = state.get("effective_tools")
        if activated_tools and tool_name not in {"activate_skill", "read_skill_reference"}:
            allowed_intersection = host_allowed.intersection(set(activated_tools))
            if tool_name not in allowed_intersection:
                return _blocked(
                    "SkillToolScope",
                    "SkillToolScopeDenied",
                    f"Tool '{tool_name}' is outside skill/host intersection {sorted(allowed_intersection)}",
                )

        if prior_calls > max_tool_calls:
            return _blocked(
                "ToolStepCap",
                "ToolStepCapExceeded",
                f"Per-branch tool call cap ({max_tool_calls}) exceeded",
            )

        emit_trace_log(
            f"tool:{branch_scope}",
            f"Invoking {tool_name}",
            level="info",
            details={"tool": tool_name, "tool_call_id": tool_id, "call_index": prior_calls, "args": args},
        )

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
                return _blocked("sqlglot_AST", "SQLSecurityError", str(exc))
            emit_trace_log(
                "sql_ast_guard",
                "AST validated read-only SQL (LIMIT <= 500)",
                level="security",
                details={"raw_sql": raw_sql, "normalized_sql": normalized_sql},
            )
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
                    canonical, host, _ = canonicalize_https_url(raw_url)
                    emit_trace_log(
                        "ssrf_proxy",
                        f"Canonicalized HTTPS:443 image host '{host}'",
                        level="security",
                        details={"raw_url": raw_url, "canonical_url": canonical, "host": host},
                    )
                    args["image_url"] = canonical
                    request = ToolCallRequest(
                        tool_call={**call, "args": args},
                        tool=request.tool,
                        state=request.state,
                        runtime=request.runtime,
                    )
                except SSRFSecurityError as exc:
                    return _blocked("SSRFProxy", "SSRFSecurityError", str(exc))

        t0 = time.perf_counter()
        try:
            result = await execute(request)
        except (ValueError, KeyError, PermissionError) as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            err_payload = {"error": str(exc), "error_type": type(exc).__name__}
            emit_custom_event(
                "tool_call",
                {
                    "branch": branch_scope,
                    "tool": tool_name,
                    "tool_call_id": tool_id,
                    "call_index": prior_calls,
                    "status": "error",
                    "duration_ms": round(elapsed_ms, 1),
                    "args": args,
                    "output": err_payload,
                },
            )
            emit_trace_log(
                f"tool:{branch_scope}",
                f"Recoverable error in {tool_name}: {exc}",
                level="error",
                duration_ms=elapsed_ms,
                details={"tool": tool_name, "tool_call_id": tool_id, "args": args, "output": err_payload},
            )
            return ToolMessage(
                content=json.dumps(err_payload),
                name=tool_name,
                tool_call_id=tool_id,
                status="error",
            )

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        status, full_output = _extract_tool_output(result)
        tool_event_payload = {
            "branch": branch_scope,
            "tool": tool_name,
            "tool_call_id": tool_id,
            "call_index": prior_calls,
            "status": status,
            "duration_ms": round(elapsed_ms, 1),
            "args": redact_secrets(args),
            "output": redact_secrets(full_output),
        }
        emit_custom_event("tool_call", tool_event_payload)
        emit_trace_log(
            f"tool:{branch_scope}",
            f"Completed {tool_name}",
            level="error" if status == "error" else "success",
            duration_ms=elapsed_ms,
            details=tool_event_payload,
        )
        return result

    return awrap_tool_call

