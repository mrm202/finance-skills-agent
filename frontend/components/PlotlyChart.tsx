"use client";

import { useEffect, useRef, useState } from "react";
import { BarChart3, Code2, ShieldCheck } from "lucide-react";

export interface PlotlySpec {
  data: Record<string, unknown>[];
  layout: Record<string, unknown>;
  provenance?: {
    dataset_ref_id?: string;
    template_name?: string;
    x_col?: string;
    y_col?: string;
    y_cols?: string[];
    series_col?: string | null;
  };
}

function normalizeAxisTitle(
  rawTitle: unknown
): Record<string, unknown> | undefined {
  if (typeof rawTitle === "string" && rawTitle.trim()) {
    return {
      text: rawTitle,
      font: { color: "#94A3B8", size: 12 },
      standoff: 10,
    };
  }
  if (rawTitle && typeof rawTitle === "object") {
    const obj = rawTitle as Record<string, unknown>;
    const existingFont =
      obj.font && typeof obj.font === "object"
        ? (obj.font as Record<string, unknown>)
        : {};
    return {
      ...obj,
      font: { color: "#94A3B8", size: 12, ...existingFont },
    };
  }
  return undefined;
}

function normalizeChartTitle(rawTitle: unknown): Record<string, unknown> {
  if (typeof rawTitle === "string") {
    return {
      text: rawTitle,
      x: 0.02,
      font: { color: "#F8FAFC", size: 15, family: "Inter, system-ui, sans-serif" },
    };
  }
  if (rawTitle && typeof rawTitle === "object") {
    const obj = rawTitle as Record<string, unknown>;
    return {
      x: 0.02,
      ...obj,
      font: { color: "#F8FAFC", size: 15, family: "Inter, system-ui, sans-serif" },
    };
  }
  return {
    font: { color: "#F8FAFC", size: 15, family: "Inter, system-ui, sans-serif" },
  };
}

