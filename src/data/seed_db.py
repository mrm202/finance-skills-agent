"""Local seeded SaaS & GAAP analytical semantic views (SQLite read-only mirror of Postgres sem_finance)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS raw_customer_quarter_metrics (
    customer_id TEXT NOT NULL,
    segment TEXT NOT NULL,
    fiscal_quarter TEXT NOT NULL,
    starting_arr REAL NOT NULL,
    new_arr REAL NOT NULL,
    expansion_arr REAL NOT NULL,
    contraction_arr REAL NOT NULL,
    churned_arr REAL NOT NULL,
    ending_arr REAL NOT NULL,
    ending_mrr REAL NOT NULL,
    one_time_services_fee REAL NOT NULL,
    PRIMARY KEY (customer_id, fiscal_quarter)
);

CREATE TABLE IF NOT EXISTS raw_asc606_revenue_summary (
    fiscal_quarter TEXT NOT NULL,
    revenue_stream TEXT NOT NULL,
    gaap_recognized_revenue REAL NOT NULL,
    cogs REAL NOT NULL,
    sm_spend REAL NOT NULL,
    net_cash_burn REAL NOT NULL,
    ebitda REAL NOT NULL,
    free_cash_flow REAL NOT NULL,
    PRIMARY KEY (fiscal_quarter, revenue_stream)
);

CREATE VIEW IF NOT EXISTS sem_finance_v_mrr_movements AS
SELECT
    customer_id,
    segment,
    fiscal_quarter,
    starting_arr,
    new_arr,
    expansion_arr,
    contraction_arr,
    churned_arr,
    ending_arr,
    ending_mrr,
    one_time_services_fee
FROM raw_customer_quarter_metrics;

CREATE VIEW IF NOT EXISTS sem_finance_v_asc606_recognized_revenue AS
SELECT
    fiscal_quarter,
    revenue_stream,
    gaap_recognized_revenue,
    cogs,
    sm_spend,
    net_cash_burn,
    ebitda,
    free_cash_flow
FROM raw_asc606_revenue_summary;
"""

SEED_MOVEMENTS = [
    # 2026-Q2 cohort
    ("CUST-101", "Enterprise", "2026-Q2", 4_200_000.0, 0.0, 650_000.0, 120_000.0, 0.0, 4_730_000.0, 394_166.67, 180_000.0),
    ("CUST-102", "Enterprise", "2026-Q2", 3_100_000.0, 0.0, 320_000.0, 0.0, 0.0, 3_420_000.0, 285_000.0, 95_000.0),
    ("CUST-103", "Mid-Market", "2026-Q2", 1_900_000.0, 0.0, 210_000.0, 280_000.0, 350_000.0, 1_480_000.0, 123_333.33, 40_000.0),
    ("CUST-104", "Enterprise", "2026-Q2", 0.0, 1_150_000.0, 0.0, 0.0, 0.0, 1_150_000.0, 95_833.33, 120_000.0),
    # 2026-Q3 cohort (intentionally exhibits strong NRR via expansion alongside GRR < 85% base erosion)
    ("CUST-101", "Enterprise", "2026-Q3", 4_730_000.0, 0.0, 1_450_000.0, 180_000.0, 0.0, 6_000_000.0, 500_000.0, 210_000.0),
    ("CUST-102", "Enterprise", "2026-Q3", 3_420_000.0, 0.0, 1_180_000.0, 220_000.0, 0.0, 4_380_000.0, 365_000.0, 60_000.0),
    ("CUST-103", "Mid-Market", "2026-Q3", 1_480_000.0, 0.0, 40_000.0, 320_000.0, 980_000.0, 220_000.0, 18_333.33, 0.0),
    ("CUST-104", "Enterprise", "2026-Q3", 1_150_000.0, 0.0, 410_000.0, 90_000.0, 0.0, 1_470_000.0, 122_500.0, 45_000.0),
    ("CUST-105", "Enterprise", "2026-Q3", 0.0, 1_650_000.0, 0.0, 0.0, 0.0, 1_650_000.0, 137_500.0, 150_000.0),
]

SEED_GAAP = [
    ("2026-Q2", "Subscription", 2_510_000.0, 490_000.0, 1_120_000.0, 520_000.0, -340_000.0, -410_000.0),
    ("2026-Q2", "Professional Services", 315_000.0, 240_000.0, 0.0, 0.0, -25_000.0, -25_000.0),
    ("2026-Q3", "Subscription", 3_090_000.0, 560_000.0, 1_380_000.0, 440_000.0, -180_000.0, -260_000.0),
    ("2026-Q3", "Professional Services", 345_000.0, 255_000.0, 0.0, 0.0, -15_000.0, -15_000.0),
]


def ensure_seeded_database(db_path: Path) -> Path:
    """Create and seed the local analytical SQLite database idempotently with WAL mode."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path, timeout=5.0)) as conn:
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        conn.executescript(SCHEMA_SQL)
        conn.executemany(
            """
            INSERT OR IGNORE INTO raw_customer_quarter_metrics VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """,
            SEED_MOVEMENTS,
        )
        conn.executemany(
            """
            INSERT OR IGNORE INTO raw_asc606_revenue_summary VALUES (?,?,?,?,?,?,?,?)
            """,
            SEED_GAAP,
        )
        conn.commit()
    return db_path


def list_semantic_views(db_path: Path) -> list[dict[str, Any]]:
    """Return metadata for allowlisted sem_finance_* semantic views."""
    ensure_seeded_database(db_path)
    with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        views = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='view' AND name LIKE 'sem_finance_%' ORDER BY name"
        ).fetchall()
        result: list[dict[str, Any]] = []
        for row in views:
            vname = row["name"]
            cols = [c["name"] for c in conn.execute(f"PRAGMA table_info({vname})").fetchall()]
            result.append({"view_name": vname, "columns": cols})
        return result


def execute_readonly_query(db_path: Path, sql: str) -> list[dict[str, Any]]:
    """Execute an already-AST-validated query in SQLite URI read-only mode (query_only=ON)."""
    ensure_seeded_database(db_path)
    with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON;")
        rows = conn.execute(sql).fetchall()
        return [dict(r) for r in rows]
