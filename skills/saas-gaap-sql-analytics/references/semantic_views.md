# Curated `sem_finance` Semantic Views

Only the views below are allowlisted by `sql_ast_guard.py`:

- `sem_finance_v_mrr_movements`:
  - Grain: one row per `(customer_id, fiscal_quarter)`.
  - Columns: `customer_id`, `segment`, `fiscal_quarter`, `starting_arr`, `new_arr`, `expansion_arr`, `contraction_arr`, `churned_arr`, `ending_arr`, `ending_mrr`, `one_time_services_fee`.
  - Rule: Non-GAAP ARR uses `ending_arr` (`ending_mrr * 12`) and never includes `one_time_services_fee`.
- `sem_finance_v_asc606_recognized_revenue`:
  - Grain: one row per `(fiscal_quarter, revenue_stream)`.
  - Columns: `fiscal_quarter`, `revenue_stream`, `gaap_recognized_revenue`, `cogs`, `sm_spend`, `net_cash_burn`, `ebitda`, `free_cash_flow`.
  - Rule: Always use `gaap_recognized_revenue` for ASC 606 GAAP revenue; never divide ARR by 4 or 12.
