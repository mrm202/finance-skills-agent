---
name: executive-plotly-viz
description: >-
  Construct Pydantic-validated declarative Plotly JSON chart specifications from
  verified SQL and SEC datasets. Use when the analyst requests interactive
  graphs, trendlines, waterfalls, or retention charts. Do NOT generate raw
  executable Python plotting scripts.
license: Apache-2.0
compatibility: Requires declarative build_validated_plotly_spec host tool
metadata:
  owner: bi-visualization-platform
  version: "1.0.0"
  branch_scope: synthesizer
  include_tools: "build_validated_plotly_spec"
---

# Executive Declarative Plotly Visualization

Build interactive, source-faithful Plotly Figure JSON specifications without executing LLM-generated Python.

## Procedure

1. Never emit Python `matplotlib`/`plotly` scripts or `exec()` payloads.
2. Select chart grammar via `references/chart_grammar.md`: `waterfall` for ARR movement bridges, `grouped_bar` for segment/peer revenue comparisons, or `line` for multi-quarter trends. Avoid dual Y-axes.
3. Call `build_validated_plotly_spec` passing a `ChartSpecRequest` bound strictly to an active `dataset_ref_id` rather than transcribing data arrays manually.
4. For ARR movement waterfalls, follow `references/waterfall_schema.json` and apply `assets/plotly_theme.json` institutional formatting (`$M`, `%`, `bps`).
