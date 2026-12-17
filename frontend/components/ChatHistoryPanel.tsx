"use client";

import { useMemo, useState } from "react";
import {
  AlertTriangle,
  BarChart3,
  CheckCircle2,
  Clock,
  History,
  MessageSquarePlus,
  Search,
  Sparkles,
  Trash2,
  X,
  XCircle,
} from "lucide-react";

export interface SavedChatSessionSummary {
  thread_id: string;
  tenant_id: string;
  user_id: string;
  session_id: string;
  title: string;
  created_at: string;
  updated_at: string;
  run_count: number;
  last_status: string;
  latest_query?: string | null;
  llm_mode?: string | null;
  elapsed_ms?: number | null;
  interrupted?: boolean;
  error_detail?: string | null;
  has_kpi?: boolean;
  has_chart?: boolean;
}

interface ChatHistoryPanelProps {
  open: boolean;
  loading: boolean;
  sessions: SavedChatSessionSummary[];
  activeSessionId: string;
  onClose: () => void;
  onSelectSession: (sessionId: string) => void;
  onDeleteSession: (sessionId: string) => void;
  onNewChat: () => void;
  onRefresh: () => void;
}

function formatRelativeTime(iso: string): string {
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return iso;
  const diffSec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
  if (diffSec < 60) return "just now";
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
  return new Date(ts).toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function StatusBadge({ status }: { status: string }) {
  if (status === "completed") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-[10px] font-medium text-emerald-300">
        <CheckCircle2 className="h-2.5 w-2.5" />
        Completed
      </span>
    );
  }
  if (status === "interrupted") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full border border-amber-500/35 bg-amber-500/10 px-2 py-0.5 text-[10px] font-medium text-amber-300">
        <AlertTriangle className="h-2.5 w-2.5" />
        HITL Pending
      </span>
    );
  }
  if (status === "rejected") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full border border-amber-500/35 bg-amber-500/10 px-2 py-0.5 text-[10px] font-medium text-amber-200">
        Rejected
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 rounded-full border border-rose-500/35 bg-rose-500/10 px-2 py-0.5 text-[10px] font-medium text-rose-300">
      <XCircle className="h-2.5 w-2.5" />
      Error
    </span>
  );
}

