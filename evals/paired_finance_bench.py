"""Deterministic verifier benchmark comparing unguided baseline vs. Skill-guided execution."""

from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path

from src.config import Settings
from src.data.seed_db import ensure_seeded_database
from src.orchestrator.graph import FinanceOrchestratorRuntime
from src.orchestrator.router import route_finance_query


def run_trigger_precision_eval(evals_path: Path) -> dict[str, float]:
    data = json.loads(evals_path.read_text(encoding="utf-8"))
    cases = data["cases"]
    passed = 0
    for case in cases:
        plan = route_finance_query(case["query"])
        ok_branches = plan.selected_branches == case["expected_branches"]
        ok_chart = plan.include_chart == case.get("expected_chart", False)
        ok_hitl = plan.require_hitl == case.get("expected_hitl", False)
        if ok_branches and ok_chart and ok_hitl:
            passed += 1
    accuracy = round(passed / len(cases) * 100.0, 2)
    return {"total": len(cases), "passed": passed, "accuracy_pct": accuracy}


async def run_paired_finance_bench() -> dict[str, object]:
    root = Path(__file__).resolve().parent.parent
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        db_path = ensure_seeded_database(tmp_dir / "bench.db")
        runtime = FinanceOrchestratorRuntime(
            skills_dir=root / "skills",
            skills_lock_path=root / "skills.lock.json",
            db_path=db_path,
            audit_db_path=tmp_dir / "audit.db",
            secret_key="bench-secret-key-at-least-32-bytes",
            sec_user_agent="DamcoBench/1.0 (bench@example.com)",
        )
        graph = runtime.build_graph()
        result = await graph.ainvoke(
            {
                "trace_id": "bench-1",
                "thread_id": "bench:eval:1",
                "user_id": "eval",
                "query": (
                    "Compare our Q3 internal SaaS ARR, NRR, and GRR against Datadog's "
                    "latest 10-Q/10-K revenue trend and plot an interactive ARR waterfall"
                ),
                "fiscal_quarter": "2026-Q3",
                "cik": None,
                "selected_branches": [],
                "include_chart": True,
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
                "draft_narrative": "",
                "final_narrative": "",
                "audit_report": None,
                "hitl_decision": None,
            }
        )

        kpi = result["kpi_summary"]
        assertions = {
            "arr_reconciled": kpi["arr_reconciled"] is True,
            "gaap_not_arr_div_4": abs(kpi["gaap_vs_arr_timing_gap"]) == 5000.0,
            "grr_paired_and_erosion_flagged": kpi["base_erosion_alert"] is True,
            "q4_edgar_derived": "0001561550-26-000018" in result["sec_accessions"],
            "declarative_plotly_valid": result["chart_spec"]["data"][0]["type"] == "waterfall",
            "provenance_verified": result["audit_report"]["provenance_verified"] is True,
        }
        return {
            "trigger_eval": run_trigger_precision_eval(root / "evals" / "trigger_evals.json"),
            "assertions": assertions,
            "all_passed": all(assertions.values()),
        }


if __name__ == "__main__":
    report = asyncio.run(run_paired_finance_bench())
    print(json.dumps(report, indent=2))
    if not report["all_passed"]:
        raise SystemExit(1)
