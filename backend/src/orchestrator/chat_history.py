"""Persistent chat/analysis session history store (SQLite by default, optional Postgres)."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.config import build_tenant_thread_id


SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_sessions (
    thread_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    run_count INTEGER NOT NULL DEFAULT 0,
    last_status TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_chat_sessions_owner
ON chat_sessions (tenant_id, user_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS chat_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id TEXT UNIQUE NOT NULL,
    thread_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    query TEXT NOT NULL,
    include_chart INTEGER NOT NULL DEFAULT 1,
    require_hitl INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    error_detail TEXT,
    llm_mode TEXT,
    elapsed_ms REAL,
    interrupted INTEGER NOT NULL DEFAULT 0,
    interrupt_payload_json TEXT,
    hitl_decision_json TEXT,
    kpi_summary_json TEXT,
    chart_specs_json TEXT,
    validated_images_json TEXT,
    final_narrative TEXT,
    events_json TEXT,
    trace_logs_json TEXT,
    telemetry_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_chat_runs_thread
ON chat_runs (thread_id, id ASC);
"""

POSTGRES_SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_sessions (
    thread_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    run_count INTEGER NOT NULL DEFAULT 0,
    last_status TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_chat_sessions_owner
ON chat_sessions (tenant_id, user_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS chat_runs (
    id BIGSERIAL PRIMARY KEY,
    trace_id TEXT UNIQUE NOT NULL,
    thread_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    query TEXT NOT NULL,
    include_chart INTEGER NOT NULL DEFAULT 1,
    require_hitl INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    error_detail TEXT,
    llm_mode TEXT,
    elapsed_ms DOUBLE PRECISION,
    interrupted INTEGER NOT NULL DEFAULT 0,
    interrupt_payload_json TEXT,
    hitl_decision_json TEXT,
    kpi_summary_json TEXT,
    chart_specs_json TEXT,
    validated_images_json TEXT,
    final_narrative TEXT,
    events_json TEXT,
    trace_logs_json TEXT,
    telemetry_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_chat_runs_thread
ON chat_runs (thread_id, id ASC);
"""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _summarize_title(query: str) -> str:
    cleaned = " ".join(query.strip().split())
    if len(cleaned) <= 88:
        return cleaned or "Untitled financial analysis"
    return cleaned[:85].rstrip() + "..."


def _json_dumps(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value, default=str)


def _json_loads(raw: str | None, default: Any = None) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return default


def _chart_key(spec: dict[str, Any]) -> str:
    layout = spec.get("layout") if isinstance(spec.get("layout"), dict) else {}
    title_obj = layout.get("title")
    title = title_obj if isinstance(title_obj, str) else str((title_obj or {}).get("text", "") if isinstance(title_obj, dict) else "")
    prov = spec.get("provenance") if isinstance(spec.get("provenance"), dict) else {}
    return f"{prov.get('dataset_ref_id', '')}::{title}"


class StreamHistoryCollector:
    """Collects frontend-compatible events, trace logs, and telemetry from v2 LangGraph stream chunks."""

    def __init__(
        self,
        *,
        trace_id: str,
        thread_id: str,
        session_id: str,
        query: str,
        include_chart: bool,
        require_hitl: bool,
        llm_mode: str,
        ingress_latency_ms: float,
        started_at_iso: str,
    ) -> None:
        self._t0 = time.perf_counter()
        self._seq = 0
        self.telemetry: dict[str, Any] = {
            "traceId": trace_id,
            "threadId": thread_id,
            "ingressLatencyMs": round(ingress_latency_ms, 2),
            "selectedBranches": [],
            "completedBranches": [],
            "llmMode": llm_mode,
        }
        self.events: list[dict[str, Any]] = []
        self.trace_logs: list[dict[str, Any]] = [
            {
                "id": self._next_id("log"),
                "ts": started_at_iso,
                "offsetMs": 0,
                "stage": "client",
                "level": "info",
                "message": f"POST /api/v1/analyze/stream ({session_id})",
                "details": {
                    "session_id": session_id,
                    "query": query,
                    "include_chart": include_chart,
                    "require_hitl": require_hitl,
                },
            },
            {
                "id": self._next_id("meta"),
                "ts": started_at_iso,
                "offsetMs": 0,
                "stage": "gateway",
                "level": "info",
                "message": f"Stream opened (llm={llm_mode}, ingress={round(ingress_latency_ms, 2)}ms)",
            },
        ]
        self.chart_specs: list[dict[str, Any]] = []
        self.image_card: dict[str, Any] | None = None
        self.interrupt_payload: dict[str, Any] | None = None

    def _next_id(self, prefix: str) -> str:
        self._seq += 1
        return f"hist-{prefix}-{self._seq}"

    def _offset_ms(self) -> int:
        return max(0, int(round((time.perf_counter() - self._t0) * 1000.0)))

    def observe_chunk(self, chunk: Any) -> None:
        if not isinstance(chunk, dict):
            return
        ns_raw = chunk.get("ns")
        ns = " > ".join(str(part) for part in ns_raw) if isinstance(ns_raw, list) and ns_raw else "root"
        chunk_type = chunk.get("type")
        data = chunk.get("data")
        now_iso = _utc_now_iso()
        offset_ms = self._offset_ms()

        if chunk_type == "custom" and isinstance(data, dict):
            ev_name = str(data.get("event") or "custom")
            payload = data.get("data") if isinstance(data.get("data"), dict) else {}
            ev_ts = str(payload.get("ts") or now_iso)

            if ev_name == "trace_log":
                raw_level = str(payload.get("level") or "info")
                level = raw_level if raw_level in {"info", "success", "warn", "error", "security"} else "info"
                entry: dict[str, Any] = {
                    "id": self._next_id("log"),
                    "ts": ev_ts,
                    "offsetMs": offset_ms,
                    "stage": str(payload.get("stage") or ns),
                    "level": level,
                    "message": str(payload.get("message") or ""),
                }
                if isinstance(payload.get("duration_ms"), (int, float)):
                    entry["durationMs"] = payload["duration_ms"]
                if isinstance(payload.get("details"), dict):
                    entry["details"] = payload["details"]
                self.trace_logs.append(entry)
                return

            if ev_name == "route_planned":
                branches = [str(b) for b in (payload.get("selected_branches") or [])]
                self.telemetry["selectedBranches"] = branches
                if payload.get("fiscal_quarter"):
                    self.telemetry["fiscalQuarter"] = payload.get("fiscal_quarter")
                if isinstance(payload.get("external_entities"), list):
                    self.telemetry["externalEntities"] = [str(e) for e in payload.get("external_entities") or []]
                if payload.get("clarification_needed"):
                    self.telemetry["clarificationAsked"] = True
                self.events.append(
                    {
                        "id": self._next_id("route"),
                        "ts": ev_ts,
                        "offsetMs": offset_ms,
                        "ns": ns,
                        "type": "route",
                        "label": "Semantic Router Plan",
                        "summary": f"Branches: {', '.join(branches)} · Quarter: {payload.get('fiscal_quarter') or '—'}",
                        "data": payload,
                    }
                )
            elif ev_name == "clarification_needed":
                questions = payload.get("questions") if isinstance(payload.get("questions"), list) else []
                self.telemetry["clarificationAsked"] = True
                self.telemetry["clarificationQuestions"] = questions
                self.events.append(
                    {
                        "id": self._next_id("clarify"),
                        "ts": ev_ts,
                        "offsetMs": offset_ms,
                        "ns": ns,
                        "type": "route",
                        "label": "Clarifying Questions Asked",
                        "summary": f"{len(questions)} clarification question(s) requested before market fetch",
                        "data": payload,
                    }
                )
            elif ev_name == "agent_call":
                chosen = payload.get("chosen_tools") if isinstance(payload.get("chosen_tools"), list) else []
                summary = (
                    f"Requested {len(chosen)} tool(s): {', '.join(str(c) for c in chosen)}"
                    if chosen
                    else f"Final response ({len(str(payload.get('output_content') or ''))} chars)"
                )
                ev: dict[str, Any] = {
                    "id": self._next_id("agent"),
                    "ts": ev_ts,
                    "offsetMs": offset_ms,
                    "ns": ns,
                    "type": "agent",
                    "label": f"Agent Call ({payload.get('stage') or ns})",
                    "summary": summary,
                    "data": payload,
                }
                if isinstance(payload.get("duration_ms"), (int, float)):
                    ev["durationMs"] = payload["duration_ms"]
                self.events.append(ev)
            elif ev_name == "tool_call":
                status = str(payload.get("status") or "success")
                ev = {
                    "id": self._next_id("tool"),
                    "ts": ev_ts,
                    "offsetMs": offset_ms,
                    "ns": ns,
                    "type": "tool",
                    "label": f"Tool: {payload.get('tool') or 'unknown'}",
                    "summary": f"status={status} · branch={payload.get('branch') or ns}",
                    "status": status,
                    "data": payload,
                }
                if isinstance(payload.get("duration_ms"), (int, float)):
                    ev["durationMs"] = payload["duration_ms"]
                self.events.append(ev)
            elif ev_name == "skill_activated":
                self.events.append(
                    {
                        "id": self._next_id("skill"),
                        "ts": ev_ts,
                        "offsetMs": offset_ms,
                        "ns": ns,
                        "type": "skill",
                        "label": f"Skill Pinned: {payload.get('skill.name', '')}",
                        "summary": f"SHA-256 {str(payload.get('skill.sha256') or '')[:12]}… · ~{payload.get('skill.tokens_injected', 0)} tok",
                        "data": payload,
                    }
                )
            elif ev_name == "sql_executed":
                self.events.append(
                    {
                        "id": self._next_id("sql"),
                        "ts": ev_ts,
                        "offsetMs": offset_ms,
                        "ns": ns,
                        "type": "sql",
                        "label": "AST-Validated Read-Only SQL",
                        "summary": f"{payload.get('row_count', 0)} row(s) → {payload.get('dataset_ref_id', '')}",
                        "data": payload,
                    }
                )
            elif ev_name == "sec_facts_loaded":
                self.events.append(
                    {
                        "id": self._next_id("sec"),
                        "ts": ev_ts,
                        "offsetMs": offset_ms,
                        "ns": ns,
                        "type": "sec",
                        "label": f"SEC EDGAR XBRL ({payload.get('ticker') or payload.get('cik') or 'Filing'})",
                        "summary": f"{payload.get('entity_name') or ''} · {len(payload.get('quarters') or [])} quarter(s)",
                        "data": payload,
                    }
                )
            elif ev_name == "market_entities_resolved":
                syms_list = [str(s) for s in (payload.get("sample_symbols") or []) if str(s).strip()]
                existing_syms = [str(s) for s in (self.telemetry.get("resolvedSymbols") or [])]
                for s in syms_list:
                    if s not in existing_syms:
                        existing_syms.append(s)
                if existing_syms:
                    self.telemetry["resolvedSymbols"] = existing_syms
                syms = ", ".join(syms_list)
                self.events.append(
                    {
                        "id": self._next_id("ent"),
                        "ts": ev_ts,
                        "offsetMs": offset_ms,
                        "ns": ns,
                        "type": "web",
                        "label": "Market Tickers Resolved",
                        "summary": f"{payload.get('count', 0)} ticker(s) via {payload.get('mode') or 'search'}" + (f" ({syms})" if syms else ""),
                        "data": payload,
                    }
                )
            elif ev_name == "market_dataset_loaded":
                existing_syms = [str(s) for s in (self.telemetry.get("resolvedSymbols") or [])]
                for s in (payload.get("symbols") or []):
                    sym = str(s).strip()
                    if sym and sym not in existing_syms:
                        existing_syms.append(sym)
                if existing_syms:
                    self.telemetry["resolvedSymbols"] = existing_syms
                existing_ccy = [str(c) for c in (self.telemetry.get("currencies") or [])]
                for c in (payload.get("currencies") or []):
                    ccy = str(c).strip()
                    if ccy and ccy not in existing_ccy:
                        existing_ccy.append(ccy)
                if existing_ccy:
                    self.telemetry["currencies"] = existing_ccy
                self.events.append(
                    {
                        "id": self._next_id("mkt"),
                        "ts": ev_ts,
                        "offsetMs": offset_ms,
                        "ns": ns,
                        "type": "web",
                        "label": f"Market Dataset ({payload.get('kind') or 'data'})",
                        "summary": f"{payload.get('row_count', 0)} row(s) → {payload.get('dataset_ref_id') or 'none'}",
                        "data": payload,
                    }
                )
            elif ev_name == "dataset_aggregated":
                groups = ", ".join(str(g) for g in (payload.get("group_by") or []))
                self.events.append(
                    {
                        "id": self._next_id("agg"),
                        "ts": ev_ts,
                        "offsetMs": offset_ms,
                        "ns": ns,
                        "type": "aggregate",
                        "label": "Host Python Aggregation",
                        "summary": f"{payload.get('row_count', 0)} row(s) grouped by {groups or 'all'} → {payload.get('dataset_ref_id', '')}",
                        "data": payload,
                    }
                )
            elif ev_name == "kpi_computed":
                self.events.append(
                    {
                        "id": self._next_id("kpi"),
                        "ts": ev_ts,
                        "offsetMs": offset_ms,
                        "ns": ns,
                        "type": "kpi",
                        "label": "Deterministic SaaS & GAAP KPIs",
                        "summary": (
                            f"NRR {float(payload.get('nrr_pct') or 0):.1f}% · "
                            f"GRR {float(payload.get('grr_pct') or 0):.1f}% · "
                            f"R40 {float(payload.get('rule_of_40') or 0):.1f}%"
                        ),
                        "data": payload,
                    }
                )
            elif ev_name == "web_search_completed":
                self.events.append(
                    {
                        "id": self._next_id("web"),
                        "ts": ev_ts,
                        "offsetMs": offset_ms,
                        "ns": ns,
                        "type": "web",
                        "label": "Spotlit Financial Web Search",
                        "summary": f"{payload.get('result_count', 0)} source(s) via {payload.get('provider') or 'web'}",
                        "data": payload,
                    }
                )
            elif ev_name == "image_card":
                self.image_card = payload
                self.events.append(
                    {
                        "id": self._next_id("img"),
                        "ts": ev_ts,
                        "offsetMs": offset_ms,
                        "ns": ns,
                        "type": "image",
                        "label": "SSRF-Proxied Visual Verified",
                        "summary": f"{payload.get('source_host', '')} → {payload.get('proxy_url', '')}",
                        "data": payload,
                    }
                )
            elif ev_name == "chart_spec":
                key = _chart_key(payload)
                if not any(_chart_key(c) == key for c in self.chart_specs):
                    self.chart_specs.append(payload)
                prov = payload.get("provenance") if isinstance(payload.get("provenance"), dict) else {}
                self.events.append(
                    {
                        "id": self._next_id("chart"),
                        "ts": ev_ts,
                        "offsetMs": offset_ms,
                        "ns": ns,
                        "type": "chart",
                        "label": "Declarative Plotly Spec Built",
                        "summary": f"Bound to {prov.get('dataset_ref_id', 'verified')}",
                        "data": payload,
                    }
                )
            elif ev_name in ("post_model_audit", "audit_committed"):
                self.events.append(
                    {
                        "id": self._next_id("audit"),
                        "ts": ev_ts,
                        "offsetMs": offset_ms,
                        "ns": ns,
                        "type": "audit",
                        "label": "WORM Audit Ledger Committed" if ev_name == "audit_committed" else "@after_model Audit",
                        "summary": (
                            f"Row #{payload.get('audit_id')} ({payload.get('guardrail_status')})"
                            if ev_name == "audit_committed"
                            else f"provenance_verified={payload.get('provenance_verified')}"
                        ),
                        "data": payload,
                    }
                )
            elif ev_name == "hitl_interrupt":
                self.interrupt_payload = payload
                self.events.append(
                    {
                        "id": self._next_id("hitl"),
                        "ts": ev_ts,
                        "offsetMs": offset_ms,
                        "ns": ns,
                        "type": "hitl",
                        "label": "HITL interrupt() Gate Paused",
                        "summary": "Checkpointed under durability=sync; awaiting reviewer decision",
                        "data": payload,
                    }
                )
            elif ev_name == "guardrail_blocked":
                self.events.append(
                    {
                        "id": self._next_id("guard"),
                        "ts": ev_ts,
                        "offsetMs": offset_ms,
                        "ns": ns,
                        "type": "security",
                        "label": f"Guardrail Blocked ({payload.get('guard') or 'Policy'})",
                        "summary": str(payload.get("reason") or "Blocked"),
                        "status": "blocked",
                        "data": payload,
                    }
                )
        elif chunk_type == "updates" and isinstance(data, dict) and ns == "root":
            completed = list(self.telemetry.get("completedBranches") or [])
            for node_name in data.keys():
                if node_name in {"clarify", "sql_branch", "web_branch", "kpi_branch", "synthesize", "hitl_gate"} and node_name not in completed:
                    completed.append(node_name)
            self.telemetry["completedBranches"] = completed

    def mark_completed(self, elapsed_ms: float) -> None:
        self.telemetry["serverElapsedMs"] = elapsed_ms
        self.trace_logs.append(
            {
                "id": self._next_id("done"),
                "ts": _utc_now_iso(),
                "offsetMs": self._offset_ms(),
                "stage": "gateway",
                "level": "success",
                "message": f"Stream completed in {elapsed_ms}ms",
                "durationMs": elapsed_ms,
            }
        )

    def mark_error(self, detail: str) -> None:
        self.trace_logs.append(
            {
                "id": self._next_id("err"),
                "ts": _utc_now_iso(),
                "offsetMs": self._offset_ms(),
                "stage": "stream",
                "level": "error",
                "message": detail,
            }
        )


class ChatHistoryStore:
    """Durable store for past analysis sessions, runs, charts, KPIs, and trace logs."""

    @staticmethod
    def extract_market_telemetry(state_values: dict[str, Any] | None) -> tuple[list[str], list[str]]:
        """Extract resolved ticker symbols and currencies from graph state web_findings."""
        if not isinstance(state_values, dict):
            return [], []
        web_findings = state_values.get("web_findings")
        if not isinstance(web_findings, dict):
            return [], []
        wb = web_findings.get("web_branch")
        if not isinstance(wb, dict):
            return [], []

        symbols: list[str] = []
        currencies: list[str] = []

        def _add_sym(val: Any) -> None:
            s = str(val or "").strip()
            if s and s not in symbols:
                symbols.append(s)

        def _add_ccy(val: Any) -> None:
            c = str(val or "").strip()
            if c and c not in currencies:
                currencies.append(c)

        for ent in wb.get("resolved_entities") or []:
            if isinstance(ent, dict):
                _add_sym(ent.get("symbol"))
        for ds in wb.get("market_datasets") or []:
            if not isinstance(ds, dict):
                continue
            for s in ds.get("symbols") or []:
                _add_sym(s)
            for c in ds.get("currencies") or []:
                _add_ccy(c)
            for row in ds.get("rows") or []:
                if isinstance(row, dict):
                    _add_sym(row.get("symbol"))
                    _add_ccy(row.get("currency"))
        return symbols, currencies

    @classmethod
    def enrich_telemetry(
        cls,
        telemetry: dict[str, Any] | None,
        state_values: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Merge resolved symbols, currencies, and clarification state into run telemetry."""
        out = dict(telemetry or {})
        if not isinstance(state_values, dict):
            return out
        if state_values.get("fiscal_quarter") and not out.get("fiscalQuarter"):
            out["fiscalQuarter"] = state_values.get("fiscal_quarter")
        if isinstance(state_values.get("external_entities"), list) and not out.get("externalEntities"):
            out["externalEntities"] = [str(e) for e in state_values["external_entities"] if str(e).strip()]
        if isinstance(state_values.get("selected_branches"), list) and not out.get("selectedBranches"):
            out["selectedBranches"] = [str(b) for b in state_values["selected_branches"] if str(b).strip()]

        syms, ccys = cls.extract_market_telemetry(state_values)
        existing_syms = [str(s) for s in (out.get("resolvedSymbols") or []) if str(s).strip()]
        for s in syms:
            if s not in existing_syms:
                existing_syms.append(s)
        if existing_syms:
            out["resolvedSymbols"] = existing_syms

        existing_ccys = [str(c) for c in (out.get("currencies") or []) if str(c).strip()]
        for c in ccys:
            if c not in existing_ccys:
                existing_ccys.append(c)
        if existing_ccys:
            out["currencies"] = existing_ccys

        clarifications = state_values.get("clarification_questions")
        if isinstance(clarifications, list) and clarifications:
            out["clarificationAsked"] = True
            out["clarificationQuestions"] = clarifications
        return out

    def __init__(self, *, db_path: Path, database_url: str | None = None) -> None:
        self.db_path = db_path
        self.database_url = database_url
        self._use_postgres = False
        if self.database_url:
            try:
                import psycopg  # noqa: F401

                self._use_postgres = True
            except ImportError:
                self._use_postgres = False

        if self._use_postgres:
            with self._pg_connect() as conn:
                for stmt in (s.strip() for s in POSTGRES_SCHEMA.split(";") if s.strip()):
                    conn.execute(stmt)
                conn.commit()
        else:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            with self._sqlite_connect() as conn:
                conn.executescript(SQLITE_SCHEMA)

    def _sqlite_connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        return conn

    def _pg_connect(self):
        import psycopg
        from psycopg.rows import dict_row

        return psycopg.connect(self.database_url, row_factory=dict_row)

    def _ph(self) -> str:
        return "%s" if self._use_postgres else "?"

    def save_run(
        self,
        *,
        trace_id: str,
        tenant_id: str,
        user_id: str,
        session_id: str,
        query: str,
        include_chart: bool,
        require_hitl: bool,
        status: str,
        llm_mode: str | None = None,
        elapsed_ms: float | None = None,
        error_detail: str | None = None,
        interrupted: bool = False,
        interrupt_payload: Any = None,
        hitl_decision: Any = None,
        kpi_summary: Any = None,
        chart_specs: list[dict[str, Any]] | None = None,
        validated_images: Any = None,
        final_narrative: str | None = None,
        events: list[dict[str, Any]] | None = None,
        trace_logs: list[dict[str, Any]] | None = None,
        telemetry: dict[str, Any] | None = None,
    ) -> None:
        thread_id = build_tenant_thread_id(tenant_id, user_id, session_id)
        now = _utc_now_iso()
        title = _summarize_title(query)
        ph = self._ph()

        def _write(conn: Any) -> None:
            existing_run = conn.execute(
                f"SELECT trace_id FROM chat_runs WHERE trace_id = {ph}",
                (trace_id,),
            ).fetchone()
            increment = 0 if existing_run else 1

            conn.execute(
                f"""
                INSERT INTO chat_sessions (
                    thread_id, tenant_id, user_id, session_id, title,
                    created_at, updated_at, run_count, last_status
                ) VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
                ON CONFLICT(thread_id) DO UPDATE SET
                    updated_at = excluded.updated_at,
                    run_count = chat_sessions.run_count + {increment},
                    last_status = excluded.last_status
                """,
                (thread_id, tenant_id, user_id, session_id, title, now, now, 1, status),
            )
            conn.execute(
                f"""
                INSERT INTO chat_runs (
                    trace_id, thread_id, tenant_id, user_id, session_id,
                    query, include_chart, require_hitl, status, error_detail,
                    llm_mode, elapsed_ms, interrupted, interrupt_payload_json,
                    hitl_decision_json, kpi_summary_json, chart_specs_json,
                    validated_images_json, final_narrative, events_json,
                    trace_logs_json, telemetry_json, created_at, updated_at
                ) VALUES (
                    {ph}, {ph}, {ph}, {ph}, {ph},
                    {ph}, {ph}, {ph}, {ph}, {ph},
                    {ph}, {ph}, {ph}, {ph},
                    {ph}, {ph}, {ph},
                    {ph}, {ph}, {ph},
                    {ph}, {ph}, {ph}, {ph}
                )
                ON CONFLICT(trace_id) DO UPDATE SET
                    status = excluded.status,
                    error_detail = excluded.error_detail,
                    llm_mode = excluded.llm_mode,
                    elapsed_ms = excluded.elapsed_ms,
                    interrupted = excluded.interrupted,
                    interrupt_payload_json = excluded.interrupt_payload_json,
                    hitl_decision_json = excluded.hitl_decision_json,
                    kpi_summary_json = excluded.kpi_summary_json,
                    chart_specs_json = excluded.chart_specs_json,
                    validated_images_json = excluded.validated_images_json,
                    final_narrative = excluded.final_narrative,
                    events_json = excluded.events_json,
                    trace_logs_json = excluded.trace_logs_json,
                    telemetry_json = excluded.telemetry_json,
                    updated_at = excluded.updated_at
                """,
                (
                    trace_id,
                    thread_id,
                    tenant_id,
                    user_id,
                    session_id,
                    query,
                    1 if include_chart else 0,
                    1 if require_hitl else 0,
                    status,
                    error_detail,
                    llm_mode,
                    elapsed_ms,
                    1 if interrupted else 0,
                    _json_dumps(interrupt_payload),
                    _json_dumps(hitl_decision),
                    _json_dumps(kpi_summary),
                    _json_dumps(chart_specs or []),
                    _json_dumps(validated_images),
                    final_narrative or "",
                    _json_dumps(events or []),
                    _json_dumps(trace_logs or []),
                    _json_dumps(telemetry or {}),
                    now,
                    now,
                ),
            )
            conn.commit()

        if self._use_postgres:
            with self._pg_connect() as conn:
                _write(conn)
        else:
            with closing(self._sqlite_connect()) as conn:
                _write(conn)

    def update_hitl_resolution(
        self,
        *,
        tenant_id: str,
        user_id: str,
        session_id: str,
        approved: bool,
        hitl_decision: Any,
        final_narrative: str | None = None,
    ) -> None:
        thread_id = build_tenant_thread_id(tenant_id, user_id, session_id)
        now = _utc_now_iso()
        status = "completed" if approved else "rejected"
        ph = self._ph()

        def _update(conn: Any) -> None:
            latest = conn.execute(
                f"SELECT trace_id, final_narrative FROM chat_runs WHERE thread_id = {ph} ORDER BY id DESC LIMIT 1",
                (thread_id,),
            ).fetchone()
            if latest:
                resolved_narrative = final_narrative if final_narrative is not None else latest["final_narrative"]
                conn.execute(
                    f"""
                    UPDATE chat_runs
                    SET interrupted = 0,
                        status = {ph},
                        hitl_decision_json = {ph},
                        final_narrative = {ph},
                        updated_at = {ph}
                    WHERE trace_id = {ph}
                    """,
                    (status, _json_dumps(hitl_decision), resolved_narrative, now, latest["trace_id"]),
                )
            conn.execute(
                f"UPDATE chat_sessions SET last_status = {ph}, updated_at = {ph} WHERE thread_id = {ph}",
                (status, now, thread_id),
            )
            conn.commit()

        if self._use_postgres:
            with self._pg_connect() as conn:
                _update(conn)
        else:
            with closing(self._sqlite_connect()) as conn:
                _update(conn)

    def list_sessions(
        self,
        *,
        tenant_id: str,
        user_id: str,
        limit: int = 50,
        search: str | None = None,
    ) -> list[dict[str, Any]]:
        safe_limit = max(1, min(limit, 100))
        ph = self._ph()
        params: list[Any] = [tenant_id, user_id]
        search_clause = ""
        if search and search.strip():
            like = f"%{search.strip()}%"
            op = "ILIKE" if self._use_postgres else "LIKE"
            search_clause = f"AND (s.title {op} {ph} OR COALESCE(r.query, '') {op} {ph})"
            params.extend([like, like])
        params.append(safe_limit)

        sql = f"""
        SELECT
            s.thread_id,
            s.tenant_id,
            s.user_id,
            s.session_id,
            s.title,
            s.created_at,
            s.updated_at,
            s.run_count,
            s.last_status,
            r.query AS latest_query,
            r.llm_mode,
            r.elapsed_ms,
            r.interrupted,
            r.error_detail,
            CASE WHEN r.kpi_summary_json IS NOT NULL THEN 1 ELSE 0 END AS has_kpi,
            r.chart_specs_json
        FROM chat_sessions s
        LEFT JOIN chat_runs r
            ON r.id = (
                SELECT id FROM chat_runs r2
                WHERE r2.thread_id = s.thread_id
                ORDER BY r2.id DESC
                LIMIT 1
            )
        WHERE s.tenant_id = {ph} AND s.user_id = {ph}
        {search_clause}
        ORDER BY s.updated_at DESC
        LIMIT {ph}
        """

        def _query(conn: Any) -> list[dict[str, Any]]:
            rows = conn.execute(sql, tuple(params)).fetchall()
            out: list[dict[str, Any]] = []
            for row in rows:
                d = dict(row)
                charts = _json_loads(d.pop("chart_specs_json", None), [])
                d["has_kpi"] = bool(d.get("has_kpi"))
                d["has_chart"] = isinstance(charts, list) and len(charts) > 0
                d["interrupted"] = bool(d.get("interrupted"))
                out.append(d)
            return out

        if self._use_postgres:
            with self._pg_connect() as conn:
                return _query(conn)
        with closing(self._sqlite_connect()) as conn:
            return _query(conn)

    def get_session_detail(
        self,
        *,
        tenant_id: str,
        user_id: str,
        session_id: str,
    ) -> dict[str, Any] | None:
        thread_id = build_tenant_thread_id(tenant_id, user_id, session_id)
        ph = self._ph()

        def _load(conn: Any) -> dict[str, Any] | None:
            session_row = conn.execute(
                f"SELECT * FROM chat_sessions WHERE thread_id = {ph} AND tenant_id = {ph} AND user_id = {ph}",
                (thread_id, tenant_id, user_id),
            ).fetchone()
            if not session_row:
                return None
            run_rows = conn.execute(
                f"SELECT * FROM chat_runs WHERE thread_id = {ph} ORDER BY id ASC",
                (thread_id,),
            ).fetchall()
            runs: list[dict[str, Any]] = []
            for r in run_rows:
                raw = dict(r)
                runs.append(
                    {
                        "id": raw["id"],
                        "trace_id": raw["trace_id"],
                        "thread_id": raw["thread_id"],
                        "session_id": raw["session_id"],
                        "query": raw["query"],
                        "include_chart": bool(raw["include_chart"]),
                        "require_hitl": bool(raw["require_hitl"]),
                        "status": raw["status"],
                        "error_detail": raw["error_detail"],
                        "llm_mode": raw["llm_mode"],
                        "elapsed_ms": raw["elapsed_ms"],
                        "interrupted": bool(raw["interrupted"]),
                        "interrupt_payload": _json_loads(raw.get("interrupt_payload_json")),
                        "hitl_decision": _json_loads(raw.get("hitl_decision_json")),
                        "kpi_summary": _json_loads(raw.get("kpi_summary_json")),
                        "chart_specs": _json_loads(raw.get("chart_specs_json"), []),
                        "validated_images": _json_loads(raw.get("validated_images_json")),
                        "final_narrative": raw.get("final_narrative") or "",
                        "events": _json_loads(raw.get("events_json"), []),
                        "trace_logs": _json_loads(raw.get("trace_logs_json"), []),
                        "telemetry": _json_loads(raw.get("telemetry_json"), {}),
                        "created_at": raw["created_at"],
                        "updated_at": raw["updated_at"],
                    }
                )
            return {"session": dict(session_row), "runs": runs}

        if self._use_postgres:
            with self._pg_connect() as conn:
                return _load(conn)
        with closing(self._sqlite_connect()) as conn:
            return _load(conn)

    def delete_session(self, *, tenant_id: str, user_id: str, session_id: str) -> bool:
        thread_id = build_tenant_thread_id(tenant_id, user_id, session_id)
        ph = self._ph()

        def _delete(conn: Any) -> bool:
            conn.execute(
                f"DELETE FROM chat_runs WHERE thread_id = {ph} AND tenant_id = {ph} AND user_id = {ph}",
                (thread_id, tenant_id, user_id),
            )
            cur = conn.execute(
                f"DELETE FROM chat_sessions WHERE thread_id = {ph} AND tenant_id = {ph} AND user_id = {ph}",
                (thread_id, tenant_id, user_id),
            )
            conn.commit()
            return cur.rowcount > 0

        if self._use_postgres:
            with self._pg_connect() as conn:
                return _delete(conn)
        with closing(self._sqlite_connect()) as conn:
            return _delete(conn)

    def get_recent_turns_context(
        self,
        *,
        tenant_id: str,
        user_id: str,
        session_id: str,
        limit: int = 4,
    ) -> list[dict[str, Any]]:
        """Return compact prior-turn metadata for multi-turn follow-up routing & synthesis."""
        detail = self.get_session_detail(tenant_id=tenant_id, user_id=user_id, session_id=session_id)
        if not detail:
            return []
        turns: list[dict[str, Any]] = []
        for run in detail.get("runs") or []:
            if run.get("status") == "error":
                continue
            telemetry = run.get("telemetry") if isinstance(run.get("telemetry"), dict) else {}
            events = run.get("events") if isinstance(run.get("events"), list) else []
            fiscal_quarter = str(telemetry.get("fiscalQuarter") or "")
            external_entities: list[str] = [
                str(e) for e in (telemetry.get("externalEntities") or [])
            ]
            resolved_symbols: list[str] = [
                str(s) for s in (telemetry.get("resolvedSymbols") or []) if str(s).strip()
            ]
            currencies: list[str] = [
                str(c) for c in (telemetry.get("currencies") or []) if str(c).strip()
            ]
            clarification_asked = bool(telemetry.get("clarificationAsked"))
            for ev in events:
                if ev.get("type") == "route" and isinstance(ev.get("data"), dict):
                    fiscal_quarter = str(ev["data"].get("fiscal_quarter") or fiscal_quarter)
                    if not external_entities:
                        external_entities = [
                            str(e) for e in (ev["data"].get("external_entities") or [])
                        ]
                    if ev.get("label") == "Clarifying Questions Asked" or ev["data"].get("clarification_needed"):
                        clarification_asked = True
                elif ev.get("label") == "Market Tickers Resolved" and isinstance(ev.get("data"), dict):
                    for sym in (ev["data"].get("sample_symbols") or []):
                        s = str(sym).strip()
                        if s and s not in resolved_symbols:
                            resolved_symbols.append(s)
            summary = str(run.get("final_narrative") or "").strip()
            if len(summary) > 500:
                summary = summary[:497].rstrip() + "..."
            turns.append(
                {
                    "query": str(run.get("query") or ""),
                    "fiscal_quarter": fiscal_quarter,
                    "external_entities": external_entities,
                    "resolved_symbols": resolved_symbols,
                    "currencies": currencies,
                    "clarification_asked": clarification_asked,
                    "selected_branches": [str(b) for b in (telemetry.get("selectedBranches") or [])],
                    "summary": summary,
                }
            )
        return turns[-max(1, limit):]
