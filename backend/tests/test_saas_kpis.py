"""Tests for deterministic SaaS & GAAP KPI calculations and base-erosion alerts."""

from __future__ import annotations

from pathlib import Path

from src.data.seed_db import ensure_seeded_database, execute_readonly_query
from src.tools.dataset_store import SignedDatasetStore
from src.tools.saas_kpis import SaaSKPIInput, calc_saas_kpis, calc_variance_bridge_from_dataset


def test_saas_kpis_flags_base_erosion_when_nrr_masks_churn() -> None:
    # Starting 10.78M, Expansion 3.08M, Contraction 0.81M, Churn 0.98M => GRR=83.40%, NRR=111.97%
    res = calc_saas_kpis(
        SaaSKPIInput(
            starting_arr=10_780_000.0,
            new_arr=1_650_000.0,
            expansion_arr=3_080_000.0,
            contraction_arr=810_000.0,
            churned_arr=980_000.0,
            ending_active_mrr=1_143_333.33,
            gaap_recognized_revenue=3_435_000.0,
            cogs=815_000.0,
            sm_spend=1_380_000.0,
            net_cash_burn=440_000.0,
            growth_rate_pct=27.27,
            profit_margin_pct=-8.01,
        )
    )
    assert res.arr_reconciled is True
    assert res.nrr_pct == 111.97
    assert res.grr_pct == 83.4
    assert res.base_erosion_alert is True
    assert res.base_erosion_reason is not None
    assert "Base erosion risk" in res.base_erosion_reason


def test_grr_hard_capped_at_100() -> None:
    res = calc_saas_kpis(
        SaaSKPIInput(
            starting_arr=1_000_000.0,
            new_arr=100_000.0,
            expansion_arr=200_000.0,
            contraction_arr=0.0,
            churned_arr=0.0,
            ending_active_mrr=108_333.33,
            gaap_recognized_revenue=300_000.0,
            cogs=50_000.0,
            sm_spend=100_000.0,
            net_cash_burn=10_000.0,
            growth_rate_pct=30.0,
            profit_margin_pct=15.0,
        )
    )
    assert res.grr_pct == 100.0
    assert res.nrr_pct == 120.0
    assert res.base_erosion_alert is False


def test_variance_bridge_from_signed_dataset_store(tmp_path: Path) -> None:
    db_path = ensure_seeded_database(tmp_path / "test.db")
    rows = execute_readonly_query(
        db_path, "SELECT * FROM sem_finance_v_mrr_movements WHERE fiscal_quarter = '2026-Q3'"
    )
    store = SignedDatasetStore("unit-test-secret")
    meta = store.put(rows)
    bridge = calc_variance_bridge_from_dataset(store, meta["dataset_ref_id"])
    assert bridge["buckets"][0]["label"] == "Starting ARR"
    assert bridge["buckets"][-1]["label"] == "Ending ARR"
    assert bridge["buckets"][-1]["value"] == 13_720_000.0
