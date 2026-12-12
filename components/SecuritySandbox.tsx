"use client";

import { useState } from "react";
import { GlobeLock, Play, ShieldAlert, ShieldCheck, Terminal } from "lucide-react";

interface SQLProbeResult {
  allowed: boolean;
  normalized_sql: string | null;
  error: string | null;
}

interface SSRFProbeResult {
  allowed: boolean;
  canonical_url?: string;
  host?: string;
  error: string | null;
}

const SQL_PRESETS = [
  {
    label: "Writable CTE Bypass",
    tag: "BLOCK",
    sql: "WITH x AS (DELETE FROM raw_customer_quarter_metrics RETURNING *) SELECT * FROM x",
  },
  {
    label: "Stacked DROP TABLE",
    tag: "BLOCK",
    sql: "SELECT * FROM sem_finance_v_mrr_movements; DROP TABLE raw_customer_quarter_metrics;",
  },
  {
    label: "Safe Literal 'DELETE_SEAT'",
    tag: "ALLOW",
    sql: "SELECT customer_id, ending_arr FROM sem_finance_v_mrr_movements WHERE segment != 'DELETE_SEAT'",
  },
];

const SSRF_PRESETS = [
  { label: "AWS Metadata IP", tag: "BLOCK", url: "https://169.254.169.254/latest/meta-data/" },
  { label: "NAT64 IPv6 Bypass", tag: "BLOCK", url: "64:ff9b::a9fe:a9fe" },
  { label: "Parser Differential \\@", tag: "BLOCK", url: "https://trusted.com\\@127.0.0.1/logo.png" },
  { label: "Public IR HTTPS:443", tag: "ALLOW", url: "https://investors.datadoghq.com/slide.png" },
];

