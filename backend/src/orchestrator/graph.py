"""Parallel LangGraph finance workflow dispatching compiled specialist & synthesizer subgraphs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send, interrupt

from src.mcp_servers.postgres_views_server import PostgresViewsMCPService
from src.mcp_servers.sec_edgar_server import SECEdgarMCPService
from src.mcp_servers.web_search_server import WebSearchMCPService
from src.middleware.audit_ledger import AppendOnlyAuditLedger
from src.middleware.skill_loader import RoleScopedSkillRegistry
from src.orchestrator.hooks import HOST_BRANCH_RBAC
from src.orchestrator.llm_gateway import ResilientLLMGateway
from src.orchestrator.router import aroute_finance_query
from src.orchestrator.state import BranchTaskInput, FinanceState
from src.orchestrator.subgraphs import (
    build_sql_analyst_subgraph,
    build_synthesizer_subgraph,
    build_web_researcher_subgraph,
)
from src.orchestrator.trace_events import emit_custom_event, emit_trace_log
from src.tools.dataset_store import SignedDatasetStore
from src.tools.ssrf_image_proxy import SSRFSafeImageProxy
from src.tools.saas_kpis import compute_saas_kpis_from_store


class FinanceOrchestratorRuntime:
    """Wires verified skills, MCP services, resilient LLM gateway, and LangGraph subgraphs."""

    def __init__(
        self,
        *,
        skills_dir: Path,
        skills_lock_path: Path,
        db_path: Path,
        audit_db_path: Path,
        secret_key: str,
        sec_user_agent: str,
        sec_max_rps: float = 8.0,
        dataset_db_path: Path | None = None,
        dataset_store: SignedDatasetStore | None = None,
        image_cache_db_path: Path | None = None,
        llm_api_key: str | None = None,
        llm_base_url: str = "https://api.openai.com/v1",
        llm_model: str = "gpt-4o-mini",
        llm_fallback_model: str | None = None,
        sec_live_mode: bool = False,
        tavily_api_key: str | None = None,
        brave_api_key: str | None = None,
    ) -> None:
        self.skills_dir = skills_dir
        self.llm_api_key = llm_api_key
        self.llm_base_url = llm_base_url
        self.llm_model = llm_model
        self.llm_fallback_model = llm_fallback_model
        self.sec_live_mode = sec_live_mode
        self.llm_mode = f"live:{llm_model}" if llm_api_key else "offline-deterministic"
        self.gateway = ResilientLLMGateway()

        self.registry = RoleScopedSkillRegistry(
            skills_dir=skills_dir,
            lock_path=skills_lock_path,
            branch_tool_rbac=HOST_BRANCH_RBAC,
        )
        self.dataset_store = dataset_store or SignedDatasetStore(
            secret_key=secret_key,
            db_path=dataset_db_path,
        )
        self.postgres_mcp = PostgresViewsMCPService(db_path=db_path, dataset_store=self.dataset_store)
        self.sec_mcp = SECEdgarMCPService(user_agent=sec_user_agent, max_rps=sec_max_rps)
        self.web_search_mcp = WebSearchMCPService(
            tavily_api_key=tavily_api_key,
            brave_api_key=brave_api_key,
            dataset_store=self.dataset_store,
        )
        self.image_proxy = SSRFSafeImageProxy(db_path=image_cache_db_path)
        self.audit_ledger = AppendOnlyAuditLedger(audit_db_path)
        self.theme_path = skills_dir / "executive-plotly-viz" / "assets" / "plotly_theme.json"

    def build_graph(self, checkpointer: Any | None = None):
        builder = StateGraph(FinanceState)

        sql_subgraph = build_sql_analyst_subgraph(
            registry=self.registry,
            postgres_mcp=self.postgres_mcp,
            llm_api_key=self.llm_api_key,
            llm_base_url=self.llm_base_url,
            llm_model=self.llm_model,
            llm_fallback_model=self.llm_fallback_model,
            gateway=self.gateway,
        )
        web_subgraph = build_web_researcher_subgraph(
            registry=self.registry,
            sec_mcp=self.sec_mcp,
            image_proxy=self.image_proxy,
            web_search_mcp=self.web_search_mcp,
            sec_live_mode=self.sec_live_mode,
            llm_api_key=self.llm_api_key,
            llm_base_url=self.llm_base_url,
            llm_model=self.llm_model,
            llm_fallback_model=self.llm_fallback_model,
            gateway=self.gateway,
        )
        synth_subgraph = build_synthesizer_subgraph(
            registry=self.registry,
            dataset_store=self.dataset_store,
            theme_path=self.theme_path,
            llm_api_key=self.llm_api_key,
            llm_base_url=self.llm_base_url,
            llm_model=self.llm_model,
            llm_fallback_model=self.llm_fallback_model,
            gateway=self.gateway,
        )

        async def route_node(state: FinanceState) -> dict[str, Any]:
            plan = await aroute_finance_query(
                state["query"],
                require_hitl=state.get("require_hitl", False),
                prior_turns=state.get("prior_turns"),
                llm_api_key=self.llm_api_key,
                llm_base_url=self.llm_base_url,
                llm_model=self.llm_model,
                llm_fallback_model=self.llm_fallback_model,
                gateway=self.gateway,
            )
            include_chart = plan.include_chart or state.get("include_chart", False)
            clarifications = list(plan.clarification_questions or [])
            plan_payload = {
                "selected_branches": plan.selected_branches,
                "fiscal_quarter": plan.fiscal_quarter,
                "fiscal_quarters": plan.fiscal_quarters,
                "external_entities": plan.external_entities,
                "cik": plan.cik,
                "include_chart": include_chart,
                "require_hitl": plan.require_hitl,
                "router_mode": plan.router_mode,
                "clarification_needed": bool(clarifications),
            }
            emit_custom_event("route_planned", plan_payload)
            emit_trace_log(
                "route",
                (
                    f"Clarification needed ({len(clarifications)} question(s)) before running tools"
                    if clarifications
                    else f"Dispatched {len(plan.selected_branches)} branch(es): {', '.join(plan.selected_branches)}"
                ),
                level="info",
                details=plan_payload,
            )
            return {
                "selected_branches": plan.selected_branches,
                "fiscal_quarter": plan.fiscal_quarter,
                "fiscal_quarters": plan.fiscal_quarters,
                "external_entities": plan.external_entities,
                "cik": plan.cik,
                "include_chart": include_chart,
                "require_hitl": plan.require_hitl,
                "chart_specs": [],
                "clarification_questions": clarifications,
            }

        def dispatch_branches(state: FinanceState) -> list[Send] | str:
            if state.get("clarification_questions"):
                return "clarify"
            sends: list[Send] = []
            for branch in state["selected_branches"]:
                if branch == "kpi_branch":
                    continue
                scoped: BranchTaskInput = {
                    "branch_id": branch,
                    "query": state["query"],
                    "fiscal_quarter": state["fiscal_quarter"],
                    "fiscal_quarters": state.get("fiscal_quarters") or [state["fiscal_quarter"]],
                    "external_entities": state.get("external_entities") or [],
                    "cik": state.get("cik"),
                    "include_chart": state.get("include_chart", False),
                    "trace_id": state["trace_id"],
                    "thread_id": state["thread_id"],
                    "user_id": state["user_id"],
                    "prior_turns": state.get("prior_turns") or [],
                }
                sends.append(Send(branch, scoped))
            return sends

        async def clarify_node(state: FinanceState) -> dict[str, Any]:
            questions = list(state.get("clarification_questions") or [])
            lines = [
                "## Quick Clarification Needed Before Running Analysis",
                "",
                "To avoid falling back to unrelated data or guessing the wrong scope, exchange, or entities, please confirm:",
                "",
            ]
            for idx, q_item in enumerate(questions, start=1):
                lines.append(f"**{idx}. {q_item.get('question', '')}**")
                for opt in q_item.get("options") or []:
                    lines.append(f"- {opt.get('label', '')}")
                lines.append("")
            lines.append("*Click one of the quick-answer options below or reply in the follow-up box.*")
            narrative = "\n".join(lines)
            emit_custom_event(
                "clarification_needed",
                {"questions": questions, "narrative": narrative},
            )
            emit_trace_log(
                "clarify",
                f"Asked {len(questions)} clarifying question(s) instead of guessing",
                level="info",
                details={"questions": questions},
            )
            return {
                "final_narrative": narrative,
                "clarification_questions": questions,
            }

        def route_after_sql(state: FinanceState) -> str:
            if "kpi_branch" in (state.get("selected_branches") or []):
                return "kpi_branch"
            return "synthesize"

        async def kpi_branch_node(state: FinanceState) -> dict[str, Any]:
            sql_info = (state.get("sql_results") or {}).get("sql_branch") or {}
            mrr_ref = sql_info.get("mrr_dataset_ref_id")
            gaap_ref = sql_info.get("gaap_dataset_ref_id")
            kpi_summary: dict[str, Any] | None = None
            status = "skipped_no_data"
            if sql_info.get("has_data") and mrr_ref and gaap_ref:
                try:
                    kpi_summary = compute_saas_kpis_from_store(
                        self.dataset_store,
                        mrr_ref,
                        gaap_ref,
                        fiscal_quarter=state["fiscal_quarter"],
                    )
                    status = "computed"
                    emit_custom_event(
                        "kpi_computed",
                        {
                            "source_branch": "kpi_branch",
                            "mrr_dataset_ref_id": mrr_ref,
                            "gaap_dataset_ref_id": gaap_ref,
                            **kpi_summary,
                        },
                    )
                except ValueError as exc:
                    status = f"deferred_to_synthesizer:{exc}"
            isolation = {
                "branch_scope": "host_math_isolated",
                "network_egress": False,
                "db_credentials": False,
                "llm_invoked": False,
                "fiscal_quarter": state["fiscal_quarter"],
                "status": status,
            }
            emit_trace_log(
                "kpi_branch",
                f"Isolated host-math boundary completed ({status})",
                level="success" if status == "computed" else "info",
                details=isolation,
            )
            return {
                "kpi_summary": kpi_summary,
                "skill_audit_events": {"kpi_branch": isolation},
            }

        async def hitl_gate_node(state: FinanceState) -> dict[str, Any]:
            decision: dict[str, Any] = {"approved": True, "mode": "auto"}
            if state.get("require_hitl"):
                sql_branch = (state.get("sql_results") or {}).get("sql_branch") or {}
                preview = {
                    "action": "export_executive_finance_brief",
                    "fiscal_quarter": state["fiscal_quarter"],
                    "validated_sql": sql_branch.get("mrr_validated_sql"),
                    "sec_accessions": state.get("sec_accessions", []),
                    "dataset_refs": state.get("dataset_refs", []),
                    "kpi_summary": state.get("kpi_summary"),
                }
                emit_custom_event("hitl_interrupt", preview)
                emit_trace_log(
                    "hitl_gate",
                    "Paused at HITL interrupt() gate awaiting reviewer decision",
                    level="warn",
                    details={"action": preview["action"], "dataset_refs": preview["dataset_refs"]},
                )
                decision = interrupt(preview)

            approved = bool(decision.get("approved", False)) if isinstance(decision, dict) else bool(decision)
            reviewer_note = str(decision.get("reviewer_note", "")).strip() if isinstance(decision, dict) else ""
            skill_digests = {name: s.sha256 for name, s in self.registry.skills.items()}
            sql_branch = (state.get("sql_results") or {}).get("sql_branch") or {}
            provenance_ok = bool((state.get("audit_report") or {}).get("provenance_verified"))
            event_type = "executive_finance_brief" if approved else "executive_finance_brief_rejected"
            guardrail_status = (
                ("PASS" if provenance_ok else "WARN") if approved else "REJECTED_BY_HITL"
            )
            audit_payload = {
                "kpi_summary": state.get("kpi_summary"),
                "numeric_grounding": (state.get("audit_report") or {}).get("numeric_grounding"),
                "approved": approved,
            }
            audit_id = self.audit_ledger.record(
                trace_id=state["trace_id"],
                thread_id=state["thread_id"],
                user_id=state["user_id"],
                event_type=event_type,
                skill_digests=skill_digests,
                validated_sql=sql_branch.get("mrr_validated_sql"),
                sec_accessions=state.get("sec_accessions", []),
                kpi_payload=audit_payload,
                guardrail_status=guardrail_status,
                hitl_decision=json.dumps(decision, sort_keys=True),
            )
            audit_event = {
                "audit_id": audit_id,
                "trace_id": state["trace_id"],
                "event_type": event_type,
                "guardrail_status": guardrail_status,
                "hitl_decision": decision,
                "dataset_refs": state.get("dataset_refs", []),
                "sec_accessions": state.get("sec_accessions", []),
            }
            emit_custom_event("audit_committed", audit_event)
            emit_trace_log(
                "audit",
                f"Committed WORM ledger row #{audit_id} ({guardrail_status})",
                level="success" if approved else "warn",
                details=audit_event,
            )
            if not approved:
                withheld = (
                    "## Export Withheld (HITL Rejected)\n\n"
                    f"- **Status:** Reviewer rejected export for `{state['fiscal_quarter']}`.\n"
                    f"- **Reviewer Note:** {reviewer_note or 'No note provided.'}\n"
                    f"- **WORM Audit Record:** `#{audit_id}` (`{guardrail_status}`)"
                )
                return {"hitl_decision": decision, "final_narrative": withheld}
            return {"hitl_decision": decision}

        builder.add_node("route", route_node)
        builder.add_node("clarify", clarify_node)
        builder.add_node("sql_branch", sql_subgraph)
        builder.add_node("web_branch", web_subgraph)
        builder.add_node("kpi_branch", kpi_branch_node)
        builder.add_node("synthesize", synth_subgraph, defer=True)
        builder.add_node("hitl_gate", hitl_gate_node)

        builder.add_edge(START, "route")
        builder.add_conditional_edges(
            "route",
            dispatch_branches,
            ["sql_branch", "web_branch", "clarify"],
        )
        builder.add_edge("clarify", END)
        builder.add_conditional_edges("sql_branch", route_after_sql, ["kpi_branch", "synthesize"])
        builder.add_edge("web_branch", "synthesize")
        builder.add_edge("kpi_branch", "synthesize")
        builder.add_edge("synthesize", "hitl_gate")
        builder.add_edge("hitl_gate", END)

        return builder.compile(checkpointer=checkpointer)