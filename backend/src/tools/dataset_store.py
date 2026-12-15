"""Persistent HMAC-signed out-of-band tabular dataset store (SQLite-backed with TTL)."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any


DATASET_SCHEMA = """
CREATE TABLE IF NOT EXISTS signed_datasets (
    dataset_ref_id TEXT PRIMARY KEY,
    rows_json TEXT NOT NULL,
    source_sql TEXT,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
"""


@dataclass
class StoredDataset:
    dataset_ref_id: str
    rows: list[dict[str, Any]]
    source_sql: str | None
    created_at: float
    ttl_seconds: int


class SignedDatasetStore:
    """Out-of-band dataset store backed by SQLite so dataset_ref_id survives worker restarts."""

    def __init__(
        self,
        secret_key: str,
        *,
        db_path: Path | None = None,
        default_ttl_seconds: int = 1800,
    ) -> None:
        self._secret = secret_key.encode("utf-8")
        self._default_ttl = default_ttl_seconds
        self._db_path = db_path
        self._memory: dict[str, StoredDataset] = {}
        if self._db_path is not None:
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self._db_path, timeout=5.0)) as conn:
                conn.execute("PRAGMA busy_timeout = 5000;")
                conn.execute("PRAGMA journal_mode = WAL;")
                conn.executescript(DATASET_SCHEMA)

    def _sign(self, raw_id: str) -> str:
        sig = hmac.new(self._secret, raw_id.encode("utf-8"), hashlib.sha256).hexdigest()[:16]
        return f"{raw_id}.{sig}"

    def verify_ref_id(self, dataset_ref_id: str) -> bool:
        if "." not in dataset_ref_id:
            return False
        raw_id, provided_sig = dataset_ref_id.rsplit(".", 1)
        expected_sig = hmac.new(self._secret, raw_id.encode("utf-8"), hashlib.sha256).hexdigest()[:16]
        return hmac.compare_digest(provided_sig, expected_sig)

    def put(
        self,
        rows: list[dict[str, Any]],
        *,
        source_sql: str | None = None,
        ttl_seconds: int | None = None,
        preview_limit: int = 20,
    ) -> dict[str, Any]:
        raw_id = f"ds_{secrets.token_hex(8)}"
        ref_id = self._sign(raw_id)
        ttl = ttl_seconds if ttl_seconds is not None else self._default_ttl
        now = time.time()
        item = StoredDataset(
            dataset_ref_id=ref_id,
            rows=list(rows),
            source_sql=source_sql,
            created_at=now,
            ttl_seconds=ttl,
        )
        self._memory[ref_id] = item
        if self._db_path is not None:
            with closing(sqlite3.connect(self._db_path, timeout=5.0)) as conn:
                conn.execute("PRAGMA busy_timeout = 5000;")
                conn.execute("DELETE FROM signed_datasets WHERE expires_at < ?", (now,))
                conn.execute(
                    "INSERT OR REPLACE INTO signed_datasets VALUES (?, ?, ?, ?, ?)",
                    (ref_id, json.dumps(rows), source_sql, now, now + ttl),
                )
                conn.commit()
        columns = list(rows[0].keys()) if rows else []
        return {
            "dataset_ref_id": ref_id,
            "row_count": len(rows),
            "columns": columns,
            "preview_rows": rows[:preview_limit],
        }

    def get(self, dataset_ref_id: str) -> StoredDataset:
        if not self.verify_ref_id(dataset_ref_id):
            raise PermissionError(f"Invalid dataset_ref_id signature: {dataset_ref_id}")

        now = time.time()
        item = self._memory.get(dataset_ref_id)
        if item is not None:
            if (now - item.created_at) > item.ttl_seconds:
                del self._memory[dataset_ref_id]
                raise KeyError(f"Dataset expired: {dataset_ref_id}")
            return item

        if self._db_path is not None:
            with closing(sqlite3.connect(self._db_path, timeout=5.0)) as conn:
                conn.execute("PRAGMA busy_timeout = 5000;")
                row = conn.execute(
                    "SELECT rows_json, source_sql, created_at, expires_at FROM signed_datasets WHERE dataset_ref_id = ?",
                    (dataset_ref_id,),
                ).fetchone()
                if row is not None:
                    rows_json, source_sql, created_at, expires_at = row
                    if now > expires_at:
                        conn.execute("DELETE FROM signed_datasets WHERE dataset_ref_id = ?", (dataset_ref_id,))
                        conn.commit()
                        raise KeyError(f"Dataset expired: {dataset_ref_id}")
                    loaded = StoredDataset(
                        dataset_ref_id=dataset_ref_id,
                        rows=json.loads(rows_json),
                        source_sql=source_sql,
                        created_at=created_at,
                        ttl_seconds=int(expires_at - created_at),
                    )
                    self._memory[dataset_ref_id] = loaded
                    return loaded

        raise KeyError(f"Dataset not found or expired: {dataset_ref_id}")
