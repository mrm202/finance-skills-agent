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


def test_null_metric_rows_excluded_from_period_count_and_nse_typo_routing() -> None:
    plan = route_finance_query("Analyse top 5 NSE Stockes across last 6 quarters and show visualisations")
    assert plan.selected_branches == ["web_branch"]
    assert plan.external_entities == []
    assert plan.include_chart is True

    store = SignedDatasetStore("null-period-secret-key-32-bytes")
    meta = store.put(
        [
            {"symbol": "HDFCBANK.NS", "company": "HDFC Bank", "currency": "INR", "unit": "INR Crores (₹ Cr)", "period": "2025-Q2", "revenue": 85346.5, "net_income": 16257.9},
            {"symbol": "HDFCBANK.NS", "company": "HDFC Bank", "currency": "INR", "unit": "INR Crores (₹ Cr)", "period": "2025-Q3", "revenue": None, "net_income": None},
            {"symbol": "RELIANCE.NS", "company": "Reliance", "currency": "INR", "unit": "INR Crores (₹ Cr)", "period": "2025-Q2", "revenue": 243632.0, "net_income": 26994.0},
            {"symbol": "RELIANCE.NS", "company": "Reliance", "currency": "INR", "unit": "INR Crores (₹ Cr)", "period": "2025-Q3", "revenue": 250000.0, "net_income": 21000.0},
        ]
    )
    agg = aggregate_verified_dataset(
        store=store,
        dataset_ref_id=meta["dataset_ref_id"],
        group_by=["company"],
        metrics={"revenue": "sum", "net_income": "sum"},
        common_periods_only=False,
    )
    by_co = {r["company"]: r for r in agg["rows"]}
    assert by_co["HDFC Bank"]["period_count"] == 1
    assert by_co["Reliance"]["period_count"] == 2
    assert agg["period_coverage_warning"] is not None

    common = aggregate_verified_dataset(
        store=store,
        dataset_ref_id=meta["dataset_ref_id"],
        group_by=["company"],
        metrics={"revenue": "sum", "net_income": "sum"},
        common_periods_only=True,
    )
    assert common["common_periods_used"] == ["2025-Q2"]


@pytest.mark.asyncio
async def test_screener_quarterly_parser_and_backfill() -> None:
    from src.tools.market_data import (
        _fetch_screener_india_quarterly,
        parse_screener_quarters_html,
        parse_screener_statements_html,
    )

    sample_html = """
    <html><body>
      <h1>HDFC Bank Ltd</h1>
      <section id="quarters">
        <table>
          <thead>
            <tr><th></th><th>Jun 2025</th><th>Sep 2025</th><th>Dec 2025</th><th>Mar 2026</th><th>Jun 2026</th><th>Sep 2026</th></tr>
          </thead>
          <tbody>
            <tr><td>Revenue +</td><td>87,372</td><td>86,994</td><td>87,067</td><td>87,182</td><td>90,575</td><td>95,132</td></tr>
            <tr><td>Operating Profit</td><td>25,000</td><td>26,000</td><td>27,000</td><td>28,000</td><td>29,000</td><td>30,000</td></tr>
            <tr><td>Depreciation</td><td>1,000</td><td>1,100</td><td>1,200</td><td>1,300</td><td>1,400</td><td>1,500</td></tr>
            <tr><td>Net Profit +</td><td>17,090</td><td>20,364</td><td>20,691</td><td>21,074</td><td>20,383</td><td>21,537</td></tr>
          </tbody>
        </table>
      </section>
      <section id="profit-loss">
        <table>
          <thead>
            <tr><th></th><th>Mar 2025</th><th>Mar 2026</th><th>TTM</th></tr>
          </thead>
          <tbody>
            <tr><td>Revenue +</td><td>348,615</td><td>359,956</td><td>365,000</td></tr>
            <tr><td>Operating Profit</td><td>100,000</td><td>105,000</td><td>110,000</td></tr>
            <tr><td>Net Profit +</td><td>79,219</td><td>83,685</td><td>85,000</td></tr>
          </tbody>
        </table>
      </section>
      <section id="balance-sheet">
        <table>
          <thead>
            <tr><th></th><th>Mar 2025</th><th>Mar 2026</th><th>Sep 2026</th></tr>
          </thead>
          <tbody>
            <tr><td>Borrowing</td><td>588,485</td><td>590,000</td><td>594,144</td></tr>
          </tbody>
        </table>
      </section>
      <section id="cash-flow">
        <table>
          <thead>
            <tr><th></th><th>Mar 2025</th><th>Mar 2026</th></tr>
          </thead>
          <tbody>
            <tr><td>Free Cash Flow</td><td>123,267</td><td>110,144</td></tr>
          </tbody>
        </table>
      </section>
    </body></html>
    """
    rows = parse_screener_quarters_html(sample_html, symbol="HDFCBANK.NS")
    assert len(rows) == 6
    assert rows[0]["period"] == "2025-Q2"
    assert rows[0]["revenue"] == 87372.0
    assert rows[0]["ebitda"] == 25000.0
    assert rows[0]["operating_income"] == 24000.0
    assert rows[-1]["period"] == "2026-Q3"
    assert rows[-1]["net_income"] == 21537.0
    assert rows[-1]["total_debt"] == 594144.0
    assert rows[-1]["currency"] == "INR"

    annual_rows = parse_screener_statements_html(sample_html, symbol="HDFCBANK.NS", period="annual")
    assert [r["period"] for r in annual_rows] == ["FY2025", "FY2026"]
    assert annual_rows[1]["revenue"] == 359956.0
    assert annual_rows[1]["total_debt"] == 590000.0
    assert annual_rows[1]["free_cash_flow"] == 110144.0

    mock = httpx.MockTransport(
        lambda req: (
            httpx.Response(404)
            if "/consolidated/" in str(req.url)
            else httpx.Response(200, text=sample_html)
        )
    )
    fetched = await _fetch_screener_india_quarterly("HDFCBANK.NS", transport=mock)
    assert len(fetched) == 6
    assert fetched[1]["period"] == "2025-Q3"