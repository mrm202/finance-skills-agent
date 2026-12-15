# ARR Waterfall & Variance Bridge Rules

- `Ending ARR = Starting ARR + New ARR + Expansion ARR - Contraction ARR - Churned ARR`
- Reconcile computed bridge total against `ending_active_mrr * 12`. Any discrepancy > `$0.01` must raise an explicit reconciliation warning.
