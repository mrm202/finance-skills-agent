"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  AlertTriangle,
  BarChart3,
  Bot,
  Calculator,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  Clock,
  Copy,
  Database,
  Download,
  FileCheck2,
  GitBranch,
  Globe,
  Image as ImageIcon,
  Layers,
  Lock,
  Maximize2,
  Search,
  ShieldAlert,
  Terminal,
  Wrench,
  X,
} from "lucide-react";

export type TraceEventKind =
  | "route"
  | "agent"
  | "tool"
  | "skill"
  | "sql"
  | "sec"
  | "web"
  | "kpi"
  | "aggregate"
  | "image"
  | "chart"
  | "audit"
  | "hitl"
  | "security";

export interface StreamEventItem {
  id: string;
  ts: string;
  offsetMs: number;
  ns: string;
  type: TraceEventKind;
  label: string;
  summary: string;
  durationMs?: number;
  status?: string;
  turnNumber?: number;
  data?: Record<string, unknown>;
}

export type LogLevel = "info" | "success" | "warn" | "error" | "security";

export interface TraceLogItem {
  id: string;
  ts: string;
  offsetMs: number;
  stage: string;
  level: LogLevel;
  message: string;
  durationMs?: number;
  turnNumber?: number;
  details?: Record<string, unknown>;
}

export interface ClarificationOption {
  label: string;
  reply: string;
}

export interface ClarificationQuestion {
  id: string;
  question: string;
  options: ClarificationOption[];
}

export interface RunTelemetry {
  traceId?: string;
  threadId?: string;
  ingressLatencyMs?: number;
  serverElapsedMs?: number;
  baseElapsedMs?: number;
  startedAtMs?: number;
  selectedBranches: string[];
  completedBranches: string[];
  llmMode?: string;
  resolvedSymbols?: string[];
  currencies?: string[];
  clarificationAsked?: boolean;
  clarificationQuestions?: ClarificationQuestion[];
}

interface ExecutionTracePanelProps {
  running: boolean;
  interrupted: boolean;
  hasError: boolean;
  telemetry: RunTelemetry;
  events: StreamEventItem[];
  traceLogs: TraceLogItem[];
}

function formatOffset(ms: number): string {
  if (ms < 1000) return `+${Math.max(0, Math.round(ms))}ms`;
  return `+${(ms / 1000).toFixed(2)}s`;
}

