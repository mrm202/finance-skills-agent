"""Audited deterministic SaaS & GAAP financial KPI and variance-bridge engine."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from src.tools.dataset_store import SignedDatasetStore


class SaaSKPIInput(BaseModel):
    """Exact numeric inputs or dataset hydration reference for SaaS KPI calculations."""

    starting_arr: float = Field(..., ge=0.0)
    new_arr: float = Field(..., ge=0.0)
    expansion_arr: float = Field(..., ge=0.0)
    contraction_arr: float = Field(..., ge=0.0)
    churned_arr: float = Field(..., ge=0.0)
    ending_active_mrr: float = Field(..., ge=0.0)
    gaap_recognized_revenue: float = Field(..., ge=0.0)
    cogs: float = Field(..., ge=0.0)
    sm_spend: float = Field(..., ge=0.0)
    net_cash_burn: float
    growth_rate_pct: float
    profit_margin_pct: float
    growth_basis: Literal["ARR YoY %", "GAAP Revenue YoY %"] = "ARR YoY %"
    margin_basis: Literal["EBITDA Margin %", "FCF Margin %"] = "FCF Margin %"
    cac_scope: Literal["Blended CAC (excl. expansion ARR)", "Paid CAC (excl. expansion ARR)"] = (
        "Blended CAC (excl. expansion ARR)"
    )


class SaaSKPIResult(BaseModel):
    """Deterministic KPI output with built-in GAAP/non-GAAP sanity & erosion checks."""

    ending_arr_bridge: float
    ending_arr_from_mrr: float
    arr_mrr_reconciliation_diff: float
    arr_reconciled: bool
    nrr_pct: float
    grr_pct: float
    nrr_grr_spread_pp: float
    base_erosion_alert: bool
    base_erosion_reason: str | None
    gross_margin_pct: float
    cac_payback_months: float | None
    burn_multiple: float | None
    rule_of_40: float
    gaap_vs_arr_timing_gap: float
    disclosures: list[str]


def calc_saas_kpis(payload: SaaSKPIInput) -> SaaSKPIResult:
    """Compute exact SaaS & GAAP KPIs deterministically without LLM mental arithmetic."""
    ending_arr_bridge = round(
        payload.starting_arr
        + payload.new_arr
        + payload.expansion_arr
        - payload.contraction_arr
        - payload.churned_arr,
        2,
    )
    ending_arr_from_mrr = round(payload.ending_active_mrr * 12.0, 2)
    reconciliation_diff = round(abs(ending_arr_bridge - ending_arr_from_mrr), 2)
    arr_reconciled = reconciliation_diff <= 1.0  # $1 tolerance for monthly rounding

    if payload.starting_arr > 0:
        nrr_raw = (
            (payload.starting_arr + payload.expansion_arr - payload.contraction_arr - payload.churned_arr)
            / payload.starting_arr
            * 100.0
        )
        grr_raw = (
            (payload.starting_arr - payload.contraction_arr - payload.churned_arr)
            / payload.starting_arr
            * 100.0
        )
    else:
        nrr_raw = 0.0
        grr_raw = 0.0

    nrr_pct = round(nrr_raw, 2)
    # GRR is contractually hard-capped at 100%
    grr_pct = round(min(100.0, max(0.0, grr_raw)), 2)
    spread_pp = round(nrr_pct - grr_pct, 2)

    base_erosion_alert = grr_pct < 85.0 and spread_pp > 15.0
    base_erosion_reason = (
        f"Base erosion risk: GRR ({grr_pct:.2f}%) < 85% while NRR-GRR spread is {spread_pp:.2f} pp "
        f"(NRR {nrr_pct:.2f}% masks gross churn via expansion)."
        if base_erosion_alert
        else None
    )

    gross_margin_pct = (
        round((payload.gaap_recognized_revenue - payload.cogs) / payload.gaap_recognized_revenue * 100.0, 2)
        if payload.gaap_recognized_revenue > 0
        else 0.0
    )

    gm_ratio = gross_margin_pct / 100.0
    if payload.new_arr > 0 and gm_ratio > 0:
        cac_payback = round(payload.sm_spend / (payload.new_arr * gm_ratio) * 12.0, 2)
    else:
        cac_payback = None

    net_new_arr = ending_arr_bridge - payload.starting_arr
    burn_multiple = round(payload.net_cash_burn / net_new_arr, 2) if net_new_arr != 0 else None
    rule_of_40 = round(payload.growth_rate_pct + payload.profit_margin_pct, 2)
    # Compare quarterly GAAP revenue vs annualized ARR / 4 timing gap
    gaap_vs_arr_timing_gap = round(payload.gaap_recognized_revenue - (ending_arr_bridge / 4.0), 2)

    disclosures = [
        "Non-GAAP ARR (ending_mrr * 12) excludes one-time implementation/professional services fees.",
        f"Rule of 40 basis: {payload.growth_basis} + {payload.margin_basis}.",
        f"CAC Payback scope: {payload.cac_scope}.",
        "SEC Reg G: ASC 606 GAAP recognized revenue presented alongside non-GAAP ARR.",
    ]
    if not arr_reconciled:
        disclosures.append(
            f"Reconciliation warning: ARR bridge ({ending_arr_bridge:,.2f}) differs from MRR*12 ({ending_arr_from_mrr:,.2f}) by {reconciliation_diff:,.2f}."
        )

    return SaaSKPIResult(
        ending_arr_bridge=ending_arr_bridge,
        ending_arr_from_mrr=ending_arr_from_mrr,
        arr_mrr_reconciliation_diff=reconciliation_diff,
        arr_reconciled=arr_reconciled,
        nrr_pct=nrr_pct,
        grr_pct=grr_pct,
        nrr_grr_spread_pp=spread_pp,
        base_erosion_alert=base_erosion_alert,
        base_erosion_reason=base_erosion_reason,
        gross_margin_pct=gross_margin_pct,
        cac_payback_months=cac_payback,
        burn_multiple=burn_multiple,
        rule_of_40=rule_of_40,
        gaap_vs_arr_timing_gap=gaap_vs_arr_timing_gap,
        disclosures=disclosures,
    )


def calc_variance_bridge_from_dataset(
    store: SignedDatasetStore,
    dataset_ref_id: str,
    *,
    fiscal_quarter: str | None = None,
) -> dict[str, Any]:
    """Hydrate verified SQL rows from dataset_ref_id and compute ARR waterfall bucket totals."""
    dataset = store.get(dataset_ref_id)
    rows = dataset.rows
    if not rows:
        raise ValueError(f"Dataset {dataset_ref_id} contains zero rows")
    quarters = sorted({str(r["fiscal_quarter"]) for r in rows if r.get("fiscal_quarter")})
    if fiscal_quarter:
        rows = [r for r in rows if str(r.get("fiscal_quarter")) == fiscal_quarter]
        if not rows:
            raise ValueError(f"Dataset {dataset_ref_id} contains zero rows for fiscal_quarter='{fiscal_quarter}'")
    elif len(quarters) > 1:
        latest_q = quarters[-1]
        rows = [r for r in rows if str(r.get("fiscal_quarter")) == latest_q]

    starting = round(sum(float(r.get("starting_arr", 0.0)) for r in rows), 2)
    new_arr = round(sum(float(r.get("new_arr", 0.0)) for r in rows), 2)
    expansion = round(sum(float(r.get("expansion_arr", 0.0)) for r in rows), 2)
    contraction = round(sum(float(r.get("contraction_arr", 0.0)) for r in rows), 2)
    churned = round(sum(float(r.get("churned_arr", 0.0)) for r in rows), 2)
    ending_mrr = round(sum(float(r.get("ending_mrr", 0.0)) for r in rows), 2)
    ending_arr = round(starting + new_arr + expansion - contraction - churned, 2)

    return {
        "dataset_ref_id": dataset_ref_id,
        "buckets": [
            {"label": "Starting ARR", "value": starting, "measure": "absolute"},
            {"label": "New ARR", "value": new_arr, "measure": "relative"},
            {"label": "Expansion ARR", "value": expansion, "measure": "relative"},
            {"label": "Contraction ARR", "value": -contraction, "measure": "relative"},
            {"label": "Churned ARR", "value": -churned, "measure": "relative"},
            {"label": "Ending ARR", "value": ending_arr, "measure": "total"},
        ],
        "ending_mrr_x12": round(ending_mrr * 12.0, 2),
    }
