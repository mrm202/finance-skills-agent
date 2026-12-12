"""Tests for declarative Pydantic Plotly Figure JSON builder."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.data.seed_db import ensure_seeded_database, execute_readonly_query
from src.tools.dataset_store import SignedDatasetStore
from src.tools.plotly_builder import ChartSpecRequest, build_validated_plotly_spec


def test_build_waterfall_plotly_spec_without_exec(tmp_path: Path) -> None:
    db_path = ensure_seeded_database(tmp_path / "viz.db")
    rows = execute_readonly_query(
        db_path, "SELECT * FROM sem_finance_v_mrr_movements WHERE fiscal_quarter = '2026-Q3'"
    )
    store = SignedDatasetStore("viz-secret")
    ref_id = store.put(rows)["dataset_ref_id"]
    theme_path = (
        Path(__file__).resolve().parent.parent
        / "skills"
        / "executive-plotly-viz"
        / "assets"
        / "plotly_theme.json"
    )

    fig = build_validated_plotly_spec(
        ChartSpecRequest(
            chart_type="waterfall",
            dataset_ref_id=ref_id,
            title="Q3 ARR Waterfall",
            subtitle="Source verified",
        ),
        store=store,
        theme_path=theme_path,
    )
    assert fig["data"][0]["type"] == "waterfall"
    assert fig["data"][0]["x"][0] == "Starting ARR"
    assert fig["data"][0]["y"][-1] == 13.72
    assert fig["provenance"]["dataset_ref_id"] == ref_id


def test_forged_dataset_ref_id_rejected() -> None:
    store = SignedDatasetStore("viz-secret")
    theme_path = (
        Path(__file__).resolve().parent.parent
        / "skills"
        / "executive-plotly-viz"
        / "assets"
        / "plotly_theme.json"
    )
    with pytest.raises(PermissionError, match="Invalid dataset_ref_id signature"):
        build_validated_plotly_spec(
            ChartSpecRequest(chart_type="waterfall", dataset_ref_id="ds_fake.00000000", title="Bad"),
            store=store,
            theme_path=theme_path,
        )