export function ChatHistoryPanel({
  open,
  loading,
  sessions,
  activeSessionId,
  onClose,
  onSelectSession,
  onDeleteSession,
  onNewChat,
  onRefresh,
}: ChatHistoryPanelProps) {
  const [search, setSearch] = useState<string>("");

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return sessions;
    return sessions.filter(
      (s) =>
        s.title.toLowerCase().includes(q) ||
        (s.latest_query ?? "").toLowerCase().includes(q) ||
        s.session_id.toLowerCase().includes(q)
    );
  }, [search, sessions]);

  if (!open) return null;

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/65 backdrop-blur-xs">
      <div
        className="flex h-full w-full max-w-md flex-col border-l border-slate-800 bg-[#080D18] shadow-2xl"
        role="dialog"
        aria-label="Saved Chat History"
      >
        <div className="flex items-center justify-between border-b border-slate-800 px-5 py-4">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-sky-500/15 text-sky-400 ring-1 ring-sky-500/30">
              <History className="h-4 w-4" />
            </div>
            <div>
              <h2 className="text-sm font-semibold text-white">Saved Chat History</h2>
              <p className="text-[11px] text-slate-400">
                Persisted runs, KPIs, charts &amp; execution traces
              </p>
            </div>
          </div>

          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={onNewChat}
              className="inline-flex items-center gap-1 rounded-lg border border-sky-500/35 bg-sky-500/15 px-2.5 py-1.5 text-xs font-medium text-sky-200 transition hover:bg-sky-500/25"
            >
              <MessageSquarePlus className="h-3.5 w-3.5" />
              New Chat
            </button>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close history"
              className="rounded-lg p-1.5 text-slate-400 transition hover:bg-slate-800 hover:text-white"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        <div className="flex items-center gap-2 border-b border-slate-800/80 px-4 py-3">
          <div className="relative flex-1">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
            <input
              type="text"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Filter past chats..."
              className="w-full rounded-lg border border-slate-800 bg-slate-950 py-1.5 pl-8 pr-3 text-xs text-slate-100 placeholder-slate-500 focus:border-sky-500 focus:outline-none"
            />
          </div>
          <button
            type="button"
            onClick={onRefresh}
            className="rounded-lg border border-slate-800 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-300 transition hover:border-slate-700 hover:text-white"
          >
            Refresh
          </button>
        </div>

        <div className="flex-1 space-y-2.5 overflow-y-auto p-4">
          {loading && sessions.length === 0 ? (
            <div className="space-y-2.5">
              {[0, 1, 2].map((i) => (
                <div
                  key={i}
                  className="h-24 animate-pulse rounded-xl border border-slate-800 bg-slate-900/50"
                />
              ))}
            </div>
          ) : filtered.length === 0 ? (
            <div className="rounded-xl border border-dashed border-slate-800 p-8 text-center text-xs text-slate-400">
              {sessions.length === 0
                ? "No saved chats yet. Run an analysis to persist your first session."
                : "No saved chats match your filter."}
            </div>
          ) : (
            filtered.map((item) => {
              const isActive = item.session_id === activeSessionId;
              return (
                <div
                  key={item.thread_id}
                  className={`group rounded-xl border p-3.5 transition ${
                    isActive
                      ? "border-sky-500/60 bg-sky-500/10"
                      : "border-slate-800/90 bg-slate-900/55 hover:border-slate-700 hover:bg-slate-900/90"
                  }`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <button
                      type="button"
                      onClick={() => onSelectSession(item.session_id)}
                      className="flex-1 text-left"
                    >
                      <div className="line-clamp-2 text-xs font-medium leading-relaxed text-slate-100">
                        {item.title}
                      </div>
                    </button>
                    <button
                      type="button"
                      onClick={() => onDeleteSession(item.session_id)}
                      aria-label={`Delete ${item.session_id}`}
                      className="rounded-md p-1 text-slate-500 opacity-70 transition hover:bg-rose-950/60 hover:text-rose-300 group-hover:opacity-100"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>

                  <button
                    type="button"
                    onClick={() => onSelectSession(item.session_id)}
                    className="mt-2.5 flex w-full flex-wrap items-center justify-between gap-2 text-left"
                  >
                    <div className="flex flex-wrap items-center gap-1.5">
                      <StatusBadge status={item.last_status} />
                      {item.run_count > 1 && (
                        <span className="rounded-full border border-sky-500/30 bg-sky-500/10 px-2 py-0.5 text-[10px] font-medium text-sky-300">
                          {item.run_count} turns
                        </span>
                      )}
                      {item.has_kpi && (
                        <span className="inline-flex items-center gap-1 rounded-full border border-slate-700 bg-slate-950/80 px-2 py-0.5 text-[10px] text-slate-300">
                          <Sparkles className="h-2.5 w-2.5 text-sky-400" />
                          KPIs
                        </span>
                      )}
                      {item.has_chart && (
                        <span className="inline-flex items-center gap-1 rounded-full border border-slate-700 bg-slate-950/80 px-2 py-0.5 text-[10px] text-slate-300">
                          <BarChart3 className="h-2.5 w-2.5 text-emerald-400" />
                          Chart
                        </span>
                      )}
                    </div>
                    <span className="inline-flex items-center gap-1 text-[10px] text-slate-400">
                      <Clock className="h-2.5 w-2.5" />
                      {formatRelativeTime(item.updated_at)}
                    </span>
                  </button>
                </div>
              );
            })
          )}
        </div>
      </div>
    </div>
  );
}
