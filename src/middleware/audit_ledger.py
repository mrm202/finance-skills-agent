"""Append-only WORM Financial Decision Audit Ledger and OTel GenAI span builder."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


LEDGER_SCHEMA = """
CREATE TABLE IF NOT EXISTS financial_decision_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    trace_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    skill_digests_json TEXT NOT NULL,
    validated_sql TEXT,
    sec_accessions_json TEXT NOT NULL,
    kpi_payload_json TEXT,
    guardrail_status TEXT NOT NULL,
    hitl_decision TEXT
);

CREATE TRIGGER IF NOT EXISTS prevent_audit_update
BEFORE UPDATE ON financial_decision_audit
BEGIN
    SELECT RAISE(ABORT, 'WORM violation: financial_decision_audit is append-only');
END;

CREATE TRIGGER IF NOT EXISTS prevent_audit_delete
BEFORE DELETE ON financial_decision_audit
BEGIN
    SELECT RAISE(ABORT, 'WORM violation: financial_decision_audit is append-only');
END;
"""


class OTelSkillSpanAttributes(BaseModel):
    """OpenTelemetry GenAI Semantic Conventions + governance skill attributes."""

    gen_ai_system: str = "langgraph"
    gen_ai_operation_name: str = "invoke_agent"
    skill_name: str
    skill_version: str
    skill_sha256: str
    skill_tier_loaded: int = Field(ge=1, le=3)
    skill_tokens_injected: int = Field(ge=0)
    skill_branch_scope: str

    def to_otel_dict(self) -> dict[str, Any]:
        return {
            "gen_ai.system": self.gen_ai_system,
            "gen_ai.operation.name": self.gen_ai_operation_name,
            "skill.name": self.skill_name,
            "skill.version": self.skill_version,
            "skill.sha256": self.skill_sha256,
            "skill.tier_loaded": self.skill_tier_loaded,
            "skill.tokens_injected": self.skill_tokens_injected,
            "skill.branch_scope": self.skill_branch_scope,
        }


class AppendOnlyAuditLedger:
    """Append-only SQLite WORM audit store (mirrors Postgres / S3 Object Lock WORM)."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.db_path, timeout=5.0)) as conn:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA busy_timeout = 5000;")
            conn.executescript(LEDGER_SCHEMA)

    def record(
        self,
        *,
        trace_id: str,
        thread_id: str,
        user_id: str,
        event_type: str,
        skill_digests: dict[str, str],
        validated_sql: str | None = None,
        sec_accessions: list[str] | None = None,
        kpi_payload: dict[str, Any] | None = None,
        guardrail_status: str = "PASS",
        hitl_decision: str | None = None,
    ) -> int:
        now = datetime.now(timezone.utc).isoformat()
        with closing(sqlite3.connect(self.db_path, timeout=5.0)) as conn:
            conn.execute("PRAGMA busy_timeout = 5000;")
            cur = conn.execute(
                """
                INSERT INTO financial_decision_audit (
                    created_at, trace_id, thread_id, user_id, event_type,
                    skill_digests_json, validated_sql, sec_accessions_json,
                    kpi_payload_json, guardrail_status, hitl_decision
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    trace_id,
                    thread_id,
                    user_id,
                    event_type,
                    json.dumps(skill_digests, sort_keys=True),
                    validated_sql,
                    json.dumps(sec_accessions or []),
                    json.dumps(kpi_payload, sort_keys=True) if kpi_payload is not None else None,
                    guardrail_status,
                    hitl_decision,
                ),
            )
            conn.commit()
            return int(cur.lastrowid)

    def list_by_thread(self, thread_id: str) -> list[dict[str, Any]]:
        with closing(sqlite3.connect(self.db_path, timeout=5.0)) as conn:
            conn.execute("PRAGMA busy_timeout = 5000;")
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM financial_decision_audit WHERE thread_id = ? ORDER BY id ASC",
                (thread_id,),
            ).fetchall()
            return [dict(r) for r in rows]