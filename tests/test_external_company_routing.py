"""Tests for generic routing, dynamic entity lookup, aggregation, multi-chart Plotly, and compaction."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from src.api.app import create_app
from src.config import Settings
from src.orchestrator.hooks import compact_langchain_messages_preserving_skills
from src.orchestrator.router import route_finance_query
from src.tools.dataset_store import SignedDatasetStore
from src.tools.market_data import (
    aggregate_verified_dataset,
    build_generic_plotly_spec,
    search_market_entities,
)


def _make_settings(tmp_path: Path) -> Settings:
    root = Path(__file__).resolve().parent.parent
    return Settings(
        _env_file=None,
        app_env="test",
        app_secret_key="test-secret-key-at-least-32-bytes-long",
        skills_dir=root / "skills",
        skills_lock_path=root / "skills.lock.json",
        sqlite_db_path=tmp_path / "finance.db",
        checkpoint_db_path=tmp_path / "checkpoints.db",
        audit_db_path=tmp_path / "audit.db",
        dataset_db_path=tmp_path / "datasets.db",
        image_cache_db_path=tmp_path / "images.db",
        llm_api_key=None,
        gemini_api_key=None,
        openai_api_key=None,
        tavily_api_key=None,
    )


def test_generic_router_and_word_boundary_safety() -> None:
    for q in (
        "Analyse midcap stocks and trends for Cupid Ltd",
        "Top 10 NSE Companies revenue, profit, debt and combined profit for last 6 quarters include visualisations for all",
        "Show Reliance Results and trends",
        "Top US healthcare sector companies revenue trends",
        "Analyze Ferrari stock results",
    ):
        plan = route_finance_query(q)
        assert plan.selected_branches == ["web_branch"], f"Unexpected branches for: {q}"
        assert plan.cik is None, f"Unexpected default CIK for: {q}"

    # "include" / "expenses" must NOT falsely trigger web_branch on internal SaaS queries
    internal_plan = route_finance_query("Show our internal Q3 ARR and expenses, include a waterfall chart")
    assert internal_plan.selected_branches == ["sql_branch", "kpi_branch"]
    assert internal_plan.include_chart is True


def test_external_query_offline_does_not_leak_seeded_arr_or_datadog(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path))
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/analyze",
            json={
                "tenant_id": "acme",
                "user_id": "analyst",
                "session_id": "rel-1",
                "query": "Show Reliance Results and trends",
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["kpi_summary"] is None
        assert data["sql_results"] == {}
        assert data["sec_accessions"] == []
        assert data["chart_specs"] == []
        assert "Datadog" not in data["final_narrative"]
        assert "13,720,000" not in data["final_narrative"]
        assert "TAVILY_API_KEY" in data["final_narrative"]


@pytest.mark.asyncio
async def test_dynamic_entity_resolution_works_for_arbitrary_ticker() -> None:
    mock = httpx.MockTransport(
        lambda req: httpx.Response(
            200,
            json={
                "quotes": [
                    {
                        "symbol": "CUPID.NS",
                        "longname": "Cupid Limited",
                        "exchange": "NSI",
                        "exchDisp": "NSE",
                        "quoteType": "EQUITY",
                        "sectorDisp": "Healthcare",
                    }
                ]
            },
        )
    )
    res = await search_market_entities(query="Cupid Ltd", mode="search", region="in", transport=mock)
    assert res["entities"][0]["symbol"] == "CUPID.NS"
    assert res["entities"][0]["name"] == "Cupid Limited"


def test_deterministic_aggregation_mixed_currency_guard_and_multi_charts() -> None:
    store = SignedDatasetStore("generic-test-secret-key-32-bytes")
    meta = store.put(
        [
            {"symbol": "CUPID.NS", "company": "Cupid Ltd", "currency": "INR", "unit": "INR Crores (₹ Cr)", "period": "2026-Q1", "revenue": 45.0, "net_income": 12.0, "total_debt": 5.0},
            {"symbol": "CUPID.NS", "company": "Cupid Ltd", "currency": "INR", "unit": "INR Crores (₹ Cr)", "period": "2026-Q2", "revenue": 52.0, "net_income": 15.0, "total_debt": 4.0},
            {"symbol": "TCS.NS", "company": "TCS", "currency": "INR", "unit": "INR Crores (₹ Cr)", "period": "2026-Q1", "revenue": 61200.0, "net_income": 12400.0, "total_debt": 8000.0},
            {"symbol": "TCS.NS", "company": "TCS", "currency": "INR", "unit": "INR Crores (₹ Cr)", "period": "2026-Q2", "revenue": 62600.0, "net_income": 12800.0, "total_debt": 7900.0},
        ]
    )

    agg = aggregate_verified_dataset(
        store=store,
        dataset_ref_id=meta["dataset_ref_id"],
        group_by=["period"],
        metrics={"revenue": "sum", "net_income": "sum", "total_debt": "sum"},
    )
    assert agg["rows"][0]["net_income_sum"] == 12412.0
    assert agg["rows"][1]["net_income_sum"] == 12815.0

    # Numeric sort_by must sort numerically, not lexicographically
    by_co = aggregate_verified_dataset(
        store=store,
        dataset_ref_id=meta["dataset_ref_id"],
        group_by=["company"],
        metrics={"revenue": "sum"},
        sort_by="revenue_sum",
    )
    assert by_co["rows"][0]["company"] == "Cupid Ltd"
    assert by_co["rows"][1]["company"] == "TCS"

    # Mixed-currency aggregation without grouping by currency must fail closed
    mixed = store.put(
        [
            {"symbol": "TCS.NS", "currency": "INR", "unit": "INR Crores (₹ Cr)", "period": "2026-Q1", "revenue": 61200.0},
            {"symbol": "MSFT", "currency": "USD", "unit": "USD Millions", "period": "2026-Q1", "revenue": 70000.0},
        ]
    )
    with pytest.raises(ValueError, match="mixed currencies"):
        aggregate_verified_dataset(
            store=store,
            dataset_ref_id=mixed["dataset_ref_id"],
            group_by=["period"],
            metrics={"revenue": "sum"},
        )

    theme = Path(__file__).resolve().parent.parent / "skills" / "executive-plotly-viz" / "assets" / "plotly_theme.json"
    c1 = build_generic_plotly_spec(
        store=store,
        dataset_ref_id=agg["dataset_ref_id"],
        chart_type="bar_line_combo",
        x_col="period",
        y_col="net_income_sum",
        title="Combined Quarterly Net Profit",
        theme_path=theme,
    )
    c2 = build_generic_plotly_spec(
        store=store,
        dataset_ref_id=meta["dataset_ref_id"],
        chart_type="grouped_bar",
        x_col="period",
        y_col="revenue",
        series_col="company",
        title="Quarterly Revenue by Company",
        theme_path=theme,
    )
    assert c1["data"][0]["type"] == "bar"
    assert c1["layout"]["yaxis"]["tickprefix"] == "₹"
    assert len(c2["data"]) == 2

    # Duplicate X without series_col must fail closed instead of silently overwriting
    with pytest.raises(ValueError, match="Duplicate 'period'"):
        build_generic_plotly_spec(
            store=store,
            dataset_ref_id=meta["dataset_ref_id"],
            chart_type="bar",
            x_col="period",
            y_col="revenue",
            title="Invalid single series",
            theme_path=theme,
        )


def test_compaction_never_orphans_tool_message() -> None:
    msgs = [
        SystemMessage(content="Pinned", additional_kwargs={"pinned_skill": True}),
        HumanMessage(content="Query"),
        AIMessage(content="", tool_calls=[{"id": "c1", "name": "t1", "args": {}, "type": "tool_call"}]),
        ToolMessage(content="{}", name="t1", tool_call_id="c1"),
        AIMessage(content="", tool_calls=[{"id": "c2", "name": "t2", "args": {}, "type": "tool_call"}]),
        ToolMessage(content="{}", name="t2", tool_call_id="c2"),
        AIMessage(content="", tool_calls=[{"id": "c3", "name": "t3", "args": {}, "type": "tool_call"}]),
        ToolMessage(content="{}", name="t3", tool_call_id="c3"),
    ]
    compacted = compact_langchain_messages_preserving_skills(msgs, max_unpinned=3)
    non_sys = [m for m in compacted if not isinstance(m, SystemMessage)]
    assert not isinstance(non_sys[0], ToolMessage)