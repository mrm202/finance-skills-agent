# Financial Chart Grammar Matrix

| Analytical Intent | Recommended `chart_type` | Constraints |
|---|---|---|
| ARR bridge (`Starting -> New -> Expansion -> Contraction -> Churn -> Ending`) | `waterfall` | Must reconcile to ending ARR |
| Internal vs. peer revenue comparison | `grouped_bar` | Single currency/unit axis |
| Multi-quarter revenue / retention trajectory | `line` | Explicit fiscal quarter ordering |
