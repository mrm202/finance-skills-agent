---
name: financial-reconciliation
description: >-
  Reconcile internal warehouse metrics against external SEC filings or global
  market datasets, aggregate verified datasets deterministically, decompose
  period-over-period variances, and produce CFO-ready narratives. Use when
  synthesizing multi-branch outputs or auditing metric discrepancies. Do NOT
  run raw SQL or web scrapes.
license: Apache-2.0
compatibility: Requires host deterministic KPI, aggregation, and variance tools
metadata:
  owner: finops-controller
  version: "1.4.0"
  branch_scope: synthesizer
  include_tools: "calc_saas_kpis calc_variance_bridge aggregate_dataset query_dataset"
---

# Executive Financial Reconciliation

Synthesize verified SQL frames, external market datasets, deterministic KPI outputs, and Spotlit SEC filings into an audited executive brief.

## Procedure

1. Never compute multi-step financial arithmetic mentally or extrapolate from truncated previews; call `calc_saas_kpis`, `calc_variance_bridge`, `aggregate_dataset`, or `query_dataset` on verified `dataset_ref_id` payloads.
2. Explicitly separate non-GAAP ARR (`MRR * 12`) from ASC 606 GAAP recognized revenue, and disclose timing or deferred-revenue bridges per `references/sec_reg_g.md`.
3. Pair NRR with GRR on the identical starting cohort; flag base-erosion risk whenever `GRR < 85%` and `(NRR - GRR) > 15` percentage points.
4. Consult `references/rule_of_40_disclosures.md` to state whether Rule of 40 uses GAAP vs. ARR growth and EBITDA vs. Free Cash Flow margin.
5. Consult `references/variance_bridge.md` for ARR waterfall decomposition and cite exact `dataset_ref_id` and SEC accession numbers for every reported figure.