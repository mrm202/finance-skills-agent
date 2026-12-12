# Canonical SaaS KPI SQL Patterns

```sql
-- ARR Waterfall + Cohort Retention Aggregation
SELECT
  fiscal_quarter,
  SUM(starting_arr) AS starting_arr,
  SUM(new_arr) AS new_arr,
  SUM(expansion_arr) AS expansion_arr,
  SUM(contraction_arr) AS contraction_arr,
  SUM(churned_arr) AS churned_arr,
  SUM(ending_arr) AS ending_arr
FROM sem_finance_v_mrr_movements
WHERE fiscal_quarter = '2026-Q3'
GROUP BY fiscal_quarter
LIMIT 500;
```
