"""Tests for stateless 2026-07-28 Streamable HTTP MCP servers and SEC EDGAR Q4 derivation."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.mcp_servers.http_common import MCP_PROTOCOL_VERSION
from src.mcp_servers.postgres_views_server import create_postgres_mcp_app
from src.mcp_servers.sec_edgar_server import (
    AsyncTokenBucketLimiter,
    OFFLINE_COMPANY_FACTS,
    create_sec_edgar_mcp_app,
    extract_quarterly_and_q4_revenues,
)
from src.tools.dataset_store import SignedDatasetStore


def test_postgres_mcp_origin_403_and_offloading(tmp_path: Path) -> None:
    store = SignedDatasetStore("mcp-secret")
    app = create_postgres_mcp_app(
        db_path=tmp_path / "mcp_fin.db",
        dataset_store=store,
        allowed_origins={"http://localhost:3000"},
    )
    client = TestClient(app)

    assert client.get("/health").json()["status"] == "ok"

    # Cross-origin DNS-rebinding probe rejected with 403
    bad = client.post(
        "/mcp",
        headers={"Origin": "https://evil.attacker"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
    )
    assert bad.status_code == 403

    # Authorized call returns dataset_ref_id + MCP-Protocol-Version header
    ok = client.post(
        "/mcp",
        headers={"Origin": "http://localhost:3000", "MCP-Protocol-Version": MCP_PROTOCOL_VERSION},
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "mcp_pg_execute_readonly_sql",
                "arguments": {
                    "sql": "SELECT customer_id, ending_arr FROM sem_finance_v_mrr_movements WHERE fiscal_quarter = '2026-Q3'"
                },
            },
        },
    )
    assert ok.status_code == 200
    assert ok.headers["MCP-Protocol-Version"] == MCP_PROTOCOL_VERSION
    assert ok.headers["Mcp-Name"] == "mcp_pg_execute_readonly_sql"
    structured = ok.json()["result"]["structuredContent"]
    assert structured["row_count"] == 5
    assert store.verify_ref_id(structured["dataset_ref_id"])


def test_sec_edgar_q4_derived_as_fy_minus_9m() -> None:
    norm = extract_quarterly_and_q4_revenues(OFFLINE_COMPANY_FACTS["0001561550"])
    q4_rows = [q for q in norm["quarters"] if q["derived"]]
    assert len(q4_rows) == 1
    # 3,420,500,000 - 2,473,960,000 = 946,540,000
    assert q4_rows[0]["revenue_usd"] == 946_540_000.0
    assert q4_rows[0]["form"] == "10-K minus 9M 10-Q"


def test_sec_mcp_endpoint_returns_normalized_facts() -> None:
    app = create_sec_edgar_mcp_app(
        user_agent="DamcoTest/1.0 (qa@example.com)",
        allowed_origins={"http://localhost:3000"},
    )
    client = TestClient(app)
    res = client.post(
        "/mcp",
        headers={"Origin": "http://localhost:3000"},
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "mcp_sec_companyfacts", "arguments": {"cik": "1561550", "live": False}},
        },
    )
    assert res.status_code == 200
    sc = res.json()["result"]["structuredContent"]
    assert sc["cik"] == "0001561550"
    assert len(sc["quarters"]) == 4


@pytest.mark.asyncio
async def test_sec_token_bucket_throttles_bursts() -> None:
    limiter = AsyncTokenBucketLimiter(rate_per_second=10.0, capacity=2.0)
    w1 = await limiter.acquire()
    w2 = await limiter.acquire()
    w3 = await limiter.acquire()
    assert w1 == 0.0 and w2 == 0.0
    assert w3 > 0.0