export function PlotlyChart({ spec }: { spec: PlotlySpec }) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [showJson, setShowJson] = useState(false);

  const traceCount = Array.isArray(spec.data) ? spec.data.length : 0;
  const isMultiSeries = traceCount > 1;

  useEffect(() => {
    let active = true;
    const el = containerRef.current;
    if (!el || !spec || showJson) return;

    (async () => {
      const Plotly = (await import("plotly.js-dist-min")).default;
      if (!active || !el) return;

      const darkTraces = (spec.data || []).map((trace) => {
        if (trace.type === "waterfall") {
          return {
            ...trace,
            cliponaxis: false,
            increasing: { marker: { color: "#10B981" } },
            decreasing: { marker: { color: "#F43F5E" } },
            totals: { marker: { color: "#38BDF8" } },
            connector: { line: { color: "#334155", width: 1.5, dash: "dot" } },
            textfont: { color: "#E2E8F0", size: 12 },
          };
        }
        return trace;
      });

      const baseLayout = (spec.layout || {}) as Record<string, unknown>;
      const baseXAxis =
        baseLayout.xaxis && typeof baseLayout.xaxis === "object"
          ? (baseLayout.xaxis as Record<string, unknown>)
          : {};
      const baseYAxis =
        baseLayout.yaxis && typeof baseLayout.yaxis === "object"
          ? (baseLayout.yaxis as Record<string, unknown>)
          : {};
      const baseLegend =
        baseLayout.legend && typeof baseLayout.legend === "object"
          ? (baseLayout.legend as Record<string, unknown>)
          : {};

      const showLegend =
        typeof baseLayout.showlegend === "boolean"
          ? baseLayout.showlegend
          : isMultiSeries;

      const firstTraceX = Array.isArray(darkTraces[0]?.x)
        ? (darkTraces[0].x as unknown[])
        : [];
      const hasManyCategories = firstTraceX.length >= 7;

      const xTitle = normalizeAxisTitle(baseXAxis.title);
      const yTitle = normalizeAxisTitle(baseYAxis.title);

      await Plotly.newPlot(
        el,
        darkTraces,
        {
          ...baseLayout,
          title: normalizeChartTitle(baseLayout.title),
          font: { color: "#CBD5E1", size: 12, family: "Inter, system-ui, sans-serif" },
          paper_bgcolor: "rgba(0,0,0,0)",
          plot_bgcolor: "rgba(15, 23, 42, 0.45)",
          showlegend: showLegend,
          legend: {
            orientation: "h",
            x: 0,
            y: hasManyCategories ? -0.34 : -0.22,
            ...baseLegend,
            font: { color: "#CBD5E1", size: 11 },
            bgcolor: "rgba(0,0,0,0)",
          },
          xaxis: {
            ...baseXAxis,
            ...(xTitle ? { title: xTitle } : {}),
            automargin: true,
            tickangle: hasManyCategories ? -28 : baseXAxis.tickangle,
            gridcolor: "rgba(51, 65, 85, 0.35)",
            zerolinecolor: "rgba(51, 65, 85, 0.5)",
            tickfont: { color: "#94A3B8", size: 11 },
          },
          yaxis: {
            ...baseYAxis,
            ...(yTitle ? { title: yTitle } : {}),
            automargin: true,
            gridcolor: "rgba(51, 65, 85, 0.45)",
            zerolinecolor: "rgba(71, 85, 105, 0.7)",
            tickfont: { color: "#94A3B8", size: 11 },
          },
          hoverlabel: {
            bgcolor: "#0F172A",
            bordercolor: "#38BDF8",
            font: { color: "#F8FAFC", size: 12 },
          },
          autosize: true,
          height: showLegend ? 440 : 390,
          margin: {
            t: 72,
            l: 72,
            r: 24,
            b: showLegend ? (hasManyCategories ? 130 : 100) : 64,
          },
        },
        {
          responsive: true,
          displaylogo: false,
          modeBarButtonsToRemove: ["lasso2d", "select2d"],
        }
      );
    })();

    return () => {
      active = false;
      if (el) {
        import("plotly.js-dist-min")
          .then((mod) => mod.default.purge(el))
          .catch(() => {});
      }
    };
  }, [spec, showJson, isMultiSeries]);

  return (
    <div className="overflow-hidden rounded-2xl border border-slate-800/90 bg-slate-900/65 shadow-xl shadow-black/30 backdrop-blur-sm">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 px-4 py-3">
        <div className="flex items-center gap-2">
          <span className="inline-flex h-7 w-7 items-center justify-center rounded-lg bg-sky-500/15 text-sky-400">
            <BarChart3 className="h-3.5 w-3.5" />
          </span>
          <div>
            <h3 className="text-xs font-semibold text-slate-100">
              Interactive Declarative Plotly Chart
            </h3>
            <p className="text-[11px] text-slate-400">
              Pydantic v2 validated · hydrated from verified out-of-band dataset (zero{" "}
              <code>exec()</code>)
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2">
          {spec.provenance?.dataset_ref_id && (
            <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/25 bg-emerald-500/10 px-2.5 py-0.5 font-mono text-[10px] text-emerald-300">
              <ShieldCheck className="h-3 w-3" />
              {spec.provenance.dataset_ref_id.slice(0, 18)}…
            </span>
          )}
          <button
            type="button"
            onClick={() => setShowJson((v) => !v)}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-700/80 bg-slate-800/70 px-2.5 py-1 text-[11px] font-medium text-slate-300 transition hover:border-slate-600 hover:text-white"
          >
            <Code2 className="h-3 w-3" />
            {showJson ? "Chart View" : "JSON Spec"}
          </button>
        </div>
      </div>

      <div className="p-3">
        {showJson ? (
          <pre className="max-h-[420px] overflow-auto rounded-xl border border-slate-800 bg-slate-950/90 p-3 font-mono text-[11px] text-sky-200">
            {JSON.stringify(spec, null, 2)}
          </pre>
        ) : (
          <div ref={containerRef} className="min-h-[390px] w-full" />
        )}
      </div>
    </div>
  );
}