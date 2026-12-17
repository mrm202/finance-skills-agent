"""FastAPI SSE streaming gateway, HITL resume, SSRF asset proxy, MCP endpoints, and security middleware."""

from __future__ import annotations

import hmac
import json
import logging
import uuid
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from langgraph.types import Command
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from src.config import Settings, build_tenant_thread_id, settings as default_settings
from src.data.seed_db import ensure_seeded_database
from src.mcp_servers.postgres_views_server import create_postgres_mcp_app
from src.mcp_servers.sec_edgar_server import create_sec_edgar_mcp_app
from src.mcp_servers.web_search_server import create_web_search_mcp_app
from src.middleware.guardrails import SessionGuardrailTracker, audit_draft_response
from src.middleware.security_headers import SecurityHeadersMiddleware, SlidingWindowRateLimiter
from src.middleware.sql_ast_guard import SQLSecurityError, validate_and_normalize_sql
from src.orchestrator.chat_history import ChatHistoryStore, StreamHistoryCollector
from src.orchestrator.graph import FinanceOrchestratorRuntime
from src.orchestrator.persistence import (
    ThreadConcurrencyError,
    ThreadMutexRegistry,
    checkpointer_lifespan,
)
from src.orchestrator.trace_events import utc_now_iso
from src.tools.dataset_store import SignedDatasetStore
from src.tools.ssrf_image_proxy import SSRFSecurityError, canonicalize_https_url, is_forbidden_ip

class IngressProbeRequest(BaseModel):
    session_key: str = Field(default="security-sandbox", min_length=1, max_length=64)
    prompt: str = Field(..., min_length=1, max_length=4000)
    reset_session: bool = False


class OutputAuditProbeRequest(BaseModel):
    draft_markdown: str = Field(..., min_length=1, max_length=8000)
    allowed_proxy_paths: list[str] = Field(default_factory=list)
    valid_dataset_refs: list[str] = Field(default_factory=list)
    valid_sec_accessions: list[str] = Field(default_factory=list)


class AnalyzeRequest(BaseModel):
    tenant_id: str = Field(..., min_length=1, max_length=64)
    user_id: str = Field(..., min_length=1, max_length=64)
    session_id: str = Field(..., min_length=1, max_length=64)
    query: str = Field(..., min_length=3, max_length=4000)
    include_chart: bool = True
    require_hitl: bool = False


class ResumeRequest(BaseModel):
    tenant_id: str = Field(..., min_length=1, max_length=64)
    user_id: str = Field(..., min_length=1, max_length=64)
    session_id: str = Field(..., min_length=1, max_length=64)
    approved: bool
    reviewer_note: str = ""


class SQLProbeRequest(BaseModel):
    sql: str = Field(..., min_length=1, max_length=4000)


class SSRFProbeRequest(BaseModel):
    url: str = Field(..., min_length=1, max_length=2000)


