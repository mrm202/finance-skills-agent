"""Declarative Pydantic-validated Plotly Figure JSON generator (zero exec())."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from src.tools.dataset_store import SignedDatasetStore
from src.tools.saas_kpis import calc_variance_bridge_from_dataset


class ChartSpecRequest(BaseModel):
    """Strict declarative visualization request bound to an active dataset_ref_id."""

    chart_type: Literal["waterfall", "grouped_bar", "line"]
    dataset_ref_id: str = Field(..., min_length=8)
    x_column: str = "label"
    y_columns: list[str] = Field(default_factory=lambda: ["value"])
    currency_format: Literal["$M", "$K", "$", "%"] = "$M"
    title: str = Field(..., min_length=3, max_length=140)
    subtitle: str = Field(default="", max_length=200)


def _scale_divisor(currency_format: str) -> tuple[float, str, str]:
    if currency_format == "$M":
        return 1_000_000.0, "$", "M"
    if currency_format == "$K":
        return 1_000.0, "$", "K"
    if currency_format == "%":
        return 1.0, "", "%"
    return 1.0, "$", ""


def build_validated_plotly_spec(
    req: ChartSpecRequest,
    store: SignedDatasetStore,
    theme_path: Path,
) -> dict[str, Any]:
    """Hydrate verified rows from dataset_ref_id and emit a validated Plotly Figure JSON."""
    theme = json.loads(theme_path.read_text(encoding="utf-8"))
    divisor, prefix, suffix = _scale_divisor(req.currency_format)
    dataset = store.get(req.dataset_ref_id)

    traces: list[dict[str, Any]] = []
    if req.chart_type == "waterfall":
        bridge = calc_variance_bridge_from_dataset(store, req.dataset_ref_id)
        buckets = bridge["buckets"]
        x_vals = [b["label"] for b in buckets]
        y_vals = [round(b["value"] / divisor, 3) for b in buckets]
        measures = [b["measure"] for b in buckets]
        wf_colors = theme["waterfall_colors"]
        traces.append(
            {
                "type": "waterfall",
                "orientation": "v",
                "measure": measures,
                "x": x_vals,
                "y": y_vals,
                "text": [f"{prefix}{v:,.2f}{suffix}" for v in y_vals],
                "textposition": "outside",
                "increasing": {"marker": {"color": wf_colors["increasing"]}},
                "decreasing": {"marker": {"color": wf_colors["decreasing"]}},
                "totals": {"marker": {"color": wf_colors["totals"]}},
                "connector": {"line": {"color": "#9CA3AF", "width": 1}},
            }
        )
    else:
        rows = dataset.rows
        if not rows:
            raise ValueError("Cannot render chart from empty dataset")
        x_vals = [r.get(req.x_column) for r in rows]
        for idx, y_col in enumerate(req.y_columns):
            if y_col not in rows[0]:
                raise ValueError(f"Column '{y_col}' not present in dataset {req.dataset_ref_id}")
            y_vals = [round(float(r[y_col]) / divisor, 3) for r in rows]
            trace_type = "bar" if req.chart_type == "grouped_bar" else "scatter"
            trace: dict[str, Any] = {
                "type": trace_type,
                "name": y_col,
                "x": x_vals,
                "y": y_vals,
                "marker": {"color": theme["colorway"][idx % len(theme["colorway"])]},
            }
            if trace_type == "scatter":
                trace["mode"] = "lines+markers"
            traces.append(trace)

    title_text = f"{req.title}<br><sup>{req.subtitle}</sup>" if req.subtitle else req.title
    figure: dict[str, Any] = {
        "data": traces,
        "layout": {
            "title": {"text": title_text},
            "font": theme["font"],
            "paper_bgcolor": theme["paper_bgcolor"],
            "plot_bgcolor": theme["plot_bgcolor"],
            "barmode": "group" if req.chart_type == "grouped_bar" else None,
            "yaxis": {"title": req.currency_format, "tickprefix": prefix, "ticksuffix": suffix},
            "margin": {"t": 70, "l": 60, "r": 30, "b": 50},
            "showlegend": req.chart_type != "waterfall",
        },
        "provenance": {
            "dataset_ref_id": req.dataset_ref_id,
            "template_name": theme["template_name"],
        },
    }
    return figure
