"""End-to-end tests for LangGraph subgraphs, Send fan-out, ToolNode hooks, HITL resume, and SSE stream."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.tools import tool
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode

from src.api.app import create_app
from src.config import Settings
from src.orchestrator.hooks import (
    compact_langchain_messages_preserving_skills,
    make_awrap_tool_call,
)


def _make_test_settings(tmp_path: Path, **overrides) -> Settings:
    root = Path(__file__).resolve().parent.parent
    overrides.setdefault("llm_api_key", None)
    overrides.setdefault("gemini_api_key", None)
    overrides.setdefault("openai_api_key", None)
    return Settings(
        _env_file=None,
        app_env="test",
        app_secret_key="test-secret-key-at-least-32-bytes-long",
        skills_dir=root / "skills",
        skills_lock_path=root / "skills.lock.json",
        sqlite_db_path=tmp_path / "finance.db",
        checkpoint_db_path=tmp_path / "checkpoints.db",
        audit_db_path=tmp_path / "audit.db",
        dataset_db_path=tmp_path / "datasets.db",
        image_cache_db_path=tmp_path / "images.db",
        chat_history_db_path=tmp_path / "chat_history.db",
        **overrides,
    )


def test_blended_query_parallel_fanout_plotly_and_proxied_image(tmp_path: Path) -> None:
    app = create_app(_make_test_settings(tmp_path))
    with TestClient(app) as client:
        h = client.get("/health")
        assert h.status_code == 200
        assert len(h.json()["verified_skills"]) == 4

        resp = client.post(
            "/api/v1/analyze",
            json={
                "tenant_id": "acme",
                "user_id": "cfo",
                "session_id": "s1",
                "query": (
                    "Compare our Q3 internal SaaS ARR, NRR, and GRR against Datadog's "
                    "latest 10-Q/10-K revenue trend, plot an interactive ARR waterfall, "
                    "and include a verified earnings visual"
                ),
                "include_chart": True,
                "require_hitl": False,
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["interrupted"] is False
        assert data["kpi_summary"]["ending_arr_bridge"] == 13_720_000.0
        assert data["kpi_summary"]["base_erosion_alert"] is True
        assert data["chart_spec"]["data"][0]["type"] == "waterfall"
        assert data["audit_report"]["provenance_verified"] is True
        assert "0001561550-26-000018" in data["final_narrative"]

        # Verify proxied image URL serves authentic PNG bytes
        marker = "(/api/v1/assets/img/"
        idx = data["final_narrative"].index(marker)
        proxy_path = data["final_narrative"][idx + 1 :].split(")", 1)[0]
        img_res = client.get(proxy_path)
        assert img_res.status_code == 200
        assert img_res.headers["content-type"] == "image/png"
        assert img_res.content.startswith(b"\x89PNG")

        # Audit ledger recorded immutable entry
        audit = client.get("/api/v1/audit/acme/cfo/s1").json()
        assert len(audit["records"]) == 1


def test_hitl_interrupt_and_durable_resume(tmp_path: Path) -> None:
    app = create_app(_make_test_settings(tmp_path))
    with TestClient(app) as client:
        paused = client.post(
            "/api/v1/analyze",
            json={
                "tenant_id": "acme",
                "user_id": "analyst1",
                "session_id": "hitl-1",
                "query": "Export Q3 SaaS ARR and GRR board pack",
                "include_chart": True,
                "require_hitl": True,
            },
        )
        assert paused.status_code == 200
        p_data = paused.json()
        assert p_data["interrupted"] is True
        assert p_data["interrupt_payload"][0]["action"] == "export_executive_finance_brief"

        resumed = client.post(
            "/api/v1/analyze/resume",
            json={
                "tenant_id": "acme",
                "user_id": "analyst1",
                "session_id": "hitl-1",
                "approved": True,
                "reviewer_note": "Approved for Q3 CFO deck",
            },
        )
        assert resumed.status_code == 200
        r_data = resumed.json()
        assert r_data["hitl_decision"]["approved"] is True
        assert r_data["hitl_decision"]["reviewer_note"] == "Approved for Q3 CFO deck"


def test_sse_streaming_emits_subgraph_custom_events(tmp_path: Path) -> None:
    app = create_app(_make_test_settings(tmp_path))
    with TestClient(app) as client:
        with client.stream(
            "POST",
            "/api/v1/analyze/stream",
            json={
                "tenant_id": "acme",
                "user_id": "cfo",
                "session_id": "sse-1",
                "query": (
                    "Compare Q3 internal ARR waterfall chart and NRR/GRR against "
                    "Datadog 10-K revenue and verified visual"
                ),
                "include_chart": True,
                "require_hitl": False,
            },
        ) as stream_resp:
            assert stream_resp.status_code == 200
            raw_body = "".join(stream_resp.iter_text())
        assert "skill_activated" in raw_body
        assert "sql_executed" in raw_body
        assert "image_card" in raw_body
        assert "chart_spec" in raw_body
        # Confirm subgraph namespaces emitted via subgraphs=True (branches + synthesizer)
        assert "sql_branch:" in raw_body
        assert "web_branch:" in raw_body
        assert "synthesize:" in raw_body


@pytest.mark.asyncio
async def test_langgraph_toolnode_awrap_blocks_rbac_and_writable_cte() -> None:
    @tool
    async def mcp_pg_execute_readonly_sql(sql: str) -> str:
        """Dummy SQL tool."""
        return sql

    @tool
    async def proxy_validate_image(image_url: str) -> str:
        """Cross-branch tool that should be blocked on sql_analyst."""
        return image_url

    tn = ToolNode(
        [mcp_pg_execute_readonly_sql, proxy_validate_image],
        awrap_tool_call=make_awrap_tool_call(branch_scope="sql_analyst"),
    )
    sg = StateGraph(MessagesState)
    sg.add_node("tools", tn)
    sg.add_edge(START, "tools")
    sg.add_edge("tools", END)
    compiled = sg.compile()

    # 1. Cross-branch tool blocked by static HOST_BRANCH_RBAC inside ToolNode
    res_rbac = await compiled.ainvoke(
        {
            "messages": [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "proxy_validate_image",
                            "args": {"image_url": "https://example.com/a.png"},
                            "id": "call_1",
                            "type": "tool_call",
                        }
                    ],
                )
            ]
        }
    )
    err_rbac = json.loads(res_rbac["messages"][-1].content)
    assert err_rbac["error_type"] == "BranchRBACDenied"

    # 2. Writable CTE blocked pre-execution inside ToolNode awrap_tool_call
    res_sql = await compiled.ainvoke(
        {
            "messages": [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "mcp_pg_execute_readonly_sql",
                            "args": {
                                "sql": "WITH d AS (DELETE FROM raw_customer_quarter_metrics RETURNING *) SELECT * FROM d"
                            },
                            "id": "call_2",
                            "type": "tool_call",
                        }
                    ],
                )
            ]
        }
    )
    err_sql = json.loads(res_sql["messages"][-1].content)
    assert err_sql["error_type"] == "SQLSecurityError"


def test_langchain_message_compaction_preserves_pinned_skill() -> None:
    msgs = [
        SystemMessage(content="Pinned Skill Context", additional_kwargs={"pinned_skill": True}),
        *[HumanMessage(content=f"msg {i}") for i in range(10)],
    ]
    compacted = compact_langchain_messages_preserving_skills(msgs, max_unpinned=3)
    assert compacted[0].content == "Pinned Skill Context"
    assert any("Compacted 7 earlier messages" in str(m.content) for m in compacted)


def test_vercel_entrypoint_and_security_probe_endpoints(tmp_path: Path) -> None:
    from api.index import app as vercel_app

    assert vercel_app is not None

    app = create_app(_make_test_settings(tmp_path))
    with TestClient(app) as client:
        assert client.get("/api/v1/health").status_code == 200

        bad_sql = client.post(
            "/api/v1/security/test-sql",
            json={"sql": "WITH d AS (DELETE FROM raw_customer_quarter_metrics RETURNING *) SELECT * FROM d"},
        ).json()
        assert bad_sql["allowed"] is False

        bad_ssrf = client.post(
            "/api/v1/security/test-ssrf",
            json={"url": "64:ff9b::a9fe:a9fe"},
        ).json()
        assert bad_ssrf["allowed"] is False


def test_security_headers_bearer_auth_and_mounted_mcp(tmp_path: Path) -> None:
    app = create_app(_make_test_settings(tmp_path, api_auth_token="prod-token-123"))
    with TestClient(app) as client:
        h = client.get("/api/v1/health")
        assert h.status_code == 200
        assert h.headers["X-Content-Type-Options"] == "nosniff"
        assert h.headers["X-Frame-Options"] == "DENY"
        assert "X-Request-ID" in h.headers
        assert h.json()["auth_required"] is True

        # Missing Bearer token rejected with 401
        unauth = client.post(
            "/api/v1/analyze",
            json={"tenant_id": "t", "user_id": "u", "session_id": "s", "query": "Show Q3 ARR"},
        )
        assert unauth.status_code == 401

        # Valid Bearer token succeeds + routes Snowflake ticker
        authed = client.post(
            "/api/v1/analyze",
            headers={"Authorization": "Bearer prod-token-123"},
            json={
                "tenant_id": "t",
                "user_id": "u",
                "session_id": "s-snow",
                "query": "Compare 2026-Q2 ARR against Snowflake 10-K revenue",
                "include_chart": True,
            },
        )
        assert authed.status_code == 200
        assert "0001640147-26-000021" in authed.json()["sec_accessions"]

        # Mounted stateless 2026-07-28 MCP health checks
        assert client.get("/api/mcp/postgres/health").status_code == 200
        assert client.get("/api/mcp/sec/health").status_code == 200
        assert client.get("/api/mcp/web/health").status_code == 200
        m = client.get("/api/v1/metrics").json()
        assert m["verified_skill_count"] == 4
        assert m["llm_gateway"]["circuit_state"] == "CLOSED"


def test_persistent_dataset_and_image_stores_survive_restart(tmp_path: Path) -> None:
    import io
    from PIL import Image
    from src.tools.dataset_store import SignedDatasetStore
    from src.tools.ssrf_image_proxy import SSRFSafeImageProxy

    ds_db = tmp_path / "ds.db"
    img_db = tmp_path / "img.db"

    store1 = SignedDatasetStore("secret-32-bytes-key-for-persistence", db_path=ds_db)
    ref = store1.put([{"fiscal_quarter": "2026-Q3", "ending_arr": 13_720_000.0}])["dataset_ref_id"]

    store2 = SignedDatasetStore("secret-32-bytes-key-for-persistence", db_path=ds_db)
    assert store2.get(ref).rows[0]["ending_arr"] == 13_720_000.0

    buf = io.BytesIO()
    Image.new("RGB", (20, 20), color=(5, 10, 15)).save(buf, format="PNG")
    proxy1 = SSRFSafeImageProxy(db_path=img_db)
    asset = proxy1.register_verified_bytes(buf.getvalue(), source_host="data.sec.gov", caption="Test")

    proxy2 = SSRFSafeImageProxy(db_path=img_db)
    loaded = proxy2.get_asset(asset.opaque_id)
    assert loaded is not None and loaded.content.startswith(b"\x89PNG")


def test_openai_compatible_chat_model_payload_parsing() -> None:
    from src.orchestrator.chat_models import _parse_openai_response

    parsed = _parse_openai_response(
        {
            "choices": [
                {
                    "message": {
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "call_abc",
                                "function": {
                                    "name": "mcp_pg_execute_readonly_sql",
                                    "arguments": '{"sql": "SELECT 1 FROM sem_finance_v_mrr_movements"}',
                                },
                            }
                        ],
                    }
                }
            ]
        }
    )
    msg = parsed.generations[0].message
    assert msg.tool_calls[0]["name"] == "mcp_pg_execute_readonly_sql"
    assert "sem_finance_v_mrr_movements" in msg.tool_calls[0]["args"]["sql"]


@pytest.mark.asyncio
async def test_resilient_llm_gateway_circuit_breaker_and_failover() -> None:
    import httpx
    from src.orchestrator.llm_gateway import ResilientLLMGateway

    fake_now = [100.0]
    gw = ResilientLLMGateway(
        failure_threshold=2,
        recovery_timeout_seconds=30.0,
        max_retries=1,
        base_backoff_seconds=0.001,
        clock=lambda: fake_now[0],
    )

    calls: list[str] = []

    async def flaky_invoker(model_name: str) -> str:
        calls.append(model_name)
        if model_name == "primary-model":
            req = httpx.Request("POST", "https://api.example.com/v1/chat/completions")
            resp = httpx.Response(529, request=req)
            raise httpx.HTTPStatusError("Overloaded", request=req, response=resp)
        return f"ok:{model_name}"

    # Fails twice on primary (1 retry), opens circuit, and fails over to fallback model
    out1 = await gw.call_with_resilience(
        primary_model="primary-model",
        fallback_model="fallback-model",
        invoker=flaky_invoker,
    )
    assert out1 == "ok:fallback-model"
    assert gw.breaker.state == "OPEN"

    # Next call fast-fails at 0ms directly to fallback without calling primary
    calls.clear()
    out2 = await gw.call_with_resilience(
        primary_model="primary-model",
        fallback_model="fallback-model",
        invoker=flaky_invoker,
    )
    assert out2 == "ok:fallback-model"
    assert calls == ["fallback-model"]
    assert gw.metrics.fast_fails_total == 1

    # Advance clock past recovery timeout -> HALF_OPEN
    fake_now[0] += 35.0
    assert gw.breaker.state == "HALF_OPEN"


@pytest.mark.asyncio
async def test_web_search_mcp_spotlighting_and_origin_guard() -> None:
    from src.mcp_servers.web_search_server import create_web_search_mcp_app

    app = create_web_search_mcp_app(
        tavily_api_key=None,
        brave_api_key=None,
        allowed_origins={"http://localhost:3001"},
    )
    with TestClient(app) as client:
        bad = client.post(
            "/mcp",
            headers={"Origin": "https://evil.attacker"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        )
        assert bad.status_code == 403

        ok = client.post(
            "/mcp",
            headers={"Origin": "http://localhost:3001"},
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "mcp_tavily_finance_search", "arguments": {"query": "Datadog earnings"}},
            },
        )
        assert ok.status_code == 200
        sc = ok.json()["result"]["structuredContent"]
        assert "<<<UNTRUSTED_EXTERNAL_DATA" in sc["results"][0]["spotlit_content"]


@pytest.mark.asyncio
async def test_multi_model_fallback_and_deterministic_degradation_on_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx
    from langchain_core.messages import AIMessage, HumanMessage
    from src.orchestrator.chat_models import OpenAICompatibleChatModel
    from src.orchestrator.llm_gateway import ResilientLLMGateway

    gw = ResilientLLMGateway(
        failure_threshold=2,
        recovery_timeout_seconds=30.0,
        max_retries=1,
        base_backoff_seconds=0.001,
    )
    attempted: list[str] = []

    async def multi_fallback_invoker(model_name: str) -> str:
        attempted.append(model_name)
        if model_name in ("gemini-3.5-flash-lite", "gemini-3-flash-preview"):
            req = httpx.Request("POST", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions")
            resp = httpx.Response(503, request=req)
            raise httpx.HTTPStatusError("Service Unavailable", request=req, response=resp)
        return f"ok:{model_name}"

    res = await gw.call_with_resilience(
        primary_model="gemini-3.5-flash-lite",
        fallback_model="gemini-3-flash-preview, gemini-3.1-flash-lite",
        invoker=multi_fallback_invoker,
    )
    assert res == "ok:gemini-3.1-flash-lite"
    assert attempted == [
        "gemini-3.5-flash-lite",
        "gemini-3.5-flash-lite",
        "gemini-3-flash-preview",
        "gemini-3.1-flash-lite",
    ]

    # When every upstream model returns 503, OpenAICompatibleChatModel degrades cleanly to policy_fn.
    chat_gw = ResilientLLMGateway(
        failure_threshold=5,
        recovery_timeout_seconds=30.0,
        max_retries=0,
        base_backoff_seconds=0.001,
    )

    class Always503AsyncClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> "Always503AsyncClient":
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(self, url: str, **kwargs: object) -> httpx.Response:
            req = httpx.Request("POST", url)
            return httpx.Response(503, request=req)

    monkeypatch.setattr(httpx, "AsyncClient", Always503AsyncClient)

    model = OpenAICompatibleChatModel(
        api_key="test-key",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        model="gemini-3.1-flash-lite",
        fallback_model="gemini-3-flash-preview",
        gateway=chat_gw,
        branch_role="sql_analyst",
        fallback_policy_fn=lambda _msgs: AIMessage(content="deterministic-policy-recovery"),
    )
    out = await model._agenerate([HumanMessage(content="Calculate Q3 SaaS NRR")])
    assert out.generations[0].message.content == "deterministic-policy-recovery"
    assert chat_gw.metrics.deterministic_fallbacks_total == 1
    assert chat_gw.metrics.last_failover_reason == "http_503_deterministic"

    # Auth errors (401) must still raise instead of silently degrading.
    class Always401AsyncClient(Always503AsyncClient):
        async def post(self, url: str, **kwargs: object) -> httpx.Response:
            req = httpx.Request("POST", url)
            return httpx.Response(401, request=req)

    monkeypatch.setattr(httpx, "AsyncClient", Always401AsyncClient)
    with pytest.raises(httpx.HTTPStatusError):
        await model._agenerate([HumanMessage(content="Calculate Q3 SaaS NRR")])


def test_chat_history_persists_across_restarts_hitl_and_deletes(tmp_path: Path) -> None:
    cfg = _make_test_settings(tmp_path)

    app1 = create_app(cfg)
    with TestClient(app1) as client:
        with client.stream(
            "POST",
            "/api/v1/analyze/stream",
            json={
                "tenant_id": "t-hist",
                "user_id": "u-hist",
                "session_id": "sess-stream-1",
                "query": "Calculate Q3 internal SaaS ARR, NRR, and GRR",
                "include_chart": True,
                "require_hitl": False,
            },
        ) as stream_res:
            assert stream_res.status_code == 200
            body_text = "".join(stream_res.iter_text())
            assert "event: done" in body_text

        hitl_res = client.post(
            "/api/v1/analyze",
            json={
                "tenant_id": "t-hist",
                "user_id": "u-hist",
                "session_id": "sess-hitl-1",
                "query": "Export Q3 SaaS board pack",
                "include_chart": True,
                "require_hitl": True,
            },
        )
        assert hitl_res.status_code == 200
        assert hitl_res.json()["interrupted"] is True

    # Simulate full server restart with a brand-new FastAPI app pointing to the same SQLite DBs.
    app2 = create_app(cfg)
    with TestClient(app2) as client:
        listed = client.get("/api/v1/chats", params={"tenant_id": "t-hist", "user_id": "u-hist"})
        assert listed.status_code == 200
        sessions = listed.json()["sessions"]
        assert len(sessions) == 2
        by_sid = {s["session_id"]: s for s in sessions}
        assert by_sid["sess-stream-1"]["last_status"] == "completed"
        assert by_sid["sess-stream-1"]["has_kpi"] is True
        assert by_sid["sess-stream-1"]["has_chart"] is True
        assert by_sid["sess-hitl-1"]["last_status"] == "interrupted"

        detail = client.get("/api/v1/chats/t-hist/u-hist/sess-stream-1")
        assert detail.status_code == 200
        run = detail.json()["runs"][0]
        assert run["kpi_summary"]["nrr_pct"] > 0
        assert len(run["events"]) > 0
        assert len(run["trace_logs"]) > 0
        assert run["final_narrative"]

        # Tenant isolation blocks cross-tenant access.
        assert client.get("/api/v1/chats/other-tenant/u-hist/sess-stream-1").status_code == 404

        # Resuming HITL transitions saved chat status from interrupted -> completed.
        resumed = client.post(
            "/api/v1/analyze/resume",
            json={
                "tenant_id": "t-hist",
                "user_id": "u-hist",
                "session_id": "sess-hitl-1",
                "approved": True,
                "reviewer_note": "Approved",
            },
        )
        assert resumed.status_code == 200
        hitl_detail = client.get("/api/v1/chats/t-hist/u-hist/sess-hitl-1").json()
        assert hitl_detail["session"]["last_status"] == "completed"
        assert hitl_detail["runs"][0]["interrupted"] is False
        assert hitl_detail["runs"][0]["hitl_decision"]["approved"] is True

        # Deleting a saved chat deletes history without touching WORM audit records.
        deleted = client.delete("/api/v1/chats/t-hist/u-hist/sess-hitl-1")
        assert deleted.status_code == 200
        assert deleted.json()["deleted"] is True
        assert client.get("/api/v1/chats/t-hist/u-hist/sess-hitl-1").status_code == 404
        audit = client.get("/api/v1/audit/t-hist/u-hist/sess-hitl-1").json()
        assert len(audit["records"]) >= 1


def test_followup_questions_preserve_context_reset_stale_branches_and_persist(
    tmp_path: Path,
) -> None:
    from src.orchestrator.router import route_finance_query

    cfg = _make_test_settings(tmp_path)
    app = create_app(cfg)
    with TestClient(app) as client:
        # Turn 1: Blended internal + Datadog query
        t1 = client.post(
            "/api/v1/analyze",
            json={
                "tenant_id": "t-follow",
                "user_id": "u-follow",
                "session_id": "followup-1",
                "query": "Compare our Q3 internal SaaS ARR, NRR, and GRR against Datadog 10-Q/10-K revenue trend",
                "include_chart": True,
                "require_hitl": False,
            },
        )
        assert t1.status_code == 200
        d1 = t1.json()
        assert "sql_branch" in (d1.get("sql_results") or {})
        assert "web_branch" in (d1.get("web_findings") or {})

        # Turn 2: Elliptical follow-up ("What about 2026-Q2?") inherits Datadog + blended scope
        t2 = client.post(
            "/api/v1/analyze",
            json={
                "tenant_id": "t-follow",
                "user_id": "u-follow",
                "session_id": "followup-1",
                "query": "What about 2026-Q2?",
                "include_chart": False,
                "require_hitl": False,
            },
        )
        assert t2.status_code == 200
        d2 = t2.json()
        assert d2["sql_results"]["sql_branch"]["fiscal_quarter"] == "2026-Q2"
        assert "web_branch" in (d2.get("web_findings") or {})

        # Turn 3: Pivot to internal-only must NOT leak prior Datadog web_findings
        t3 = client.post(
            "/api/v1/analyze",
            json={
                "tenant_id": "t-follow",
                "user_id": "u-follow",
                "session_id": "followup-1",
                "query": "Show our Q3 internal SaaS ARR only",
                "include_chart": False,
                "require_hitl": False,
            },
        )
        assert t3.status_code == 200
        d3 = t3.json()
        assert "sql_branch" in (d3.get("sql_results") or {})
        assert d3.get("web_findings") == {}

        detail = client.get("/api/v1/chats/t-follow/u-follow/followup-1").json()
        assert detail["session"]["run_count"] == 3
        assert [r["query"] for r in detail["runs"]] == [
            "Compare our Q3 internal SaaS ARR, NRR, and GRR against Datadog 10-Q/10-K revenue trend",
            "What about 2026-Q2?",
            "Show our Q3 internal SaaS ARR only",
        ]

    # Router unit check: standalone external pivot does not leak internal sql_branch
    standalone_pivot = route_finance_query(
        "Analyze Apple's revenue",
        prior_turns=[
            {
                "query": "Calculate our Q3 internal SaaS ARR",
                "fiscal_quarter": "2026-Q3",
                "external_entities": [],
                "selected_branches": ["sql_branch", "kpi_branch"],
            }
        ],
    )
    assert standalone_pivot.selected_branches == ["web_branch"]


def test_clarification_before_guessing_and_symbol_continuity(tmp_path: Path) -> None:
    from src.orchestrator.chat_history import ChatHistoryStore
    from src.orchestrator.router import route_finance_query

    cfg = _make_test_settings(tmp_path)
    app = create_app(cfg)
    with TestClient(app) as client:
        # Turn 1: Ambiguous dual-listed comparison with buy question should ask clarifying questions first
        t1 = client.post(
            "/api/v1/analyze",
            json={
                "tenant_id": "t-clarify",
                "user_id": "u-clarify",
                "session_id": "clarify-1",
                "query": "Compare HDFC and ICICI and let me know which one should i buy?",
                "include_chart": True,
                "require_hitl": False,
            },
        )
        assert t1.status_code == 200
        d1 = t1.json()
        assert len(d1.get("clarification_questions") or []) >= 2
        assert d1.get("web_findings") == {}
        assert "clarif" in (d1.get("final_narrative") or "").lower()

        # Verify ChatHistoryStore recorded clarification_asked on Turn 1
        recent_t1 = app.state.chat_history.get_recent_turns_context(
            tenant_id="t-clarify",
            user_id="u-clarify",
            session_id="clarify-1",
        )
        assert len(recent_t1) == 1
        assert recent_t1[0]["clarification_asked"] is True

        # Repeating the unclarified question on Turn 2 must KEEP asking clarifying questions
        repeat_plan = route_finance_query("which one should i buy?", prior_turns=recent_t1)
        assert [q["id"] for q in repeat_plan.clarification_questions] == [
            "listing_scope",
            "evaluation_lens",
        ]

        # Answering even after two clarification turns preserves Turn 1 entity context
        multi_clarify_turns = [
            *recent_t1,
            {
                "query": "which one should i buy?",
                "fiscal_quarter": "2026-Q3",
                "external_entities": ["HDFC", "ICICI"],
                "resolved_symbols": [],
                "currencies": [],
                "clarification_asked": True,
                "selected_branches": ["web_branch"],
            },
        ]
        short_answer_plan = route_finance_query("NSE India", prior_turns=multi_clarify_turns)
        assert short_answer_plan.clarification_questions == []
        assert short_answer_plan.selected_branches == ["web_branch"]
        assert "HDFC" in " ".join(short_answer_plan.external_entities).upper()

        # Turn 2 reply: combines original query cleanly and skips re-clarifying
        reply = "NSE India (INR — HDFCBANK.NS vs ICICIBANK.NS) with 1Y momentum and 6Q fundamentals"
        plan_t2 = route_finance_query(reply, prior_turns=recent_t1)
        assert plan_t2.clarification_questions == []
        assert plan_t2.selected_branches == ["web_branch"]
        combined_entities = " ".join(plan_t2.external_entities).upper()
        assert "HDFC" in combined_entities and "ICICI" in combined_entities

        # Persist Turn 2 resolved symbols & INR currency via enrich_telemetry
        enriched = ChatHistoryStore.enrich_telemetry(
            {
                "traceId": "tr-t2",
                "selectedBranches": ["web_branch"],
                "completedBranches": ["web_branch"],
            },
            {
                "fiscal_quarter": "2026-Q3",
                "external_entities": ["HDFCBANK.NS", "ICICIBANK.NS"],
                "selected_branches": ["web_branch"],
                "web_findings": {
                    "web_branch": {
                        "resolved_entities": [
                            {"symbol": "HDFCBANK.NS"},
                            {"symbol": "ICICIBANK.NS"},
                        ],
                        "market_datasets": [
                            {
                                "symbols": ["HDFCBANK.NS", "ICICIBANK.NS"],
                                "currencies": ["INR"],
                            }
                        ],
                    }
                },
            },
        )
        assert enriched["resolvedSymbols"] == ["HDFCBANK.NS", "ICICIBANK.NS"]
        assert enriched["currencies"] == ["INR"]

        app.state.chat_history.save_run(
            trace_id="tr-t2",
            tenant_id="t-clarify",
            user_id="u-clarify",
            session_id="clarify-1",
            query=reply,
            include_chart=True,
            require_hitl=False,
            status="completed",
            error_detail=None,
            llm_mode="offline",
            elapsed_ms=10.0,
            interrupted=False,
            interrupt_payload=None,
            hitl_decision=None,
            kpi_summary=None,
            chart_specs=[],
            validated_images=None,
            final_narrative="Compared HDFCBANK.NS and ICICIBANK.NS in INR.",
            events=[],
            trace_logs=[],
            telemetry=enriched,
        )

        # Turn 3 follow-up: inherits web_branch and keeps .NS + INR continuity without switching to HDB/IBN
        recent_t2 = app.state.chat_history.get_recent_turns_context(
            tenant_id="t-clarify",
            user_id="u-clarify",
            session_id="clarify-1",
        )
        assert recent_t2[-1]["resolved_symbols"] == ["HDFCBANK.NS", "ICICIBANK.NS"]
        assert recent_t2[-1]["currencies"] == ["INR"]

        plan_t3 = route_finance_query(
            "Why didn't you compare share prices and momentum?",
            prior_turns=recent_t2,
        )
        assert plan_t3.clarification_questions == []
        assert plan_t3.selected_branches == ["web_branch"]

    # Explicit / non-ambiguous queries must NOT pause for clarification
    explicit_plan = route_finance_query("Show Reliance Results and trends")
    assert explicit_plan.clarification_questions == []


def test_ambiguous_queries_clarify_instead_of_falling_back_to_unrelated_data(
    tmp_path: Path,
) -> None:
    import httpx
    from src.orchestrator.router import route_finance_query
    from src.tools.market_data import search_market_entities

    # 1. Vague / unclassified queries must NOT fall back to internal SaaS sql_branch
    for vague_q in (
        "Compare performance",
        "Which bank is better?",
        "What should I buy?",
        "Why didn't you compare share prices?",
    ):
        plan = route_finance_query(vague_q)
        assert len(plan.clarification_questions) >= 1, f"Expected clarification for: {vague_q}"
        assert "sql_branch" not in plan.selected_branches

    # 2. SEC filing query without any company must NOT silently default to Datadog CIK
    sec_plan = route_finance_query("Analyze 10-K and 10-Q SEC filings revenue trend")
    assert sec_plan.cik is None
    assert len(sec_plan.clarification_questions) == 1
    assert sec_plan.clarification_questions[0]["id"] == "sec_entity"

    # 3. Lowercase ambiguous entity pair must trigger listing clarification, not SQL fallback
    lc_plan = route_finance_query("compare hdfc and icici")
    assert "sql_branch" not in lc_plan.selected_branches
    assert any(q["id"] == "listing_scope" for q in lc_plan.clarification_questions)

    # 4. API integration: vague query returns clarification & empty sql_results/web_findings
    cfg = _make_test_settings(tmp_path)
    app = create_app(cfg)
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/analyze",
            json={
                "tenant_id": "t-nofb",
                "user_id": "u-nofb",
                "session_id": "nofb-1",
                "query": "What should I buy?",
                "include_chart": True,
                "require_hitl": False,
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert len(body.get("clarification_questions") or []) >= 1
        assert body.get("sql_results") == {}
        assert body.get("web_findings") == {}

    # 5. Strict exchange search must NOT drop region/exchange filters to return US homonyms
    async def _check_strict_exchange() -> None:
        mock_transport = httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                json={
                    "quotes": [
                        {
                            "symbol": "FOO",
                            "shortname": "Foo US Corp",
                            "exchange": "NYQ",
                            "exchDisp": "NYSE",
                            "quoteType": "EQUITY",
                        }
                    ]
                },
            )
        )
        out = await search_market_entities(
            query="Foo",
            exchange="NSE",
            transport=mock_transport,
        )
        assert out["entities"] == []
        assert "NSI" in (out.get("notice") or "")

    import asyncio

    asyncio.run(_check_strict_exchange())
