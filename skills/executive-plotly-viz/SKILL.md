---
name: executive-plotly-viz
description: >-
  Construct Pydantic-validated declarative Plotly JSON chart specifications from
  verified SQL, SEC, and global market datasets. Use when the analyst requests
  interactive graphs, trendlines, waterfalls, comparisons, or retention charts.
  Do NOT generate raw executable Python plotting scripts or inline JSON blocks.
license: Apache-2.0
compatibility: Requires declarative build_validated_plotly_spec and build_generic_plotly_chart host tools
metadata:
  owner: bi-visualization-platform
  version: "1.1.0"
  branch_scope: synthesizer
  include_tools: "build_validated_plotly_spec build_generic_plotly_chart aggregate_dataset"
---

# Executive Declarative Plotly Visualization

Build interactive, source-faithful Plotly Figure JSON specifications without executing LLM-generated Python.

## Procedure

1. Never emit Python `matplotlib`/`plotly` scripts, `exec()` payloads, or raw Plotly JSON code fences in Markdown prose.
2. Select chart grammar via `references/chart_grammar.md`: `waterfall` for ARR movement bridges, `grouped_bar` for company/segment/metric comparisons, `bar_line_combo` for aggregate period totals, or `line`/`area` for multi-quarter or price trends. Avoid dual Y-axes.
3. Call `build_validated_plotly_spec` for internal ARR waterfalls or `build_generic_plotly_chart` for external/aggregated datasets, passing an active `dataset_ref_id` rather than transcribing data arrays manually.
4. Aggregate multi-period datasets via `aggregate_dataset` before plotting company-level totals or combined period totals.
5. For ARR movement waterfalls, follow `references/waterfall_schema.json` and apply `assets/plotly_theme.json` institutional formatting (`$M`, `%`, `bps`).