function formatClock(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleTimeString([], {
    hour12: false,
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function formatRawValue(val: unknown): string {
  if (typeof val === "string") return val;
  try {
    return JSON.stringify(val, null, 2);
  } catch {
    return String(val);
  }
}

function branchBadge(ns: string, type: TraceEventKind): { label: string; cls: string } {
  if (ns.startsWith("sql_branch")) {
    return { label: "SQL Branch", cls: "border-sky-500/30 bg-sky-500/15 text-sky-300" };
  }
  if (ns.startsWith("web_branch")) {
    return { label: "SEC & Web", cls: "border-amber-500/30 bg-amber-500/15 text-amber-300" };
  }
  if (ns.startsWith("synthesize")) {
    return { label: "Synthesizer", cls: "border-emerald-500/30 bg-emerald-500/15 text-emerald-300" };
  }
  if (type === "hitl" || type === "audit") {
    return { label: "Governance", cls: "border-violet-500/30 bg-violet-500/15 text-violet-300" };
  }
  if (type === "security") {
    return { label: "Guardrail", cls: "border-rose-500/35 bg-rose-500/15 text-rose-300" };
  }
  return { label: "Orchestrator", cls: "border-slate-600/50 bg-slate-800/80 text-slate-300" };
}

function stepMeta(type: TraceEventKind) {
  switch (type) {
    case "route":
      return { icon: GitBranch, dot: "bg-indigo-400", iconCls: "text-indigo-400" };
    case "agent":
      return { icon: Bot, dot: "bg-fuchsia-400", iconCls: "text-fuchsia-400" };
    case "tool":
      return { icon: Wrench, dot: "bg-cyan-400", iconCls: "text-cyan-400" };
    case "skill":
      return { icon: Lock, dot: "bg-emerald-400", iconCls: "text-emerald-400" };
    case "sql":
      return { icon: Database, dot: "bg-sky-400", iconCls: "text-sky-400" };
    case "sec":
    case "web":
      return { icon: Globe, dot: "bg-amber-400", iconCls: "text-amber-400" };
    case "kpi":
      return { icon: Calculator, dot: "bg-teal-400", iconCls: "text-teal-400" };
    case "aggregate":
      return { icon: Layers, dot: "bg-cyan-400", iconCls: "text-cyan-400" };
    case "image":
      return { icon: ImageIcon, dot: "bg-pink-400", iconCls: "text-pink-400" };
    case "chart":
      return { icon: BarChart3, dot: "bg-blue-400", iconCls: "text-blue-400" };
    case "audit":
      return { icon: FileCheck2, dot: "bg-violet-400", iconCls: "text-violet-400" };
    case "hitl":
      return { icon: AlertTriangle, dot: "bg-amber-400", iconCls: "text-amber-400" };
    case "security":
      return { icon: ShieldAlert, dot: "bg-rose-400", iconCls: "text-rose-400" };
  }
}

function levelBadge(level: LogLevel): { text: string; cls: string } {
  switch (level) {
    case "success":
      return { text: "OK", cls: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30" };
    case "security":
      return { text: "SEC", cls: "bg-amber-500/15 text-amber-300 border-amber-500/30" };
    case "warn":
      return { text: "WARN", cls: "bg-yellow-500/15 text-yellow-300 border-yellow-500/30" };
    case "error":
      return { text: "ERR", cls: "bg-rose-500/20 text-rose-300 border-rose-500/40" };
    default:
      return { text: "INFO", cls: "bg-sky-500/15 text-sky-300 border-sky-500/30" };
  }
}

/** Collapsible, untruncated payload block with Copy and Pop-Out Fullscreen buttons. */
function CollapsiblePayload({
  title,
  value,
  badge,
  defaultOpen = false,
  onInspect,
}: {
  title: string;
  value: unknown;
  badge?: string;
  defaultOpen?: boolean;
  onInspect: (title: string, value: unknown) => void;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const [copied, setCopied] = useState(false);

  const rawText = useMemo(() => formatRawValue(value), [value]);
  const lineCount = useMemo(() => rawText.split("\n").length, [rawText]);

  function copyBlock(e: React.MouseEvent) {
    e.stopPropagation();
    navigator.clipboard?.writeText(rawText).catch(() => {});
    setCopied(true);
    setTimeout(() => setCopied(false), 1400);
  }

  return (
    <div className="rounded-lg border border-slate-800/90 bg-slate-900/75">
      <div
        role="button"
        tabIndex={0}
        onClick={() => setOpen((v) => !v)}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            setOpen((v) => !v);
          }
        }}
        className="flex cursor-pointer items-center justify-between gap-2 px-2.5 py-1.5 text-[10.5px] font-medium text-slate-300 hover:bg-slate-800/50"
      >
        <span className="flex items-center gap-1.5">
          {open ? (
            <ChevronDown className="h-3 w-3 text-sky-400" />
          ) : (
            <ChevronRight className="h-3 w-3 text-slate-500" />
          )}
          <span>{title}</span>
          {badge && (
            <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[9.5px] text-slate-400">
              {badge}
            </span>
          )}
          <span className="font-mono text-[9.5px] text-slate-500">
            ({lineCount} {lineCount === 1 ? "line" : "lines"} · {rawText.length.toLocaleString()} chars)
          </span>
        </span>
        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={copyBlock}
            title="Copy full untruncated payload"
            className="rounded border border-slate-700/80 bg-slate-950 p-1 text-slate-400 hover:text-white"
          >
            {copied ? <Check className="h-2.5 w-2.5 text-emerald-400" /> : <Copy className="h-2.5 w-2.5" />}
          </button>
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              onInspect(title, value);
            }}
            title="Open full payload in fullscreen modal"
            className="rounded border border-slate-700/80 bg-slate-950 p-1 text-slate-400 hover:text-sky-300"
          >
            <Maximize2 className="h-2.5 w-2.5" />
          </button>
        </div>
      </div>

      {open && (
        <pre className="max-h-96 overflow-auto border-t border-slate-800/80 bg-slate-950/90 p-2.5 font-mono text-[10.5px] leading-relaxed text-sky-200 whitespace-pre-wrap break-words">
          {rawText}
        </pre>
      )}
    </div>
  );
}

