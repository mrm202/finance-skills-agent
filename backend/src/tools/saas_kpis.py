"""Audited deterministic SaaS & GAAP financial KPI and variance-bridge engine."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from src.tools.dataset_store import SignedDatasetStore


GrowthBasis = Literal[
    "ARR YoY %",
    "ARR QoQ % (annualized)",
    "ARR QoQ % (single-quarter)",
    "GAAP Revenue YoY %",
]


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
    growth_basis: GrowthBasis = "ARR YoY %"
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
    growth_rate_pct: float
    profit_margin_pct: float
    growth_basis: str
    margin_basis: str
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
    if payload.growth_basis not in {"ARR YoY %", "GAAP Revenue YoY %"}:
        disclosures.append(
            f"Rule of 40 uses {payload.growth_basis} because 4-quarter YoY history was not present in the queried frame."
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
        growth_rate_pct=payload.growth_rate_pct,
        profit_margin_pct=payload.profit_margin_pct,
        growth_basis=payload.growth_basis,
        margin_basis=payload.margin_basis,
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


def _prior_year_quarter(fiscal_quarter: str) -> str | None:
    parts = fiscal_quarter.split("-Q")
    if len(parts) != 2 or not parts[0].isdigit():
        return None
    return f"{int(parts[0]) - 1}-Q{parts[1]}"


def _filter_single_quarter(
    rows: list[dict[str, Any]],
    fiscal_quarter: str | None,
    label: str,
) -> tuple[list[dict[str, Any]], str | None]:
    if not rows:
        raise ValueError(f"{label} dataset contains 0 rows")
    quarters_present = sorted({str(r["fiscal_quarter"]) for r in rows if r.get("fiscal_quarter")})
    if fiscal_quarter:
        filtered = [r for r in rows if str(r.get("fiscal_quarter")) == fiscal_quarter]
        if not filtered:
            raise ValueError(
                f"No rows for fiscal_quarter='{fiscal_quarter}' in {label} (available: {quarters_present})"
            )
        return filtered, fiscal_quarter
    if len(quarters_present) > 1:
        raise ValueError(
            f"{label} dataset spans multiple quarters {quarters_present}. "
            "Pass fiscal_quarter to avoid double-counting ARR/MRR balances."
        )
    return rows, (quarters_present[0] if quarters_present else None)


def compute_saas_kpis_from_store(
    store: SignedDatasetStore,
    mrr_dataset_ref_id: str,
    gaap_dataset_ref_id: str,
    *,
    fiscal_quarter: str | None = None,
) -> dict[str, Any]:
    """Compute SaaS & GAAP KPIs with true YoY growth or an explicitly labeled QoQ fallback."""
    all_mrr_rows = store.get(mrr_dataset_ref_id).rows
    all_gaap_rows = store.get(gaap_dataset_ref_id).rows

    mrr_rows, target_q = _filter_single_quarter(all_mrr_rows, fiscal_quarter, "MRR")
    gaap_rows, _ = _filter_single_quarter(all_gaap_rows, fiscal_quarter, "GAAP")

    starting_arr = sum(float(r["starting_arr"]) for r in mrr_rows)
    new_arr = sum(float(r["new_arr"]) for r in mrr_rows)
    expansion_arr = sum(float(r["expansion_arr"]) for r in mrr_rows)
    contraction_arr = sum(float(r["contraction_arr"]) for r in mrr_rows)
    churned_arr = sum(float(r["churned_arr"]) for r in mrr_rows)
    ending_mrr = sum(float(r["ending_mrr"]) for r in mrr_rows)
    ending_arr = ending_mrr * 12.0

    gaap_rev = sum(float(r["gaap_recognized_revenue"]) for r in gaap_rows)
    cogs = sum(float(r["cogs"]) for r in gaap_rows)
    sm_spend = sum(float(r["sm_spend"]) for r in gaap_rows)
    burn = sum(float(r["net_cash_burn"]) for r in gaap_rows)
    fcf = sum(float(r["free_cash_flow"]) for r in gaap_rows)

    prior_q = _prior_year_quarter(target_q) if target_q else None
    prior_rows = [r for r in all_mrr_rows if prior_q and str(r.get("fiscal_quarter")) == prior_q]
    if prior_rows:
        prior_ending_arr = sum(float(r["ending_mrr"]) for r in prior_rows) * 12.0
        growth_rate_pct = (
            (ending_arr - prior_ending_arr) / prior_ending_arr * 100.0
            if prior_ending_arr > 0
            else 0.0
        )
        growth_basis: GrowthBasis = "ARR YoY %"
    elif starting_arr > 0:
        qoq_ratio = ending_arr / starting_arr
        growth_rate_pct = ((qoq_ratio**4) - 1.0) * 100.0 if qoq_ratio > 0 else -100.0
        growth_basis = "ARR QoQ % (annualized)"
    else:
        growth_rate_pct = 0.0
        growth_basis = "ARR QoQ % (single-quarter)"

    fcf_margin_pct = (fcf / gaap_rev * 100.0) if gaap_rev > 0 else 0.0
    result = calc_saas_kpis(
        SaaSKPIInput(
            starting_arr=starting_arr,
            new_arr=new_arr,
            expansion_arr=expansion_arr,
            contraction_arr=contraction_arr,
            churned_arr=churned_arr,
            ending_active_mrr=ending_mrr,
            gaap_recognized_revenue=gaap_rev,
            cogs=cogs,
            sm_spend=sm_spend,
            net_cash_burn=burn,
            growth_rate_pct=round(growth_rate_pct, 2),
            profit_margin_pct=round(fcf_margin_pct, 2),
            growth_basis=growth_basis,
            margin_basis="FCF Margin %",
        )
    )
    return {**result.model_dump(), "gaap_recognized_revenue": round(gaap_rev, 2)}
