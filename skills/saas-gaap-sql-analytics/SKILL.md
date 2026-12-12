---
name: saas-gaap-sql-analytics
description: >-
  Generate read-only PostgreSQL analytical queries against curated SaaS finance
  semantic views for ARR, MRR, NRR, GRR, cohort retention, and ASC 606 revenue.
  Use when querying internal financial database tables or KPI time series. Do NOT
  use for SEC EDGAR filings, public web research, or Plotly chart specs.
license: Apache-2.0
compatibility: Requires read-only Postgres/SQLite semantic views (sem_finance schema)
metadata:
  owner: finops-data-platform
  version: "1.2.0"
  branch_scope: sql_analyst
  include_tools: "mcp_pg_list_views mcp_pg_execute_readonly_sql"
---

# SaaS and GAAP Financial SQL Analytics

Query curated `sem_finance` semantic views to return reconciled internal financial datasets.

## Procedure

1. Inspect available semantic views via `mcp_pg_list_views` and load `references/semantic_views.md` only when table grain or join keys are uncertain.
2. Compute non-GAAP ARR strictly from active recurring subscription charges (`MRR * 12`), excluding one-time implementation and professional services fees.
3. Pull GAAP recognized revenue strictly from `sem_finance_v_asc606_recognized_revenue`; never derive GAAP revenue by dividing ARR by 4 or 12.
4. Whenever the user requests Net Revenue Retention (NRR), also compute Gross Revenue Retention (GRR) for the identical starting cohort to expose base erosion.
5. Consult `references/saas_kpi_sql.md` for canonical CTE patterns (Starting, New, Expansion, Contraction, and Churned ARR waterfall buckets).
6. Emit a single SQL `SELECT` or read-only CTE (`WITH ... SELECT`) statement with explicit date predicates and `LIMIT <= 500`, then execute via `mcp_pg_execute_readonly_sql` and return `dataset_ref_id`, exact SQL, row count, and metric basis notes.

## Edge Cases

- If fiscal vs. calendar period is unspecified, default to fiscal quarter (`fiscal_quarter`) and state the assumption explicitly.
- If a query returns zero rows or hits a schema mismatch, consult `references/edge_cases.md` once before reporting an explicit data gap; never fabricate values.