function StepDetailsDrawer({
  ev,
  onInspect,
}: {
  ev: StreamEventItem;
  onInspect: (title: string, value: unknown) => void;
}) {
  const data = ev.data;
  if (!data) return null;

  if (ev.type === "agent") {
    const toolCalls = Array.isArray(data.tool_calls) ? data.tool_calls : [];
    const outputContent = typeof data.output_content === "string" ? data.output_content : "";
    const inputMessages = Array.isArray(data.input_messages) ? data.input_messages : [];

    return (
      <div className="mt-2 space-y-1.5">
        <div className="flex flex-wrap gap-1.5 font-mono text-[10px] text-slate-400">
          <span className="rounded border border-fuchsia-500/30 bg-fuchsia-500/10 px-1.5 py-0.5 text-fuchsia-300">
            model: {String(data.model ?? "unknown")}
          </span>
          <span className="rounded border border-slate-800 bg-slate-900 px-1.5 py-0.5">
            action: {String(data.finish_action ?? "response")}
          </span>
          <span className="rounded border border-slate-800 bg-slate-900 px-1.5 py-0.5">
            window: {String(data.messages_in_window ?? inputMessages.length)} msgs
          </span>
        </div>

        {toolCalls.length > 0 && (
          <CollapsiblePayload
            title="Requested Tool Calls (Full Args)"
            badge={`${toolCalls.length}`}
            value={toolCalls}
            defaultOpen
            onInspect={onInspect}
          />
        )}
        {outputContent.trim().length > 0 && (
          <CollapsiblePayload
            title="Agent Output Text (Full)"
            value={outputContent}
            defaultOpen={toolCalls.length === 0}
            onInspect={onInspect}
          />
        )}
        {inputMessages.length > 0 && (
          <CollapsiblePayload
            title="Prompt / Context Messages Sent to Model (Full)"
            badge={`${inputMessages.length} msgs`}
            value={inputMessages}
            onInspect={onInspect}
          />
        )}
      </div>
    );
  }

  if (ev.type === "tool") {
    return (
      <div className="mt-2 space-y-1.5">
        <div className="flex flex-wrap gap-1.5 font-mono text-[10px] text-slate-400">
          <span className="rounded border border-cyan-500/30 bg-cyan-500/10 px-1.5 py-0.5 text-cyan-300">
            tool: {String(data.tool ?? "")}
          </span>
          {Boolean(data.tool_call_id) && (
            <span className="rounded border border-slate-800 bg-slate-900 px-1.5 py-0.5">
              id: {String(data.tool_call_id)}
            </span>
          )}
          <span
            className={`rounded border px-1.5 py-0.5 ${
              data.status === "error" || data.status === "blocked"
                ? "border-rose-500/40 bg-rose-500/15 text-rose-300"
                : "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
            }`}
          >
            status: {String(data.status ?? "success")}
          </span>
        </div>
        <CollapsiblePayload
          title="Tool Input Arguments (Full)"
          value={data.args ?? {}}
          onInspect={onInspect}
        />
        <CollapsiblePayload
          title="Tool Output Payload (Full, Untruncated)"
          value={data.output ?? null}
          onInspect={onInspect}
        />
      </div>
    );
  }

  return (
    <div className="mt-2">
      <CollapsiblePayload
        title={`${ev.label} — Full Event Payload`}
        value={data}
        defaultOpen
        onInspect={onInspect}
      />
    </div>
  );
}

