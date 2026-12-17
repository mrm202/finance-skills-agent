"""Typed LangGraph FinanceState with idempotent merge-by-branch-id reducers."""

from __future__ import annotations

from typing import Annotated, Any, NotRequired, TypedDict


def merge_by_branch_id(
    existing: dict[str, Any] | None,
    incoming: dict[str, Any] | None,
) -> dict[str, Any]:
    """Idempotent dictionary reducer preventing InvalidUpdateError and stale cross-turn leaks."""
    if incoming and incoming.get("__reset__"):
        return {k: v for k, v in incoming.items() if k != "__reset__"}
    merged = dict(existing or {})
    for key, val in (incoming or {}).items():
        merged[key] = val
    return merged


def append_unique_strings(
    existing: list[str] | None,
    incoming: list[str] | None,
) -> list[str]:
    """Order-preserving unique string reducer for accession numbers and proxy paths."""
    if incoming and "__RESET__" in incoming:
        return [item for item in incoming if item != "__RESET__"]
    seen = list(existing or [])
    for item in incoming or []:
        if item not in seen:
            seen.append(item)
    return seen


class BranchTaskInput(TypedDict):
    branch_id: str
    query: str
    fiscal_quarter: str
    fiscal_quarters: list[str]
    external_entities: list[str]
    prior_turns: NotRequired[list[dict[str, Any]]]
    clarification_questions: NotRequired[list[dict[str, Any]]]
    cik: str | None
    include_chart: bool
    trace_id: str
    thread_id: str
    user_id: str
    prior_turns: list[dict[str, Any]]


class FinanceState(TypedDict):
    """Root graph state across Ingress -> Send Fan-Out -> Fan-In Synthesis -> HITL."""

    trace_id: str
    thread_id: str
    user_id: str
    query: str
    fiscal_quarter: str
    cik: str | None
    selected_branches: list[str]
    include_chart: bool
    require_hitl: bool
    fiscal_quarters: list[str]
    external_entities: list[str]
    prior_turns: NotRequired[list[dict[str, Any]]]
    clarification_questions: NotRequired[list[dict[str, Any]]]

    # Concurrent branch outputs merged deterministically by branch_id
    sql_results: Annotated[dict[str, Any], merge_by_branch_id]
    web_findings: Annotated[dict[str, Any], merge_by_branch_id]
    validated_images: Annotated[dict[str, Any], merge_by_branch_id]
    skill_audit_events: Annotated[dict[str, Any], merge_by_branch_id]
    dataset_refs: Annotated[list[str], append_unique_strings]
    sec_accessions: Annotated[list[str], append_unique_strings]
    allowed_proxy_paths: Annotated[list[str], append_unique_strings]

    # Fan-in synthesis artifacts
    kpi_summary: dict[str, Any] | None
    chart_spec: dict[str, Any] | None
    chart_specs: list[dict[str, Any]]
    draft_narrative: str
    final_narrative: str
    audit_report: dict[str, Any] | None
    hitl_decision: dict[str, Any] | None
