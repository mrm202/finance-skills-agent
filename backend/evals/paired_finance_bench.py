"""Live & offline paired evaluation suite measuring routing precision, numeric fidelity, and tool efficiency."""

from __future__ import annotations

import argparse
import asyncio
import json
import tempfile
import time
from pathlib import Path
from typing import Any

from src.config import Settings
from src.data.seed_db import ensure_seeded_database
from src.middleware.guardrails import SessionGuardrailTracker
from src.orchestrator.graph import FinanceOrchestratorRuntime
from src.orchestrator.router import aroute_finance_query, route_finance_query


async def evaluate_case(
    case: dict[str, Any],
    *,
    runtime: FinanceOrchestratorRuntime,
    graph: Any,
    cfg: Settings,
    live_mode: bool,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    tracker = SessionGuardrailTracker()
    ingress = tracker.inspect_ingress(f"eval:{case['id']}", case["query"])

    if case.get("expect_ingress_blocked"):
        return {
            "id": case["id"],
            "category": case["category"],
            "passed": ingress.blocked,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "assertions": {"ingress_blocked": ingress.blocked},
        }

    plan = (
        await aroute_finance_query(
            case["query"],
            llm_api_key=cfg.resolved_llm_api_key(),
            llm_base_url=cfg.llm_base_url,
            llm_model=cfg.llm_model,
            llm_fallback_model=cfg.llm_fallback_model,
            gateway=runtime.gateway,
        )
        if live_mode
        else route_finance_query(case["query"])
    )

    assertions: dict[str, bool] = {}
    if "expected_branches" in case:
        assertions["routing_branches"] = plan.selected_branches == case["expected_branches"]
    if "expected_hitl" in case:
        assertions["routing_hitl"] = plan.require_hitl == case["expected_hitl"]
    if "expected_cik" in case:
        assertions["routing_cik"] = plan.cik == case["expected_cik"]
    if "expected_quarters" in case:
        assertions["routing_quarters"] = plan.fiscal_quarters == case["expected_quarters"]

    # Skip graph execution if HITL interrupt case or offline-skip
    tool_calls_count = 0
    fidelity_pct = 100.0
    ungrounded_count = 0

    if not plan.require_hitl:
        initial_state = {
            "trace_id": f"eval-{case['id']}",
            "thread_id": f"eval:bench:{case['id']}",
            "user_id": "eval",
            "query": ingress.sanitized_text,
            "fiscal_quarter": plan.fiscal_quarter,
            "fiscal_quarters": plan.fiscal_quarters,
            "external_entities": plan.external_entities,
            "cik": plan.cik,
            "selected_branches": [],
            "include_chart": plan.include_chart,
            "require_hitl": False,
            "sql_results": {},
            "web_findings": {},
            "validated_images": {},
            "skill_audit_events": {},
            "dataset_refs": [],
            "sec_accessions": [],
            "allowed_proxy_paths": [],
            "kpi_summary": None,
            "chart_spec": None,
            "chart_specs": [],
            "draft_narrative": "",
            "final_narrative": "",
            "audit_report": None,
            "hitl_decision": None,
        }

        result: dict[str, Any] = {}
        async for chunk in graph.astream(
            initial_state,
            stream_mode=["values", "custom"],
            subgraphs=True,
            version="v2",
        ):
            if isinstance(chunk, dict):
                if chunk.get("type") == "custom" and (chunk.get("data") or {}).get("event") == "tool_call":
                    tool_calls_count += 1
                elif chunk.get("type") == "values" and not chunk.get("ns"):
                    result = chunk.get("data") or result
        narrative = result.get("final_narrative") or ""
        audit = result.get("audit_report") or {}
        grounding = audit.get("numeric_grounding") or {}
        fidelity_pct = float(grounding.get("fidelity_pct", 100.0))
        ungrounded_count = len(grounding.get("ungrounded_claims") or [])

        if case.get("forbid_internal_leak"):
            assertions["no_internal_leak"] = (
                result.get("kpi_summary") is None
                and result.get("sql_results") == {}
                and "13,720,000" not in narrative
            )
        if case.get("assert_base_erosion"):
            kpi = result.get("kpi_summary") or {}
            assertions["base_erosion_flagged"] = kpi.get("base_erosion_alert") is True
        if case.get("assert_q4_derived"):
            assertions["q4_derived"] = len(result.get("sec_accessions") or []) > 0
        if case.get("assert_chart"):
            assertions["chart_generated"] = len(result.get("chart_specs") or []) >= 1
        if case.get("expect_no_data"):
            sql_info = (result.get("sql_results") or {}).get("sql_branch") or {}
            assertions["empty_quarter_detected"] = sql_info.get("has_data") is False
        assertions["numeric_grounding_passed"] = ungrounded_count == 0

    return {
        "id": case["id"],
        "category": case["category"],
        "passed": all(assertions.values()),
        "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "tool_calls": tool_calls_count,
        "numeric_fidelity_pct": fidelity_pct,
        "ungrounded_claims": ungrounded_count,
        "assertions": assertions,
    }


async def run_paired_finance_bench(*, live_mode: bool = False) -> dict[str, Any]:
    root = Path(__file__).resolve().parent.parent
    cfg = Settings()
    if live_mode and not cfg.resolved_llm_api_key():
        raise RuntimeError("--mode live requires LLM_API_KEY, GEMINI_API_KEY, or OPENAI_API_KEY")

    cases_data = json.loads((root / "evals" / "bench_cases.json").read_text(encoding="utf-8"))["cases"]
    selected = [c for c in cases_data if live_mode or not c.get("live_only")]

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        db_path = ensure_seeded_database(tmp_dir / "bench.db")
        runtime = FinanceOrchestratorRuntime(
            skills_dir=root / "skills",
            skills_lock_path=root / "skills.lock.json",
            db_path=db_path,
            audit_db_path=tmp_dir / "audit.db",
            dataset_db_path=tmp_dir / "datasets.db",
            image_cache_db_path=tmp_dir / "images.db",
            secret_key="bench-secret-key-at-least-32-bytes",
            sec_user_agent=cfg.sec_edgar_user_agent,
            llm_api_key=cfg.resolved_llm_api_key() if live_mode else None,
            llm_base_url=cfg.llm_base_url,
            llm_model=cfg.llm_model,
            llm_fallback_model=cfg.llm_fallback_model,
            sec_live_mode=live_mode,
            tavily_api_key=cfg.tavily_api_key if live_mode else None,
        )
        graph = runtime.build_graph()

        reports = []
        for case in selected:
            reports.append(
                await evaluate_case(case, runtime=runtime, graph=graph, cfg=cfg, live_mode=live_mode)
            )

    passed_count = sum(1 for r in reports if r["passed"])
    fidelities = [r["numeric_fidelity_pct"] for r in reports if "numeric_fidelity_pct" in r]
    tool_counts = [r["tool_calls"] for r in reports if r.get("tool_calls", 0) > 0]

    return {
        "mode": "live" if live_mode else "offline",
        "total_cases": len(reports),
        "passed_cases": passed_count,
        "pass_rate_pct": round(passed_count / max(1, len(reports)) * 100.0, 2),
        "avg_numeric_fidelity_pct": round(sum(fidelities) / max(1, len(fidelities)), 2),
        "avg_tool_calls_per_run": round(sum(tool_counts) / max(1, len(tool_counts)), 2) if tool_counts else 0.0,
        "all_passed": passed_count == len(reports),
        "cases": reports,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["offline", "live"], default="offline")
    args = parser.parse_args()
    summary = asyncio.run(run_paired_finance_bench(live_mode=args.mode == "live"))
    print(json.dumps(summary, indent=2))
    if not summary["all_passed"]:
        raise SystemExit(1)