def _build_initial_state(
    *,
    trace_id: str,
    thread_id: str,
    req: AnalyzeRequest,
    sanitized_query: str,
    prior_turns: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Construct the initial LangGraph FinanceState payload for a new turn."""
    return {
        "trace_id": trace_id,
        "thread_id": thread_id,
        "user_id": req.user_id,
        "query": sanitized_query,
        "fiscal_quarter": "2026-Q3",
        "cik": None,
        "selected_branches": [],
        "include_chart": req.include_chart,
        "require_hitl": req.require_hitl,
        "sql_results": {"__reset__": True},
        "web_findings": {"__reset__": True},
        "validated_images": {"__reset__": True},
        "skill_audit_events": {"__reset__": True},
        "dataset_refs": ["__RESET__"],
        "sec_accessions": ["__RESET__"],
        "allowed_proxy_paths": ["__RESET__"],
        "kpi_summary": None,
        "chart_spec": None,
        "chart_specs": [],
        "draft_narrative": "",
        "final_narrative": "",
        "audit_report": None,
        "hitl_decision": None,
        "fiscal_quarters": [],
        "external_entities": [],
        "prior_turns": prior_turns or [],
    }


def _configure_logging() -> logging.Logger:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    return logging.getLogger("finops.api")


logger = _configure_logging()


def create_app(app_settings: Settings | None = None) -> FastAPI:
    cfg = app_settings or default_settings

    shared_dataset_store = SignedDatasetStore(
        secret_key=cfg.app_secret_key,
        db_path=cfg.dataset_db_path,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        ensure_seeded_database(cfg.sqlite_db_path)
        runtime = FinanceOrchestratorRuntime(
            skills_dir=cfg.skills_dir,
            skills_lock_path=cfg.skills_lock_path,
            db_path=cfg.sqlite_db_path,
            audit_db_path=cfg.audit_db_path,
            dataset_db_path=cfg.dataset_db_path,
            dataset_store=shared_dataset_store,
            image_cache_db_path=cfg.image_cache_db_path,
            secret_key=cfg.app_secret_key,
            sec_user_agent=cfg.sec_edgar_user_agent,
            sec_max_rps=cfg.sec_max_rps,
            llm_api_key=cfg.resolved_llm_api_key(),
            llm_base_url=cfg.llm_base_url,
            llm_model=cfg.llm_model,
            llm_fallback_model=cfg.llm_fallback_model,
            sec_live_mode=cfg.sec_live_mode,
            tavily_api_key=cfg.tavily_api_key,
            brave_api_key=cfg.brave_api_key,
        )
        async with checkpointer_lifespan(
            sqlite_path=cfg.checkpoint_db_path,
            database_url=cfg.database_url,
        ) as checkpointer:
            app.state.cfg = cfg
            app.state.runtime = runtime
            app.state.graph = runtime.build_graph(checkpointer=checkpointer)
            app.state.guardrails = SessionGuardrailTracker()
            app.state.thread_mutex = ThreadMutexRegistry()
            app.state.chat_history = ChatHistoryStore(
                db_path=cfg.chat_history_db_path,
                database_url=cfg.database_url,
            )
            yield

    app = FastAPI(
        title="Build at Damco — Boundary-Enforced Finance AI",
        version="0.2.0",
        lifespan=lifespan,
    )
    app.add_middleware(
        SecurityHeadersMiddleware,
        rate_limiter=SlidingWindowRateLimiter(max_requests=60, window_seconds=60),
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(cfg.allowed_origins_set()),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def verify_api_auth(authorization: str | None = Header(default=None)) -> None:
        if not cfg.api_auth_token:
            return
        expected = f"Bearer {cfg.api_auth_token}"
        if not authorization or not hmac.compare_digest(authorization, expected):
            raise HTTPException(status_code=401, detail="Invalid or missing API Bearer token")

    def verify_security_sandbox(authorization: str | None = Header(default=None)) -> None:
        if cfg.app_env.lower() == "production" and not cfg.enable_security_sandbox:
            raise HTTPException(status_code=403, detail="Security sandbox is disabled")
        verify_api_auth(authorization)

    app.mount(
        "/api/mcp/postgres",
        create_postgres_mcp_app(
            db_path=cfg.sqlite_db_path,
            dataset_store=shared_dataset_store,
            allowed_origins=cfg.allowed_origins_set(),
            bearer_token=cfg.api_auth_token,
        ),
    )
    app.mount(
        "/api/mcp/sec",
        create_sec_edgar_mcp_app(
            user_agent=cfg.sec_edgar_user_agent,
            allowed_origins=cfg.allowed_origins_set(),
            max_rps=cfg.sec_max_rps,
            bearer_token=cfg.api_auth_token,
        ),
    )
    app.mount(
        "/api/mcp/web",
        create_web_search_mcp_app(
            tavily_api_key=cfg.tavily_api_key,
            brave_api_key=cfg.brave_api_key,
            allowed_origins=cfg.allowed_origins_set(),
            dataset_store=shared_dataset_store,
            bearer_token=cfg.api_auth_token,
        ),
    )

    @app.get("/health")
    @app.get("/api/v1/health")
    async def health() -> dict[str, Any]:
        runtime: FinanceOrchestratorRuntime = app.state.runtime
        return {
            "status": "ok",
            "environment": cfg.app_env,
            "llm_mode": runtime.llm_mode,
            "auth_required": bool(cfg.api_auth_token),
            "persistence": "postgres" if cfg.database_url else "sqlite",
            "verified_skills": {name: s.sha256 for name, s in runtime.registry.skills.items()},
        }

    @app.get("/api/v1/metrics")
    async def metrics() -> dict[str, Any]:
        runtime: FinanceOrchestratorRuntime = app.state.runtime
        return {
            "llm_gateway": runtime.gateway.metrics.snapshot(runtime.gateway.breaker),
            "verified_skill_count": len(runtime.registry.skills),
            "persistence": "postgres" if cfg.database_url else "sqlite",
        }

    @app.post("/api/v1/analyze", dependencies=[Depends(verify_api_auth)])
    async def analyze_sync(req: AnalyzeRequest) -> dict[str, Any]:
        thread_id = build_tenant_thread_id(req.tenant_id, req.user_id, req.session_id)
        guard_res = app.state.guardrails.inspect_ingress(thread_id, req.query)
        if guard_res.blocked:
            raise HTTPException(status_code=400, detail=guard_res.reason)

        trace_id = uuid.uuid4().hex
        prior_turns = app.state.chat_history.get_recent_turns_context(
            tenant_id=req.tenant_id,
            user_id=req.user_id,
            session_id=req.session_id,
            limit=4,
        )
        initial_state = _build_initial_state(
            trace_id=trace_id,
            thread_id=thread_id,
            req=req,
            sanitized_query=guard_res.sanitized_text,
            prior_turns=prior_turns,
        )
        config = {"configurable": {"thread_id": thread_id}}
        try:
            t_start = time.perf_counter()
            async with app.state.thread_mutex.acquire(thread_id):
                result = await app.state.graph.ainvoke(
                    initial_state,
                    config=config,
                    durability="sync",
                )
        except ThreadConcurrencyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        elapsed_ms = round((time.perf_counter() - t_start) * 1000.0, 1)
        interrupted = "__interrupt__" in result
        interrupt_payload = (
            [i.value for i in result.get("__interrupt__", [])] if interrupted else None
        )
        chart_specs = result.get("chart_specs") or (
            [result["chart_spec"]] if result.get("chart_spec") else []
        )
        hitl_decision = result.get("hitl_decision")
        run_status = "interrupted" if interrupted else (
            "rejected"
            if isinstance(hitl_decision, dict) and hitl_decision.get("approved") is False
            else "completed"
        )
        app.state.chat_history.save_run(
            trace_id=trace_id,
            tenant_id=req.tenant_id,
            user_id=req.user_id,
            session_id=req.session_id,
            query=guard_res.sanitized_text,
            include_chart=req.include_chart,
            require_hitl=req.require_hitl,
            status=run_status,
            llm_mode=app.state.runtime.llm_mode,
            elapsed_ms=elapsed_ms,
            interrupted=interrupted,
            interrupt_payload=interrupt_payload[0] if interrupt_payload else None,
            hitl_decision=hitl_decision,
            kpi_summary=result.get("kpi_summary"),
            chart_specs=chart_specs,
            validated_images=result.get("validated_images"),
            final_narrative=result.get("final_narrative"),
            telemetry=app.state.chat_history.enrich_telemetry(
                {
                    "traceId": trace_id,
                    "threadId": thread_id,
                    "ingressLatencyMs": round(guard_res.latency_ms, 2),
                    "serverElapsedMs": elapsed_ms,
                    "fiscalQuarter": result.get("fiscal_quarter"),
                    "externalEntities": result.get("external_entities") or [],
                    "selectedBranches": result.get("selected_branches") or [],
                    "completedBranches": [],
                    "llmMode": app.state.runtime.llm_mode,
                },
                result,
            ),
        )

        return {
            "trace_id": trace_id,
            "thread_id": thread_id,
            "interrupted": interrupted,
            "interrupt_payload": interrupt_payload,
            "final_narrative": result.get("final_narrative"),
            "kpi_summary": result.get("kpi_summary"),
            "chart_spec": result.get("chart_spec"),
            "chart_specs": chart_specs,
            "validated_images": result.get("validated_images"),
            "sql_results": result.get("sql_results"),
            "web_findings": result.get("web_findings"),
            "sec_accessions": result.get("sec_accessions"),
            "audit_report": result.get("audit_report"),
            "hitl_decision": hitl_decision,
            "clarification_questions": result.get("clarification_questions") or [],
        }

    @app.post("/api/v1/analyze/resume", dependencies=[Depends(verify_api_auth)])
    async def resume_hitl(req: ResumeRequest) -> dict[str, Any]:
        thread_id = build_tenant_thread_id(req.tenant_id, req.user_id, req.session_id)
        config = {"configurable": {"thread_id": thread_id}}
        try:
            async with app.state.thread_mutex.acquire(thread_id):
                snapshot = await app.state.graph.aget_state(config)
                has_interrupt = bool(
                    snapshot
                    and getattr(snapshot, "tasks", None)
                    and any(getattr(task, "interrupts", None) for task in snapshot.tasks)
                )
                if not has_interrupt:
                    raise HTTPException(
                        status_code=409,
                        detail=f"No pending HITL interrupt found for thread '{thread_id}'",
                    )
                result = await app.state.graph.ainvoke(
                    Command(resume={"approved": req.approved, "reviewer_note": req.reviewer_note}),
                    config=config,
                    durability="sync",
                )
        except ThreadConcurrencyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        decision = result.get("hitl_decision") or {}
        approved = bool(decision.get("approved", False)) if isinstance(decision, dict) else bool(decision)
        app.state.chat_history.update_hitl_resolution(
            tenant_id=req.tenant_id,
            user_id=req.user_id,
            session_id=req.session_id,
            approved=approved,
            hitl_decision=decision,
            final_narrative=result.get("final_narrative"),
        )
        return {
            "thread_id": thread_id,
            "approved": approved,
            "final_narrative": result.get("final_narrative"),
            "hitl_decision": decision,
        }

    @app.post("/api/v1/analyze/stream", dependencies=[Depends(verify_api_auth)])
    async def analyze_stream(request: Request, req: AnalyzeRequest) -> EventSourceResponse:
        thread_id = build_tenant_thread_id(req.tenant_id, req.user_id, req.session_id)
        guard_res = app.state.guardrails.inspect_ingress(thread_id, req.query)
        if guard_res.blocked:
            raise HTTPException(status_code=400, detail=guard_res.reason)

        trace_id = uuid.uuid4().hex
        prior_turns = app.state.chat_history.get_recent_turns_context(
            tenant_id=req.tenant_id,
            user_id=req.user_id,
            session_id=req.session_id,
            limit=4,
        )
        initial_state = _build_initial_state(
            trace_id=trace_id,
            thread_id=thread_id,
            req=req,
            sanitized_query=guard_res.sanitized_text,
            prior_turns=prior_turns,
        )
        config = {"configurable": {"thread_id": thread_id}}

        async def event_generator() -> AsyncIterator[dict[str, str]]:
            t_start = time.perf_counter()
            started_at = utc_now_iso()
            runtime: FinanceOrchestratorRuntime = app.state.runtime
            collector = StreamHistoryCollector(
                trace_id=trace_id,
                thread_id=thread_id,
                session_id=req.session_id,
                query=guard_res.sanitized_text,
                include_chart=req.include_chart,
                require_hitl=req.require_hitl,
                llm_mode=runtime.llm_mode,
                ingress_latency_ms=guard_res.latency_ms,
                started_at_iso=started_at,
            )
            logger.info(
                "[stream] Started trace=%s thread=%s query=%r",
                trace_id[:12],
                thread_id[:24],
                guard_res.sanitized_text[:80],
            )
            yield {
                "event": "meta",
                "data": json.dumps(
                    {
                        "trace_id": trace_id,
                        "thread_id": thread_id,
                        "session_id": req.session_id,
                        "started_at": started_at,
                        "ingress_latency_ms": round(guard_res.latency_ms, 2),
                        "llm_mode": runtime.llm_mode,
                        "persistence": "postgres" if cfg.database_url else "sqlite",
                    }
                ),
            }
            try:
                async with app.state.thread_mutex.acquire(thread_id):
                    async for chunk in app.state.graph.astream(
                        initial_state,
                        config=config,
                        stream_mode=["updates", "custom"],
                        subgraphs=True,
                        version="v2",
                        durability="sync",
                    ):
                        collector.observe_chunk(chunk)
                        if await request.is_disconnected():
                            logger.warning("[stream] Client disconnected trace=%s", trace_id[:12])
                            break
                        yield {"event": "langgraph", "data": json.dumps(chunk, default=str)}
                elapsed_ms = round((time.perf_counter() - t_start) * 1000.0, 1)
                collector.mark_completed(elapsed_ms)

                state_values: dict[str, Any] = {}
                snapshot_interrupt: Any = None
                try:
                    snapshot = await app.state.graph.aget_state(config)
                    state_values = dict(getattr(snapshot, "values", None) or {})
                    for task in getattr(snapshot, "tasks", None) or []:
                        task_interrupts = getattr(task, "interrupts", None) or []
                        if task_interrupts:
                            snapshot_interrupt = getattr(task_interrupts[0], "value", None)
                            break
                except Exception:
                    pass

                interrupt_payload = snapshot_interrupt or collector.interrupt_payload
                interrupted = bool(interrupt_payload)
                hitl_decision = state_values.get("hitl_decision")
                run_status = (
                    "interrupted"
                    if interrupted
                    else (
                        "rejected"
                        if isinstance(hitl_decision, dict) and hitl_decision.get("approved") is False
                        else "completed"
                    )
                )
                chart_specs = (
                    state_values.get("chart_specs")
                    or ([state_values["chart_spec"]] if state_values.get("chart_spec") else [])
                    or collector.chart_specs
                )
                validated_images = collector.image_card or state_values.get("validated_images")
                collector.telemetry = app.state.chat_history.enrich_telemetry(
                    collector.telemetry,
                    state_values,
                )
                app.state.chat_history.save_run(
                    trace_id=trace_id,
                    tenant_id=req.tenant_id,
                    user_id=req.user_id,
                    session_id=req.session_id,
                    query=guard_res.sanitized_text,
                    include_chart=req.include_chart,
                    require_hitl=req.require_hitl,
                    status=run_status,
                    llm_mode=runtime.llm_mode,
                    elapsed_ms=elapsed_ms,
                    interrupted=interrupted,
                    interrupt_payload=interrupt_payload,
                    hitl_decision=hitl_decision,
                    kpi_summary=state_values.get("kpi_summary"),
                    chart_specs=chart_specs,
                    validated_images=validated_images,
                    final_narrative=state_values.get("final_narrative"),
                    events=collector.events,
                    trace_logs=collector.trace_logs,
                    telemetry=collector.telemetry,
                )

                logger.info("[stream] Completed trace=%s in %.1fms", trace_id[:12], elapsed_ms)
                yield {
                    "event": "done",
                    "data": json.dumps(
                        {
                            "trace_id": trace_id,
                            "thread_id": thread_id,
                            "elapsed_ms": elapsed_ms,
                            "completed_at": utc_now_iso(),
                        }
                    ),
                }
            except Exception as exc:
                elapsed_ms = round((time.perf_counter() - t_start) * 1000.0, 1)
                collector.mark_error(str(exc))
                try:
                    app.state.chat_history.save_run(
                        trace_id=trace_id,
                        tenant_id=req.tenant_id,
                        user_id=req.user_id,
                        session_id=req.session_id,
                        query=guard_res.sanitized_text,
                        include_chart=req.include_chart,
                        require_hitl=req.require_hitl,
                        status="error",
                        error_detail=str(exc),
                        llm_mode=runtime.llm_mode,
                        elapsed_ms=elapsed_ms,
                        events=collector.events,
                        trace_logs=collector.trace_logs,
                        telemetry=collector.telemetry,
                    )
                except Exception:
                    pass
                logger.exception("[stream] Error trace=%s: %s", trace_id[:12], exc)
                yield {"event": "error", "data": json.dumps({"detail": str(exc), "trace_id": trace_id})}

        return EventSourceResponse(
            event_generator(),
            headers={"X-Accel-Buffering": "no"},
        )
    
    @app.get("/api/v1/assets/img/{opaque_id}")
    async def get_proxied_image(opaque_id: str) -> Response:
        asset = app.state.runtime.image_proxy.get_asset(opaque_id)
        if asset is None:
            raise HTTPException(status_code=404, detail="Proxied image not found or expired")
        return Response(
            content=asset.content,
            media_type=asset.media_type,
            headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=300"},
        )

    @app.get("/api/v1/audit/{tenant_id}/{user_id}/{session_id}", dependencies=[Depends(verify_api_auth)])
    async def get_audit_trail(tenant_id: str, user_id: str, session_id: str) -> dict[str, Any]:
        thread_id = build_tenant_thread_id(tenant_id, user_id, session_id)
        records = app.state.runtime.audit_ledger.list_by_thread(thread_id)
        return {"thread_id": thread_id, "records": records}

    @app.get("/api/v1/chats", dependencies=[Depends(verify_api_auth)])
    async def list_chat_sessions(
        tenant_id: str,
        user_id: str,
        limit: int = 50,
        search: str | None = None,
    ) -> dict[str, Any]:
        sessions = app.state.chat_history.list_sessions(
            tenant_id=tenant_id,
            user_id=user_id,
            limit=limit,
            search=search,
        )
        return {"sessions": sessions}

    @app.get("/api/v1/chats/{tenant_id}/{user_id}/{session_id}", dependencies=[Depends(verify_api_auth)])
    async def get_chat_session(tenant_id: str, user_id: str, session_id: str) -> dict[str, Any]:
        detail = app.state.chat_history.get_session_detail(
            tenant_id=tenant_id,
            user_id=user_id,
            session_id=session_id,
        )
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Chat session '{session_id}' not found")
        return detail

    @app.delete("/api/v1/chats/{tenant_id}/{user_id}/{session_id}", dependencies=[Depends(verify_api_auth)])
    async def delete_chat_session(tenant_id: str, user_id: str, session_id: str) -> dict[str, Any]:
        deleted = app.state.chat_history.delete_session(
            tenant_id=tenant_id,
            user_id=user_id,
            session_id=session_id,
        )
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Chat session '{session_id}' not found")
        return {"deleted": True, "session_id": session_id}

    @app.post("/api/v1/security/test-sql", dependencies=[Depends(verify_security_sandbox)])
    async def test_sql_guard(req: SQLProbeRequest) -> dict[str, Any]:
        try:
            normalized = validate_and_normalize_sql(req.sql)
            return {"allowed": True, "normalized_sql": normalized, "error": None}
        except SQLSecurityError as exc:
            return {"allowed": False, "normalized_sql": None, "error": str(exc)}

    @app.post("/api/v1/security/test-ssrf", dependencies=[Depends(verify_security_sandbox)])
    async def test_ssrf_guard(req: SSRFProbeRequest) -> dict[str, Any]:
        candidate = req.url.strip()
        try:
            try:
                if is_forbidden_ip(candidate):
                    return {"allowed": False, "error": f"Forbidden/transition IP blocked: {candidate}"}
            except ValueError:
                pass
            canonical, host, _ = canonicalize_https_url(candidate)
            return {"allowed": True, "canonical_url": canonical, "host": host, "error": None}
        except SSRFSecurityError as exc:
            return {"allowed": False, "error": str(exc)}

    sandbox_guardrails = SessionGuardrailTracker()

    @app.post("/api/v1/security/test-ingress", dependencies=[Depends(verify_security_sandbox)])
    async def test_ingress_guard(req: IngressProbeRequest) -> dict[str, Any]:
        if req.reset_session:
            sandbox_guardrails.reset_session(req.session_key)
        res = sandbox_guardrails.inspect_ingress(req.session_key, req.prompt)
        return {
            "blocked": res.blocked,
            "reason": res.reason,
            "sanitized_text": res.sanitized_text,
            "latency_ms": round(res.latency_ms, 3),
            "cooldown_active": res.cooldown_active,
        }

    @app.post("/api/v1/security/test-output-audit", dependencies=[Depends(verify_security_sandbox)])
    async def test_output_audit_guard(req: OutputAuditProbeRequest) -> dict[str, Any]:
        res = audit_draft_response(
            req.draft_markdown,
            allowed_proxy_paths=set(req.allowed_proxy_paths),
            valid_dataset_refs=set(req.valid_dataset_refs),
            valid_sec_accessions=set(req.valid_sec_accessions),
        )
        return {
            "audited_markdown": res.audited_markdown,
            "stripped_external_images": res.stripped_external_images,
            "redactions_applied": res.redactions_applied,
            "provenance_verified": res.provenance_verified,
        }

    return app
    


app = create_app()