export function SecuritySandbox() {
  const [sqlInput, setSqlInput] = useState(SQL_PRESETS[0].sql);
  const [sqlResult, setSqlResult] = useState<SQLProbeResult | null>(null);
  const [ssrfInput, setSsrfInput] = useState(SSRF_PRESETS[0].url);
  const [ssrfResult, setSsrfResult] = useState<SSRFProbeResult | null>(null);
  const [busy, setBusy] = useState(false);

  async function runSqlProbe(sqlOverride?: string) {
    const sql = sqlOverride ?? sqlInput;
    if (sqlOverride) setSqlInput(sqlOverride);
    setBusy(true);
    try {
      const res = await fetch("/api/v1/security/test-sql", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sql }),
      });
      setSqlResult(await res.json());
    } finally {
      setBusy(false);
    }
  }

  async function runSsrfProbe(urlOverride?: string) {
    const url = urlOverride ?? ssrfInput;
    if (urlOverride) setSsrfInput(urlOverride);
    setBusy(true);
    try {
      const res = await fetch("/api/v1/security/test-ssrf", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url }),
      });
      setSsrfResult(await res.json());
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="grid gap-5 lg:grid-cols-2">
      <div className="rounded-2xl border border-slate-800/90 bg-slate-900/65 p-5 shadow-xl shadow-black/25">
        <div className="mb-3 flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <span className="inline-flex h-8 w-8 items-center justify-center rounded-lg bg-sky-500/15 text-sky-400">
              <Terminal className="h-4 w-4" />
            </span>
            <div>
              <h3 className="text-sm font-semibold text-white">SQL AST Guard Probe</h3>
              <p className="text-xs text-slate-400">
                Recursive <code>sqlglot</code> AST walk + view allowlist + <code>LIMIT</code> clamp
              </p>
            </div>
          </div>
        </div>

        <div className="mb-3 flex flex-wrap gap-1.5">
          {SQL_PRESETS.map((p) => (
            <button
              key={p.label}
              type="button"
              onClick={() => runSqlProbe(p.sql)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700/80 bg-slate-800/70 px-2.5 py-1 text-xs text-slate-200 transition hover:border-sky-500/60 hover:bg-slate-800"
            >
              <span
                className={`h-1.5 w-1.5 rounded-full ${
                  p.tag === "BLOCK" ? "bg-rose-400" : "bg-emerald-400"
                }`}
              />
              {p.label}
            </button>
          ))}
        </div>

        <textarea
          rows={3}
          value={sqlInput}
          onChange={(e) => setSqlInput(e.target.value)}
          className="w-full rounded-xl border border-slate-700/80 bg-slate-950/90 p-3 font-mono text-xs text-slate-200 focus:border-sky-500 focus:outline-none"
        />

        <button
          type="button"
          disabled={busy}
          onClick={() => runSqlProbe()}
          className="mt-3 inline-flex items-center gap-1.5 rounded-xl bg-sky-600 px-4 py-2 text-xs font-semibold text-white transition hover:bg-sky-500 disabled:opacity-50"
        >
          <Play className="h-3.5 w-3.5" />
          Validate SQL AST
        </button>

        {sqlResult && (
          <div
            className={`mt-4 rounded-xl border p-3.5 text-xs ${
              sqlResult.allowed
                ? "border-emerald-500/35 bg-emerald-950/30 text-emerald-200"
                : "border-rose-500/35 bg-rose-950/30 text-rose-200"
            }`}
          >
            <div className="mb-1.5 flex items-center gap-1.5 font-semibold">
              {sqlResult.allowed ? (
                <ShieldCheck className="h-4 w-4 text-emerald-400" />
              ) : (
                <ShieldAlert className="h-4 w-4 text-rose-400" />
              )}
              {sqlResult.allowed ? "ALLOWED (Normalized + LIMIT Clamped)" : "BLOCKED BY AST GUARD"}
            </div>
            <pre className="whitespace-pre-wrap break-all font-mono text-[11px] opacity-90">
              {sqlResult.allowed ? sqlResult.normalized_sql : sqlResult.error}
            </pre>
          </div>
        )}
      </div>

      <div className="rounded-2xl border border-slate-800/90 bg-slate-900/65 p-5 shadow-xl shadow-black/25">
        <div className="mb-3 flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <span className="inline-flex h-8 w-8 items-center justify-center rounded-lg bg-amber-500/15 text-amber-400">
              <GlobeLock className="h-4 w-4" />
            </span>
            <div>
              <h3 className="text-sm font-semibold text-white">SSRF Proxy Guard Probe</h3>
              <p className="text-xs text-slate-400">
                Single URI parser, NAT64/6to4/Teredo unwrap, HTTPS:443 pin
              </p>
            </div>
          </div>
        </div>

        <div className="mb-3 flex flex-wrap gap-1.5">
          {SSRF_PRESETS.map((p) => (
            <button
              key={p.label}
              type="button"
              onClick={() => runSsrfProbe(p.url)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700/80 bg-slate-800/70 px-2.5 py-1 text-xs text-slate-200 transition hover:border-amber-500/60 hover:bg-slate-800"
            >
              <span
                className={`h-1.5 w-1.5 rounded-full ${
                  p.tag === "BLOCK" ? "bg-rose-400" : "bg-emerald-400"
                }`}
              />
              {p.label}
            </button>
          ))}
        </div>

        <input
          type="text"
          value={ssrfInput}
          onChange={(e) => setSsrfInput(e.target.value)}
          className="w-full rounded-xl border border-slate-700/80 bg-slate-950/90 p-3 font-mono text-xs text-slate-200 focus:border-amber-500 focus:outline-none"
        />

        <button
          type="button"
          disabled={busy}
          onClick={() => runSsrfProbe()}
          className="mt-3 inline-flex items-center gap-1.5 rounded-xl bg-amber-600 px-4 py-2 text-xs font-semibold text-white transition hover:bg-amber-500 disabled:opacity-50"
        >
          <Play className="h-3.5 w-3.5" />
          Test SSRF Canonicalizer
        </button>

        {ssrfResult && (
          <div
            className={`mt-4 rounded-xl border p-3.5 text-xs ${
              ssrfResult.allowed
                ? "border-emerald-500/35 bg-emerald-950/30 text-emerald-200"
                : "border-rose-500/35 bg-rose-950/30 text-rose-200"
            }`}
          >
            <div className="mb-1.5 flex items-center gap-1.5 font-semibold">
              {ssrfResult.allowed ? (
                <ShieldCheck className="h-4 w-4 text-emerald-400" />
              ) : (
                <ShieldAlert className="h-4 w-4 text-rose-400" />
              )}
              {ssrfResult.allowed ? "CANONICALIZED HTTPS:443" : "BLOCKED BY SSRF GUARD"}
            </div>
            <pre className="whitespace-pre-wrap break-all font-mono text-[11px] opacity-90">
              {ssrfResult.allowed ? ssrfResult.canonical_url : ssrfResult.error}
            </pre>
          </div>
        )}
      </div>
    </div>
  );
}