export function ExecutionTracePanel({
  running,
  interrupted,
  hasError,
  telemetry,
  events,
  traceLogs,
}: ExecutionTracePanelProps) {
  const [traceView, setTraceView] = useState<"milestones" | "logs">("milestones");
  const [stepFilter, setStepFilter] = useState<"all" | "agent" | "tool" | "milestones">("all");
  const [expandedSteps, setExpandedSteps] = useState<Record<string, boolean>>({});
  const [expandedLogs, setExpandedLogs] = useState<Record<string, boolean>>({});
  const [levelFilter, setLevelFilter] = useState<LogLevel | "all">("all");
  const [searchQuery, setSearchQuery] = useState("");
  const [autoScroll, setAutoScroll] = useState(true);
  const [copied, setCopied] = useState(false);
  const [liveElapsedMs, setLiveElapsedMs] = useState(0);
  const [modalPayload, setModalPayload] = useState<{ title: string; value: unknown } | null>(null);
  const logContainerRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!running || !telemetry.startedAtMs) {
      setLiveElapsedMs(0);
      return;
    }
    setLiveElapsedMs(Math.max(0, Date.now() - telemetry.startedAtMs));
    const id = window.setInterval(() => {
      setLiveElapsedMs(Math.max(0, Date.now() - telemetry.startedAtMs!));
    }, 100);
    return () => window.clearInterval(id);
  }, [running, telemetry.startedAtMs]);

  useEffect(() => {
    if (traceView === "logs" && autoScroll && logContainerRef.current) {
      logContainerRef.current.scrollTop = logContainerRef.current.scrollHeight;
    }
  }, [traceLogs.length, traceView, autoScroll]);

  const counts = useMemo(() => {
    let agents = 0;
    let tools = 0;
    let milestones = 0;
    for (const ev of events) {
      if (ev.type === "agent") agents += 1;
      else if (ev.type === "tool") tools += 1;
      else milestones += 1;
    }
    return { agents, tools, milestones };
  }, [events]);

  const filteredEvents = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return events.filter((ev) => {
      if (stepFilter === "agent" && ev.type !== "agent") return false;
      if (stepFilter === "tool" && ev.type !== "tool") return false;
      if (stepFilter === "milestones" && (ev.type === "agent" || ev.type === "tool")) return false;
      if (!q) return true;
      return (
        ev.label.toLowerCase().includes(q) ||
        ev.summary.toLowerCase().includes(q) ||
        ev.ns.toLowerCase().includes(q) ||
        (ev.data ? JSON.stringify(ev.data).toLowerCase().includes(q) : false)
      );
    });
  }, [events, stepFilter, searchQuery]);

  const logCounts = useMemo(() => {
    const c: Record<LogLevel, number> = { info: 0, success: 0, warn: 0, error: 0, security: 0 };
    for (const l of traceLogs) c[l.level] += 1;
    return c;
  }, [traceLogs]);

  const filteredLogs = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return traceLogs.filter((log) => {
      if (levelFilter !== "all" && log.level !== levelFilter) return false;
      if (!q) return true;
      return (
        log.stage.toLowerCase().includes(q) ||
        log.message.toLowerCase().includes(q) ||
        (log.details ? JSON.stringify(log.details).toLowerCase().includes(q) : false)
      );
    });
  }, [traceLogs, levelFilter, searchQuery]);

  function toggleAllSteps(expand: boolean) {
    const next: Record<string, boolean> = {};
    if (expand) {
      for (const ev of filteredEvents) next[ev.id] = true;
    }
    setExpandedSteps(next);
  }

  function toggleAllLogs(expand: boolean) {
    const next: Record<string, boolean> = {};
    if (expand) {
      for (const log of filteredLogs) next[log.id] = true;
    }
    setExpandedLogs(next);
  }

  function copyTraceJson() {
    const payload = JSON.stringify({ telemetry, events, traceLogs }, null, 2);
    navigator.clipboard?.writeText(payload).catch(() => {});
    setCopied(true);
    setTimeout(() => setCopied(false), 1600);
  }

  function downloadJsonl() {
    const lines = [
      JSON.stringify({ kind: "telemetry", ...telemetry }),
      ...events.map((e) => JSON.stringify({ kind: "step", ...e })),
      ...traceLogs.map((l) => JSON.stringify({ kind: "log", ...l })),
    ].join("\n");
    const blob = new Blob([lines], { type: "application/x-ndjson" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `trace-${telemetry.traceId?.slice(0, 10) || "session"}.jsonl`;
    a.click();
    URL.revokeObjectURL(url);
  }

  const displayedElapsed =
    telemetry.serverElapsedMs ??
    (running ? (telemetry.baseElapsedMs ?? 0) + liveElapsedMs : (telemetry.baseElapsedMs ?? 0));

  return (
    <>
      <div className="rounded-2xl border border-slate-800/90 bg-slate-900/65 p-4 shadow-xl shadow-black/25">
        {/* Header + View Switcher */}
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 pb-3">
          <div className="flex items-center gap-2">
            <Activity
              className={`h-3.5 w-3.5 ${running ? "animate-pulse text-emerald-400" : "text-sky-400"}`}
            />
            <span className="text-xs font-semibold uppercase tracking-wider text-slate-200">
              Execution Trace
            </span>
            {running ? (
              <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-[10px] font-medium text-emerald-300 tabular-nums">
                <span className="h-1.5 w-1.5 animate-ping rounded-full bg-emerald-400" />
                {(displayedElapsed / 1000).toFixed(1)}s
              </span>
            ) : interrupted ? (
              <span className="rounded-full border border-amber-500/35 bg-amber-500/15 px-2 py-0.5 text-[10px] font-medium text-amber-300">
                Paused
              </span>
            ) : hasError ? (
              <span className="rounded-full border border-rose-500/35 bg-rose-500/15 px-2 py-0.5 text-[10px] font-medium text-rose-300">
                Error
              </span>
            ) : telemetry.serverElapsedMs ? (
              <span className="inline-flex items-center gap-1 rounded-full border border-slate-700 bg-slate-800/80 px-2 py-0.5 text-[10px] text-slate-300 tabular-nums">
                <Clock className="h-2.5 w-2.5 text-slate-400" />
                {(telemetry.serverElapsedMs / 1000).toFixed(2)}s
              </span>
            ) : null}
          </div>

          <div className="inline-flex rounded-lg border border-slate-800 bg-slate-950 p-0.5 text-[10px]">
            <button
              type="button"
              onClick={() => setTraceView("milestones")}
              className={`rounded-md px-2 py-0.5 font-medium transition ${
                traceView === "milestones"
                  ? "bg-sky-500/20 text-sky-300"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              Flow ({events.length})
            </button>
            <button
              type="button"
              onClick={() => setTraceView("logs")}
              className={`inline-flex items-center gap-1 rounded-md px-2 py-0.5 font-medium transition ${
                traceView === "logs"
                  ? "bg-emerald-500/20 text-emerald-300"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              Live Logs ({traceLogs.length})
              {logCounts.error > 0 && <span className="h-1.5 w-1.5 rounded-full bg-rose-400" />}
            </button>
          </div>
        </div>

        {/* Real Telemetry Strip */}
        {(telemetry.traceId || events.length > 0) && (
          <div className="mb-3 space-y-2 rounded-xl border border-slate-800/80 bg-slate-950/75 p-2.5">
            <div className="flex flex-wrap items-center justify-between gap-1.5 font-mono text-[10px] text-slate-400">
              <div className="flex flex-wrap items-center gap-1.5">
                {telemetry.traceId && (
                  <span className="rounded border border-slate-800 bg-slate-900 px-1.5 py-0.5 text-slate-300">
                    trace:{telemetry.traceId.slice(0, 8)}
                  </span>
                )}
                {telemetry.ingressLatencyMs !== undefined && (
                  <span className="rounded border border-emerald-500/25 bg-emerald-500/10 px-1.5 py-0.5 text-emerald-300">
                    ingress {telemetry.ingressLatencyMs.toFixed(1)}ms
                  </span>
                )}
                <span className="rounded border border-fuchsia-500/25 bg-fuchsia-500/10 px-1.5 py-0.5 text-fuchsia-300">
                  {counts.agents} LLM
                </span>
                <span className="rounded border border-cyan-500/25 bg-cyan-500/10 px-1.5 py-0.5 text-cyan-300">
                  {counts.tools} tools
                </span>
              </div>

              <div className="flex items-center gap-1">
                <button
                  type="button"
                  onClick={copyTraceJson}
                  title="Copy full untruncated trace JSON"
                  className="rounded border border-slate-800 bg-slate-900 p-1 text-slate-400 hover:border-slate-700 hover:text-white"
                >
                  {copied ? (
                    <Check className="h-3 w-3 text-emerald-400" />
                  ) : (
                    <Copy className="h-3 w-3" />
                  )}
                </button>
                <button
                  type="button"
                  onClick={downloadJsonl}
                  title="Download full trace (.jsonl)"
                  className="rounded border border-slate-800 bg-slate-900 p-1 text-slate-400 hover:border-slate-700 hover:text-white"
                >
                  <Download className="h-3 w-3" />
                </button>
              </div>
            </div>

            {telemetry.selectedBranches.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5">
                {[...telemetry.selectedBranches, "synthesize"].map((branch) => {
                  const done = telemetry.completedBranches.includes(branch);
                  const active = running && !done;
                  return (
                    <span
                      key={branch}
                      className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-medium ${
                        done
                          ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                          : active
                            ? "border-sky-500/30 bg-sky-500/10 text-sky-300"
                            : "border-slate-800 bg-slate-900 text-slate-500"
                      }`}
                    >
                      {done ? (
                        <CheckCircle2 className="h-2.5 w-2.5" />
                      ) : (
                        <span
                          className={`h-1.5 w-1.5 rounded-full ${
                            active ? "animate-pulse bg-sky-400" : "bg-slate-600"
                          }`}
                        />
                      )}
                      {branch}
                    </span>
                  );
                })}
              </div>
            )}
          </div>
        )}

        {/* Shared Search Box */}
        {(events.length > 0 || traceLogs.length > 0) && (
          <div className="relative mb-2.5">
            <Search className="pointer-events-none absolute left-2.5 top-2 h-3 w-3 text-slate-500" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search agent calls, tools, SQL, tickers, or full outputs…"
              className="w-full rounded-lg border border-slate-800 bg-slate-950 py-1.5 pl-7 pr-2.5 text-[11px] text-slate-200 placeholder-slate-500 focus:border-sky-500 focus:outline-none"
            />
          </div>
        )}

        {/* LIVE LOGS VIEW */}
        {traceView === "logs" ? (
          traceLogs.length === 0 ? (
            <p className="py-2 text-xs text-slate-400">
              Click <strong className="text-slate-200">Run Analysis</strong> to stream real backend
              execution logs, full tool inputs/outputs, and guardrail verdicts.
            </p>
          ) : (
            <div className="space-y-2">
              <div className="flex flex-wrap items-center gap-1.5">
                {(["all", "info", "success", "security", "error"] as const).map((lvl) => {
                  const count = lvl === "all" ? traceLogs.length : logCounts[lvl];
                  const active = levelFilter === lvl;
                  return (
                    <button
                      key={lvl}
                      type="button"
                      onClick={() => setLevelFilter(lvl)}
                      className={`rounded-md border px-2 py-0.5 text-[10px] font-medium uppercase transition ${
                        active
                          ? "border-sky-500/50 bg-sky-500/20 text-sky-200"
                          : "border-slate-800 bg-slate-950 text-slate-400 hover:text-slate-200"
                      }`}
                    >
                      {lvl} ({count})
                    </button>
                  );
                })}
                <div className="ml-auto flex items-center gap-1">
                  <button
                    type="button"
                    onClick={() => toggleAllLogs(Object.keys(expandedLogs).length === 0)}
                    className="rounded-md border border-slate-800 bg-slate-950 px-2 py-0.5 text-[10px] text-slate-400 hover:text-slate-200"
                  >
                    {Object.keys(expandedLogs).length === 0 ? "Expand All" : "Collapse All"}
                  </button>
                  <button
                    type="button"
                    onClick={() => setAutoScroll((v) => !v)}
                    className={`rounded-md border px-2 py-0.5 text-[10px] font-medium transition ${
                      autoScroll
                        ? "border-emerald-500/35 bg-emerald-500/10 text-emerald-300"
                        : "border-slate-800 bg-slate-950 text-slate-500"
                    }`}
                  >
                    Auto
                  </button>
                </div>
              </div>

              <div
                ref={logContainerRef}
                className="max-h-[540px] space-y-1 overflow-y-auto rounded-xl border border-slate-800 bg-slate-950 p-2.5 font-mono text-[11px]"
              >
                {filteredLogs.length === 0 ? (
                  <div className="py-4 text-center text-slate-500">No log entries match filter.</div>
                ) : (
                  filteredLogs.map((log) => {
                    const badge = levelBadge(log.level);
                    const hasDetails = Boolean(log.details && Object.keys(log.details).length > 0);
                    const isOpen = !!expandedLogs[log.id];
                    return (
                      <div
                        key={log.id}
                        className="rounded-lg border border-transparent px-1.5 py-1 hover:border-slate-800/80 hover:bg-slate-900/60"
                      >
                        <div
                          onClick={() => {
                            if (hasDetails) {
                              setExpandedLogs((prev) => ({ ...prev, [log.id]: !prev[log.id] }));
                            }
                          }}
                          className={`flex items-start gap-1.5 leading-relaxed ${
                            hasDetails ? "cursor-pointer" : ""
                          }`}
                        >
                          {hasDetails ? (
                            <span className="mt-1 shrink-0 text-slate-400">
                              {isOpen ? (
                                <ChevronDown className="h-3 w-3 text-sky-400" />
                              ) : (
                                <ChevronRight className="h-3 w-3" />
                              )}
                            </span>
                          ) : (
                            <Terminal className="mt-1 h-2.5 w-2.5 shrink-0 text-slate-600" />
                          )}
                          <div className="min-w-0 flex-1">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span className="text-[10px] text-slate-500 tabular-nums">
                                {formatClock(log.ts)}
                              </span>
                              <span className="text-[10px] text-slate-600 tabular-nums">
                                {formatOffset(log.offsetMs)}
                              </span>
                              <span
                                className={`rounded border px-1 py-0 text-[9px] font-semibold ${badge.cls}`}
                              >
                                {badge.text}
                              </span>
                              {log.turnNumber !== undefined && (
                                <span className="rounded border border-sky-500/30 bg-sky-500/10 px-1 py-0 text-[9px] font-semibold text-sky-300">
                                  T{log.turnNumber}
                                </span>
                              )}
                              <span className="text-[10.5px] font-semibold text-emerald-400">
                                [{log.stage}]
                              </span>
                              {log.durationMs !== undefined && (
                                <span className="rounded bg-slate-900 px-1 text-[10px] text-sky-300 tabular-nums">
                                  {log.durationMs.toFixed(0)}ms
                                </span>
                              )}
                            </div>
                            <p className="mt-0.5 break-words text-slate-200">{log.message}</p>
                          </div>
                        </div>

                        {hasDetails && isOpen && (
                          <div className="mt-2 ml-4">
                            <CollapsiblePayload
                              title={`${log.stage} — Full Log Payload`}
                              value={log.details}
                              defaultOpen
                              onInspect={(t, v) => setModalPayload({ title: t, value: v })}
                            />
                          </div>
                        )}
                      </div>
                    );
                  })
                )}
              </div>
            </div>
          )
        ) : events.length === 0 ? (
          <div className="space-y-3 py-2 text-xs text-slate-400">
            <p>
              Click <strong className="text-slate-200">Run Analysis</strong> to inspect the full
              execution flow: every agent call, tool invocation, input argument, and untruncated
              output.
            </p>
          </div>
        ) : (
          /* FULL FLOW VIEW */
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-1.5">
              {(
                [
                  ["all", `All (${events.length})`],
                  ["agent", `LLM (${counts.agents})`],
                  ["tool", `Tools (${counts.tools})`],
                  ["milestones", `Events (${counts.milestones})`],
                ] as const
              ).map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => setStepFilter(key)}
                  className={`rounded-md border px-2 py-0.5 text-[10px] font-medium transition ${
                    stepFilter === key
                      ? "border-sky-500/50 bg-sky-500/20 text-sky-200"
                      : "border-slate-800 bg-slate-950 text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {label}
                </button>
              ))}
              <button
                type="button"
                onClick={() => toggleAllSteps(Object.keys(expandedSteps).length === 0)}
                className="ml-auto rounded-md border border-slate-800 bg-slate-950 px-2 py-0.5 text-[10px] text-slate-400 hover:text-slate-200"
              >
                {Object.keys(expandedSteps).length === 0 ? "Expand All" : "Collapse All"}
              </button>
            </div>

            <ol className="relative max-h-[600px] space-y-2.5 overflow-y-auto border-l border-slate-800 pl-3.5 pr-1">
              {filteredEvents.map((ev) => {
                const badge = branchBadge(ev.ns, ev.type);
                const meta = stepMeta(ev.type);
                const Icon = meta.icon;
                const hasData = Boolean(ev.data && Object.keys(ev.data).length > 0);
                const isOpen = !!expandedSteps[ev.id];
                return (
                  <li
                    key={ev.id}
                    className={`relative rounded-xl border p-3 text-xs ${
                      ev.type === "security" || ev.status === "error" || ev.status === "blocked"
                        ? "border-rose-500/35 bg-rose-950/20"
                        : "border-slate-800/90 bg-slate-950/85"
                    }`}
                  >
                    <span
                      className={`absolute -left-[19px] top-4 h-2 w-2 rounded-full ${meta.dot} ring-4 ring-slate-900`}
                    />
                    <div
                      onClick={() => {
                        if (hasData) {
                          setExpandedSteps((prev) => ({ ...prev, [ev.id]: !prev[ev.id] }));
                        }
                      }}
                      className={hasData ? "cursor-pointer" : ""}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <span className="flex items-center gap-1.5 font-semibold text-slate-100">
                          <Icon className={`h-3.5 w-3.5 shrink-0 ${meta.iconCls}`} />
                          {ev.turnNumber !== undefined && (
                            <span className="rounded border border-sky-500/30 bg-sky-500/15 px-1.5 py-0.5 font-mono text-[9.5px] font-semibold text-sky-300">
                              T{ev.turnNumber}
                            </span>
                          )}
                          <span className="break-words">{ev.label}</span>
                        </span>
                        <div className="flex shrink-0 items-center gap-1.5">
                          {ev.durationMs !== undefined && (
                            <span className="rounded bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] text-sky-300 tabular-nums">
                              {ev.durationMs.toFixed(0)}ms
                            </span>
                          )}
                          <span className="font-mono text-[10px] text-slate-500 tabular-nums">
                            {formatOffset(ev.offsetMs)}
                          </span>
                          <span
                            className={`rounded-full border px-2 py-0.5 text-[10px] font-medium ${badge.cls}`}
                          >
                            {badge.label}
                          </span>
                        </div>
                      </div>
                      <p className="mt-1 break-words font-mono text-[11px] text-slate-400">
                        {ev.summary}
                      </p>
                      {hasData && (
                        <div className="mt-1.5 inline-flex items-center gap-1 text-[11px] font-medium text-sky-400 hover:text-sky-300">
                          {isOpen ? (
                            <>
                              <ChevronUp className="h-3 w-3" />
                              Hide full payload
                            </>
                          ) : (
                            <>
                              <ChevronDown className="h-3 w-3" />
                              Expand full payload (untruncated)
                            </>
                          )}
                        </div>
                      )}
                    </div>

                    {hasData && isOpen && (
                      <StepDetailsDrawer
                        ev={ev}
                        onInspect={(t, v) => setModalPayload({ title: t, value: v })}
                      />
                    )}
                  </li>
                );
              })}
            </ol>
          </div>
        )}
      </div>

      {/* Fullscreen Untruncated Payload Modal */}
      {modalPayload && (
        <div
          onClick={() => setModalPayload(null)}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm"
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="flex max-h-[90vh] w-full max-w-5xl flex-col overflow-hidden rounded-2xl border border-slate-700 bg-[#0A101D] shadow-2xl"
          >
            <div className="flex items-center justify-between border-b border-slate-800 px-4 py-3">
              <h3 className="text-xs font-semibold text-white">{modalPayload.title}</h3>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() =>
                    navigator.clipboard
                      ?.writeText(formatRawValue(modalPayload.value))
                      .catch(() => {})
                  }
                  className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1 text-[11px] text-slate-200 hover:bg-slate-700"
                >
                  <Copy className="h-3 w-3" />
                  Copy All
                </button>
                <button
                  type="button"
                  onClick={() => setModalPayload(null)}
                  className="rounded-lg border border-slate-700 bg-slate-900 p-1 text-slate-400 hover:text-white"
                >
                  <X className="h-4 w-4" />
                </button>
              </div>
            </div>
            <pre className="flex-1 overflow-auto p-4 font-mono text-xs leading-relaxed text-sky-200 whitespace-pre-wrap break-words">
              {formatRawValue(modalPayload.value)}
            </pre>
          </div>
        </div>
      )}
    </>
  );
}