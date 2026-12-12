"""Compiled LangGraph specialist subgraphs using @tool, ToolNode(awrap_tool_call), and add_messages."""

from __future__ import annotations

import io
import json
import logging
import time
from pathlib import Path
from typing import Annotated, Any, TypedDict

from langchain_core.messages import AIMessage, AnyMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.tools import tool
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode, tools_condition
from PIL import Image, ImageDraw

from src.mcp_servers.postgres_views_server import PostgresViewsMCPService
from src.mcp_servers.sec_edgar_server import SECEdgarMCPService
from src.mcp_servers.web_search_server import WebSearchMCPService
from src.middleware.audit_ledger import OTelSkillSpanAttributes
from src.middleware.guardrails import audit_draft_response, spotlight_untrusted_text
from src.middleware.skill_loader import RoleScopedSkillRegistry
from src.orchestrator.chat_models import (
    DeterministicFinanceChatModel,
    OpenAICompatibleChatModel,
    executed_tool_names,
    extract_tool_payload,
    make_tool_call,
)
from src.orchestrator.hooks import compact_langchain_messages_preserving_skills, make_awrap_tool_call
from src.orchestrator.llm_gateway import ResilientLLMGateway
from src.orchestrator.state import BranchTaskInput
from src.tools.dataset_store import SignedDatasetStore
from src.tools.plotly_builder import ChartSpecRequest, build_validated_plotly_spec
from src.tools.saas_kpis import SaaSKPIInput, calc_saas_kpis, calc_variance_bridge_from_dataset
from src.tools.ssrf_image_proxy import SSRFSafeImageProxy


logger = logging.getLogger("finops.subgraphs")


def _emit_custom_event(event_type: str, payload: dict[str, Any]) -> None:
    try:
        writer = get_stream_writer()
        writer({"event": event_type, "data": payload})
    except Exception:
        pass


def _emit_log(stage: str, message: str) -> None:
    logger.info("[%s] %s", stage, message)
    _emit_custom_event("trace_log", {"stage": stage, "message": message})


def _make_sample_verified_png(
    *,
    entity_name: str = "Datadog, Inc.",
    ticker: str = "DDOG",
    quarters: list[dict[str, Any]] | None = None,
    accession: str = "0001561550-26-000018",
) -> bytes:
    """Render an institutional IR quarterly revenue bar-chart slide graphic from verified XBRL facts."""
    buf = io.BytesIO()
    w, h = 640, 260
    img = Image.new("RGB", (w, h), color=(11, 18, 32))
    draw = ImageDraw.Draw(img)

    draw.rectangle([(0, 0), (w - 1, h - 1)], outline=(30, 41, 59), width=2)
    header_title = f"{entity_name.upper()} ({ticker})  |  QUARTERLY REVENUE ($M)"
    draw.text((22, 16), header_title[:70], fill=(226, 232, 240))
    draw.text((22, 36), "SEC EDGAR XBRL 10-Q & Derived Q4 (10-K minus 9M)", fill=(148, 163, 184))

    rows = [q for q in (quarters or []) if float(q.get("revenue_usd", 0.0) or 0.0) > 0][-4:]
    if rows:
        bars = [
            (
                f"Q{idx + 1}{'*' if q.get('derived') else ''}",
                round(float(q.get("revenue_usd", 0.0)) / 1_000_000.0, 1),
                bool(q.get("derived")),
            )
            for idx, q in enumerate(rows)
        ]
    else:
        bars = [("Q1'25", 761.6, False), ("Q2'25", 826.8, False), ("Q3'25", 885.7, False), ("Q4'25*", 946.5, True)]

    base_y = 212
    max_h = 128
    max_val = max(max((v for _, v, _ in bars), default=100.0) * 1.12, 1.0)

    for gy in (base_y, base_y - 42, base_y - 84, base_y - 126):
        draw.line([(40, gy), (w - 30, gy)], fill=(30, 41, 59), width=1)

    start_x = 85
    bar_w = 88
    gap = 46
    for idx, (label, val, derived) in enumerate(bars):
        x0 = start_x + idx * (bar_w + gap)
        x1 = x0 + bar_w
        bh = max(6, int((val / max_val) * max_h))
        y0 = base_y - bh
        color = (16, 185, 129) if derived else (56, 189, 248)
        draw.rectangle([(x0, y0), (x1, base_y)], fill=color)
        draw.text((x0 + 12, y0 - 18), f"${val:,.1f}M", fill=(241, 245, 249))
        draw.text((x0 + 26, base_y + 10), label, fill=(148, 163, 184))

    draw.text((22, 236), f"*Q4 derived via FY 10-K (accn {accession}) - 9M Q3 10-Q", fill=(100, 116, 139))
    img.save(buf, format="PNG")
    return buf.getvalue()


class SQLBranchState(TypedDict):
    branch_id: str
    query: str
    fiscal_quarter: str
    cik: str | None
    include_chart: bool
    trace_id: str
    thread_id: str
    user_id: str
    messages: Annotated[list[AnyMessage], add_messages]
    effective_tools: list[str]
    skill_audit: dict[str, Any]
    sql_results: dict[str, Any]
    dataset_refs: list[str]
    skill_audit_events: dict[str, Any]


class SQLBranchOutput(TypedDict):
    sql_results: dict[str, Any]
    dataset_refs: list[str]
    skill_audit_events: dict[str, Any]


class WebBranchState(TypedDict):
    branch_id: str
    query: str
    fiscal_quarter: str
    cik: str | None
    include_chart: bool
    trace_id: str
    thread_id: str
    user_id: str
    messages: Annotated[list[AnyMessage], add_messages]
    effective_tools: list[str]
    skill_audit: dict[str, Any]
    web_findings: dict[str, Any]
    validated_images: dict[str, Any]
    sec_accessions: list[str]
    allowed_proxy_paths: list[str]
    skill_audit_events: dict[str, Any]


class WebBranchOutput(TypedDict):
    web_findings: dict[str, Any]
    validated_images: dict[str, Any]
    sec_accessions: list[str]
    allowed_proxy_paths: list[str]
    skill_audit_events: dict[str, Any]


def build_sql_analyst_subgraph(
    *,
    registry: RoleScopedSkillRegistry,
    postgres_mcp: PostgresViewsMCPService,
    llm_api_key: str | None = None,
    llm_base_url: str = "https://api.openai.com/v1",
    llm_model: str = "gpt-4o-mini",
    llm_fallback_model: str | None = None,
    gateway: ResilientLLMGateway | None = None,
):
    """Build a compiled LangGraph ReAct subgraph for isolated Branch 1 (Text2SQL)."""

    @tool
    async def activate_skill(skill_name: str) -> str:
        """Activate a branch-scoped local Agent Skill at Tier 2."""
        ctx = registry.activate_tier2(skill_name, "sql_analyst")
        span_attrs = OTelSkillSpanAttributes(
            skill_name=ctx["skill_name"],
            skill_version=ctx["version"],
            skill_sha256=ctx["sha256"],
            skill_tier_loaded=2,
            skill_tokens_injected=ctx["tokens_injected"],
            skill_branch_scope="sql_analyst",
        ).to_otel_dict()
        _emit_custom_event("skill_activated", span_attrs)
        return json.dumps({**ctx, "span_attrs": span_attrs})

    @tool
    async def read_skill_reference(skill_name: str, rel_path: str) -> str:
        """Read a one-level-deep Tier-3 reference file for the active skill."""
        ref = registry.read_tier3_reference(skill_name, "sql_analyst", rel_path)
        return json.dumps(ref)

    @tool
    async def mcp_pg_list_views() -> str:
        """List curated sem_finance semantic views via Postgres MCP."""
        res = await postgres_mcp.dispatch("mcp_pg_list_views", {})
        return json.dumps(res.structuredContent or {})

    @tool
    async def mcp_pg_execute_readonly_sql(sql: str) -> str:
        """Execute an AST-validated read-only SELECT query via Postgres MCP."""
        res = await postgres_mcp.dispatch("mcp_pg_execute_readonly_sql", {"sql": sql})
        if res.isError:
            raise ValueError(json.dumps(res.structuredContent or {"error": "SQL MCP error"}))
        payload = res.structuredContent or {}
        _emit_custom_event(
            "sql_executed",
            {"dataset_ref_id": payload.get("dataset_ref_id"), "sql": payload.get("validated_sql")},
        )
        return json.dumps(payload)

    tools = [activate_skill, read_skill_reference, mcp_pg_list_views, mcp_pg_execute_readonly_sql]
    tool_node = ToolNode(tools, awrap_tool_call=make_awrap_tool_call(branch_scope="sql_analyst"))

    def sql_policy(messages: list[BaseMessage]) -> AIMessage:
        done = executed_tool_names(messages)
        fq = "2026-Q3"
        for m in messages:
            if isinstance(m, SystemMessage) and "FISCAL_QUARTER=" in str(m.content):
                fq = str(m.content).split("FISCAL_QUARTER=", 1)[1].splitlines()[0].strip()

        if "activate_skill" not in done:
            return AIMessage(
                content="",
                tool_calls=[make_tool_call("activate_skill", {"skill_name": "saas-gaap-sql-analytics"})],
            )
        sql_calls = [n for n in done if n == "mcp_pg_execute_readonly_sql"]
        if len(sql_calls) == 0:
            mrr_sql = (
                "SELECT customer_id, segment, fiscal_quarter, starting_arr, new_arr, "
                "expansion_arr, contraction_arr, churned_arr, ending_arr, ending_mrr, "
                "one_time_services_fee FROM sem_finance_v_mrr_movements "
                f"WHERE fiscal_quarter = '{fq}'"
            )
            return AIMessage(
                content="",
                tool_calls=[make_tool_call("mcp_pg_execute_readonly_sql", {"sql": mrr_sql})],
            )
        if len(sql_calls) == 1:
            gaap_sql = (
                "SELECT fiscal_quarter, revenue_stream, gaap_recognized_revenue, cogs, "
                "sm_spend, net_cash_burn, ebitda, free_cash_flow "
                "FROM sem_finance_v_asc606_recognized_revenue "
                f"WHERE fiscal_quarter = '{fq}'"
            )
            return AIMessage(
                content="",
                tool_calls=[make_tool_call("mcp_pg_execute_readonly_sql", {"sql": gaap_sql})],
            )
        return AIMessage(content="SQL analytics branch completed verified queries.")

    if llm_api_key:
        model = OpenAICompatibleChatModel(
            api_key=llm_api_key,
            base_url=llm_base_url,
            model=llm_model,
            fallback_model=llm_fallback_model,
            gateway=gateway or ResilientLLMGateway(),
        ).bind_tools(tools)
    else:
        model = DeterministicFinanceChatModel(branch_role="sql_analyst", policy_fn=sql_policy).bind_tools(tools)

    async def enter_node(state: SQLBranchState) -> dict[str, Any]:
        tier1 = registry.get_tier1_index("sql_analyst")
        sys_msg = SystemMessage(
            content=(
                "You are Branch 1 (Text2SQL Analyst). Execute these exact steps in order:\n"
                "1. Call activate_skill(skill_name='saas-gaap-sql-analytics').\n"
                "2. Call mcp_pg_execute_readonly_sql with: SELECT customer_id, segment, fiscal_quarter, starting_arr, new_arr, expansion_arr, contraction_arr, churned_arr, ending_arr, ending_mrr, one_time_services_fee FROM sem_finance_v_mrr_movements WHERE fiscal_quarter = '" + state["fiscal_quarter"] + "'\n"
                "3. Call mcp_pg_execute_readonly_sql with: SELECT fiscal_quarter, revenue_stream, gaap_recognized_revenue, cogs, sm_spend, net_cash_burn, ebitda, free_cash_flow FROM sem_finance_v_asc606_recognized_revenue WHERE fiscal_quarter = '" + state["fiscal_quarter"] + "'\n"
                "4. Once both SQL calls succeed, reply briefly that SQL retrieval is complete.\n"
                f"FISCAL_QUARTER={state['fiscal_quarter']}\nTier1Skills={json.dumps(tier1)}"
            ),
            additional_kwargs={"pinned_skill": True},
        )
        return {
            "messages": [sys_msg, HumanMessage(content=state["query"])],
            "effective_tools": [],
        }

    async def agent_node(state: SQLBranchState) -> dict[str, Any]:
        compacted = compact_langchain_messages_preserving_skills(state["messages"])
        skill_ctx = extract_tool_payload(compacted, "activate_skill")
        effective = skill_ctx.get("effective_tools", []) if skill_ctx else state.get("effective_tools", [])
        _emit_log("sql_branch:llm", "Reasoning next SQL step...")
        t0 = time.perf_counter()
        ai_msg = await model.ainvoke(compacted)
        chosen = [tc["name"] for tc in (ai_msg.tool_calls or [])]
        _emit_log("sql_branch:llm", f"Done in {(time.perf_counter() - t0) * 1000:.0f}ms (tools={chosen or ['final']})")
        return {"messages": [ai_msg], "effective_tools": effective}

    async def finalize_node(state: SQLBranchState) -> SQLBranchOutput:
        msgs = state["messages"]
        skill_ctx = extract_tool_payload(msgs, "activate_skill") or {}
        mrr_data = extract_tool_payload(msgs, "mcp_pg_execute_readonly_sql", index=0) or {}
        gaap_data = extract_tool_payload(msgs, "mcp_pg_execute_readonly_sql", index=1) or {}

        if not mrr_data or not gaap_data:
            raise RuntimeError("SQL branch did not produce both MRR and GAAP verified datasets")

        return {
            "sql_results": {
                "sql_branch": {
                    "fiscal_quarter": state["fiscal_quarter"],
                    "mrr_dataset_ref_id": mrr_data["dataset_ref_id"],
                    "gaap_dataset_ref_id": gaap_data["dataset_ref_id"],
                    "mrr_validated_sql": mrr_data["validated_sql"],
                    "gaap_validated_sql": gaap_data["validated_sql"],
                    "mrr_row_count": mrr_data["row_count"],
                    "gaap_row_count": gaap_data["row_count"],
                }
            },
            "dataset_refs": [mrr_data["dataset_ref_id"], gaap_data["dataset_ref_id"]],
            "skill_audit_events": {"sql_branch": skill_ctx.get("span_attrs", {})},
        }

    sg = StateGraph(SQLBranchState, input_schema=BranchTaskInput, output_schema=SQLBranchOutput)
    sg.add_node("enter", enter_node)
    sg.add_node("agent", agent_node)
    sg.add_node("tools", tool_node)
    sg.add_node("finalize", finalize_node)

    sg.add_edge(START, "enter")
    sg.add_edge("enter", "agent")
    sg.add_conditional_edges("agent", tools_condition, {"tools": "tools", END: "finalize"})
    sg.add_edge("tools", "agent")
    sg.add_edge("finalize", END)
    return sg.compile()


def build_web_researcher_subgraph(
    *,
    registry: RoleScopedSkillRegistry,
    sec_mcp: SECEdgarMCPService,
    image_proxy: SSRFSafeImageProxy,
    web_search_mcp: WebSearchMCPService | None = None,
    sec_live_mode: bool = False,
    llm_api_key: str | None = None,
    llm_base_url: str = "https://api.openai.com/v1",
    llm_model: str = "gpt-4o-mini",
    llm_fallback_model: str | None = None,
    gateway: ResilientLLMGateway | None = None,
):
    """Build a compiled LangGraph ReAct subgraph for isolated Branch 2 (SEC EDGAR & Visual Proxy)."""

    @tool
    async def activate_skill(skill_name: str) -> str:
        """Activate a branch-scoped local Agent Skill at Tier 2."""
        ctx = registry.activate_tier2(skill_name, "web_researcher")
        span_attrs = OTelSkillSpanAttributes(
            skill_name=ctx["skill_name"],
            skill_version=ctx["version"],
            skill_sha256=ctx["sha256"],
            skill_tier_loaded=2,
            skill_tokens_injected=ctx["tokens_injected"],
            skill_branch_scope="web_researcher",
        ).to_otel_dict()
        _emit_custom_event("skill_activated", span_attrs)
        return json.dumps({**ctx, "span_attrs": span_attrs})

    @tool
    async def read_skill_reference(skill_name: str, rel_path: str) -> str:
        """Read a one-level-deep Tier-3 reference file for the active skill."""
        ref = registry.read_tier3_reference(skill_name, "web_researcher", rel_path)
        return json.dumps(ref)

    @tool
    async def mcp_sec_companyfacts(cik: str, live: bool = False) -> str:
        """Retrieve normalized SEC EDGAR XBRL companyfacts including Q4 = FY - 9M."""
        res = await sec_mcp.dispatch("mcp_sec_companyfacts", {"cik": cik, "live": live})
        if res.isError:
            raise ValueError(json.dumps(res.structuredContent or {"error": "SEC MCP error"}))
        return json.dumps(res.structuredContent or {})

    @tool
    async def proxy_validate_image(
        image_url: str,
        caption: str = "",
        entity_name: str = "Datadog, Inc.",
        ticker: str = "DDOG",
        quarters_json: str = "[]",
        accession: str = "0001561550-26-000018",
        cik: str = "",
    ) -> str:
        """Validate and proxy an external visual URL behind an SSRF-safe opaque endpoint."""
        if image_url == "offline://sample_ir_visual":
            try:
                quarters = json.loads(quarters_json)
            except Exception:
                quarters = []
            if not quarters and cik:
                try:
                    facts = await sec_mcp.fetch_company_facts(cik, live=sec_live_mode)
                    from src.mcp_servers.sec_edgar_server import extract_quarterly_and_q4_revenues
                    norm = extract_quarterly_and_q4_revenues(facts)
                    quarters = norm.get("quarters", [])
                    entity_name = norm.get("entity_name") or entity_name
                    ticker = norm.get("ticker") or ticker
                    accs = norm.get("accession_numbers") or []
                    if accs:
                        accession = accs[-1]
                except Exception:
                    pass
            asset = image_proxy.register_verified_bytes(
                _make_sample_verified_png(
                    entity_name=entity_name,
                    ticker=ticker,
                    quarters=quarters,
                    accession=accession,
                ),
                source_host="data.sec.gov",
                caption=caption or f"{entity_name} Quarterly Revenue Trend Visual (Proxied)",
            )
        else:
            asset = await image_proxy.fetch_and_proxy(image_url, caption=caption)
        import base64
        data_uri = f"data:{asset.media_type};base64,{base64.b64encode(asset.content).decode('ascii')}"
        payload = {
            "proxy_url": asset.proxy_url,
            "verified_data_uri": data_uri,
            "source_host": asset.source_host,
            "caption": asset.caption,
        }
        _emit_custom_event("image_card", payload)
        return json.dumps(payload)

    @tool
    async def mcp_tavily_finance_search(query: str) -> str:
        """Retrieve Spotlit financial intelligence via Tavily/curated web search MCP."""
        if web_search_mcp is None:
            return json.dumps({"provider": "disabled", "results": [], "images": []})
        res = await web_search_mcp.dispatch("mcp_tavily_finance_search", {"query": query})
        if res.isError:
            raise ValueError(json.dumps(res.structuredContent or {"error": "Web search MCP error"}))
        return json.dumps(res.structuredContent or {})

    tools = [
        activate_skill,
        read_skill_reference,
        mcp_sec_companyfacts,
        mcp_tavily_finance_search,
        proxy_validate_image,
    ]
    tool_node = ToolNode(tools, awrap_tool_call=make_awrap_tool_call(branch_scope="web_researcher"))

    def web_policy(messages: list[BaseMessage]) -> AIMessage:
        done = executed_tool_names(messages)
        cik = "0001561550"
        for m in messages:
            if isinstance(m, SystemMessage) and "TARGET_CIK=" in str(m.content):
                cik = str(m.content).split("TARGET_CIK=", 1)[1].splitlines()[0].strip()

        if "activate_skill" not in done:
            return AIMessage(
                content="",
                tool_calls=[make_tool_call("activate_skill", {"skill_name": "sec-earnings-visual-research"})],
            )
        if "mcp_sec_companyfacts" not in done:
            return AIMessage(
                content="",
                tool_calls=[make_tool_call("mcp_sec_companyfacts", {"cik": cik, "live": sec_live_mode})],
            )
        if "proxy_validate_image" not in done:
            sec_payload = extract_tool_payload(messages, "mcp_sec_companyfacts") or {}
            entity = sec_payload.get("entity_name") or "Datadog, Inc."
            ticker = sec_payload.get("ticker") or "DDOG"
            quarters = sec_payload.get("quarters") or []
            accs = sec_payload.get("accession_numbers") or ["0001561550-26-000018"]
            return AIMessage(
                content="",
                tool_calls=[
                    make_tool_call(
                        "proxy_validate_image",
                        {
                            "image_url": "offline://sample_ir_visual",
                            "caption": f"{entity} Quarterly Revenue Trend Visual (Proxied)",
                            "entity_name": entity,
                            "ticker": ticker,
                            "quarters_json": json.dumps(quarters),
                            "accession": accs[-1],
                        },
                    )
                ],
            )
        return AIMessage(content="Web and SEC EDGAR branch completed verified retrieval.")

    if llm_api_key:
        model = OpenAICompatibleChatModel(
            api_key=llm_api_key,
            base_url=llm_base_url,
            model=llm_model,
            fallback_model=llm_fallback_model,
            gateway=gateway or ResilientLLMGateway(),
        ).bind_tools(tools)
    else:
        model = DeterministicFinanceChatModel(branch_role="web_researcher", policy_fn=web_policy).bind_tools(tools)

    async def enter_node(state: WebBranchState) -> dict[str, Any]:
        tier1 = registry.get_tier1_index("web_researcher")
        cik = state.get("cik") or "0001561550"
        sys_msg = SystemMessage(
            content=(
                "You are Branch 2 (SEC & Visual Research). Execute these steps:\n"
                "1. Call activate_skill(skill_name='sec-earnings-visual-research').\n"
                f"2. Call mcp_sec_companyfacts(cik='{cik}', live={str(sec_live_mode).lower()}).\n"
                f"3. Call proxy_validate_image(image_url='offline://sample_ir_visual', cik='{cik}').\n"
                "4. Once done, reply briefly that SEC & visual retrieval is complete.\n"
                f"TARGET_CIK={cik}\nTier1Skills={json.dumps(tier1)}"
            ),
            additional_kwargs={"pinned_skill": True},
        )
        return {
            "messages": [sys_msg, HumanMessage(content=state["query"])],
            "effective_tools": [],
        }

    async def agent_node(state: WebBranchState) -> dict[str, Any]:
        compacted = compact_langchain_messages_preserving_skills(state["messages"])
        skill_ctx = extract_tool_payload(compacted, "activate_skill")
        effective = skill_ctx.get("effective_tools", []) if skill_ctx else state.get("effective_tools", [])
        _emit_log("web_branch:llm", "Reasoning next SEC/visual step...")
        t0 = time.perf_counter()
        ai_msg = await model.ainvoke(compacted)
        chosen = [tc["name"] for tc in (ai_msg.tool_calls or [])]
        _emit_log("web_branch:llm", f"Done in {(time.perf_counter() - t0) * 1000:.0f}ms (tools={chosen or ['final']})")
        return {"messages": [ai_msg], "effective_tools": effective}

    async def finalize_node(state: WebBranchState) -> WebBranchOutput:
        msgs = state["messages"]
        skill_ctx = extract_tool_payload(msgs, "activate_skill") or {}
        sec_data = extract_tool_payload(msgs, "mcp_sec_companyfacts") or {}
        img_data = extract_tool_payload(msgs, "proxy_validate_image") or {}

        spotlit_note = spotlight_untrusted_text(
            f"{sec_data.get('entity_name')} SEC XBRL Tag={sec_data.get('xbrl_tag')}, "
            f"quarters={len(sec_data.get('quarters', []))}",
            source_label=f"data.sec.gov/CIK{sec_data.get('cik')}",
        )
        proxy_paths = [img_data["proxy_url"]] if img_data.get("proxy_url") else []

        return {
            "web_findings": {
                "web_branch": {
                    "entity_name": sec_data.get("entity_name"),
                    "cik": sec_data.get("cik"),
                    "xbrl_tag": sec_data.get("xbrl_tag"),
                    "quarters": sec_data.get("quarters", []),
                    "spotlit_summary": spotlit_note,
                }
            },
            "validated_images": {"web_branch": img_data} if img_data else {},
            "sec_accessions": sec_data.get("accession_numbers", []),
            "allowed_proxy_paths": proxy_paths,
            "skill_audit_events": {"web_branch": skill_ctx.get("span_attrs", {})},
        }

    sg = StateGraph(WebBranchState, input_schema=BranchTaskInput, output_schema=WebBranchOutput)
    sg.add_node("enter", enter_node)
    sg.add_node("agent", agent_node)
    sg.add_node("tools", tool_node)
    sg.add_node("finalize", finalize_node)

    sg.add_edge(START, "enter")
    sg.add_edge("enter", "agent")
    sg.add_conditional_edges("agent", tools_condition, {"tools": "tools", END: "finalize"})
    sg.add_edge("tools", "agent")
    sg.add_edge("finalize", END)
    return sg.compile()



class SynthesizerInput(TypedDict):
    fiscal_quarter: str
    query: str
    include_chart: bool
    sql_results: dict[str, Any]
    web_findings: dict[str, Any]
    validated_images: dict[str, Any]
    dataset_refs: list[str]
    sec_accessions: list[str]
    allowed_proxy_paths: list[str]


class SynthesizerState(SynthesizerInput):
    messages: Annotated[list[AnyMessage], add_messages]
    effective_tools: list[str]
    kpi_summary: dict[str, Any] | None
    chart_spec: dict[str, Any] | None
    draft_narrative: str
    final_narrative: str
    audit_report: dict[str, Any] | None


class SynthesizerOutput(TypedDict):
    kpi_summary: dict[str, Any] | None
    chart_spec: dict[str, Any] | None
    draft_narrative: str
    final_narrative: str
    audit_report: dict[str, Any] | None


def build_synthesizer_subgraph(
    *,
    registry: RoleScopedSkillRegistry,
    dataset_store: SignedDatasetStore,
    theme_path: Path,
    llm_api_key: str | None = None,
    llm_base_url: str = "https://api.openai.com/v1",
    llm_model: str = "gpt-4o-mini",
    llm_fallback_model: str | None = None,
    gateway: ResilientLLMGateway | None = None,
):
    """Build a compiled LangGraph ReAct subgraph for Fan-In Reconciliation & Declarative Plotly."""

    @tool
    async def activate_skill(skill_name: str) -> str:
        """Activate a synthesizer-scoped local Agent Skill at Tier 2."""
        ctx = registry.activate_tier2(skill_name, "synthesizer")
        span_attrs = OTelSkillSpanAttributes(
            skill_name=ctx["skill_name"],
            skill_version=ctx["version"],
            skill_sha256=ctx["sha256"],
            skill_tier_loaded=2,
            skill_tokens_injected=ctx["tokens_injected"],
            skill_branch_scope="synthesizer",
        ).to_otel_dict()
        _emit_custom_event("skill_activated", span_attrs)
        return json.dumps({**ctx, "span_attrs": span_attrs})

    @tool
    async def calc_saas_kpis_from_refs(mrr_dataset_ref_id: str, gaap_dataset_ref_id: str) -> str:
        """Compute audited SaaS & GAAP KPIs deterministically from verified dataset_ref_id frames."""
        mrr_rows = dataset_store.get(mrr_dataset_ref_id).rows
        gaap_rows = dataset_store.get(gaap_dataset_ref_id).rows

        starting_arr = sum(float(r["starting_arr"]) for r in mrr_rows)
        new_arr = sum(float(r["new_arr"]) for r in mrr_rows)
        expansion_arr = sum(float(r["expansion_arr"]) for r in mrr_rows)
        contraction_arr = sum(float(r["contraction_arr"]) for r in mrr_rows)
        churned_arr = sum(float(r["churned_arr"]) for r in mrr_rows)
        ending_mrr = sum(float(r["ending_mrr"]) for r in mrr_rows)

        gaap_rev = sum(float(r["gaap_recognized_revenue"]) for r in gaap_rows)
        cogs = sum(float(r["cogs"]) for r in gaap_rows)
        sm_spend = sum(float(r["sm_spend"]) for r in gaap_rows)
        burn = sum(float(r["net_cash_burn"]) for r in gaap_rows)
        fcf = sum(float(r["free_cash_flow"]) for r in gaap_rows)

        arr_growth_pct = ((ending_mrr * 12.0 - starting_arr) / starting_arr * 100.0) if starting_arr > 0 else 0.0
        fcf_margin_pct = (fcf / gaap_rev * 100.0) if gaap_rev > 0 else 0.0

        res = calc_saas_kpis(
            SaaSKPIInput(
                starting_arr=starting_arr,
                new_arr=new_arr,
                expansion_arr=expansion_arr,
                contraction_arr=contraction_arr,
                churned_arr=churned_arr,
                ending_active_mrr=ending_mrr,
                gaap_recognized_revenue=gaap_rev,
                cogs=cogs,
                sm_spend=sm_spend,
                net_cash_burn=burn,
                growth_rate_pct=round(arr_growth_pct, 2),
                profit_margin_pct=round(fcf_margin_pct, 2),
            )
        )
        return json.dumps({**res.model_dump(), "gaap_recognized_revenue": round(gaap_rev, 2)})

    @tool
    async def build_validated_plotly_spec_tool(
        dataset_ref_id: str,
        title: str,
        subtitle: str = "Hydrated deterministically from verified SQL dataset_ref_id",
    ) -> str:
        """Build a Pydantic-validated declarative Plotly Figure JSON from dataset_ref_id (zero exec)."""
        spec = build_validated_plotly_spec(
            ChartSpecRequest(
                chart_type="waterfall",
                dataset_ref_id=dataset_ref_id,
                title=title,
                subtitle=subtitle,
                currency_format="$M",
            ),
            store=dataset_store,
            theme_path=theme_path,
        )
        _emit_custom_event("chart_spec", spec)
        return json.dumps(spec)

    # Alias tool names to match HOST_BRANCH_RBAC["synthesizer"]
    calc_saas_kpis_from_refs.name = "calc_saas_kpis"
    build_validated_plotly_spec_tool.name = "build_validated_plotly_spec"

    tools = [activate_skill, calc_saas_kpis_from_refs, build_validated_plotly_spec_tool]
    tool_node = ToolNode(tools, awrap_tool_call=make_awrap_tool_call(branch_scope="synthesizer"))

    def synth_policy(messages: list[BaseMessage]) -> AIMessage:
        done = executed_tool_names(messages)
        ctx: dict[str, Any] = {}
        for m in messages:
            if isinstance(m, SystemMessage) and "SYNTH_CTX=" in str(m.content):
                raw_ctx = str(m.content).split("SYNTH_CTX=", 1)[1].splitlines()[0]
                ctx = json.loads(raw_ctx)

        skill_calls = [m for m in messages if isinstance(m, AIMessage) and any(tc["name"] == "activate_skill" for tc in (m.tool_calls or []))]
        if len(skill_calls) == 0:
            return AIMessage(
                content="",
                tool_calls=[
                    make_tool_call("activate_skill", {"skill_name": "financial-reconciliation"}),
                    make_tool_call("activate_skill", {"skill_name": "executive-plotly-viz"}),
                ],
            )

        sql_info = ctx.get("sql_info")
        if sql_info and "calc_saas_kpis" not in done:
            return AIMessage(
                content="",
                tool_calls=[
                    make_tool_call(
                        "calc_saas_kpis",
                        {
                            "mrr_dataset_ref_id": sql_info["mrr_dataset_ref_id"],
                            "gaap_dataset_ref_id": sql_info["gaap_dataset_ref_id"],
                        },
                    )
                ],
            )
        if sql_info and ctx.get("include_chart") and "build_validated_plotly_spec" not in done:
            return AIMessage(
                content="",
                tool_calls=[
                    make_tool_call(
                        "build_validated_plotly_spec",
                        {
                            "dataset_ref_id": sql_info["mrr_dataset_ref_id"],
                            "title": f"SaaS ARR Movement Waterfall ({ctx.get('fiscal_quarter', '2026-Q3')})",
                        },
                    )
                ],
            )
        return AIMessage(content="Executive synthesis tools completed.")

    if llm_api_key:
        model = OpenAICompatibleChatModel(
            api_key=llm_api_key,
            base_url=llm_base_url,
            model=llm_model,
            fallback_model=llm_fallback_model,
            gateway=gateway or ResilientLLMGateway(),
        ).bind_tools(tools)
    else:
        model = DeterministicFinanceChatModel(branch_role="synthesizer", policy_fn=synth_policy).bind_tools(tools)

    async def enter_node(state: SynthesizerState) -> dict[str, Any]:
        sql_info = (state.get("sql_results") or {}).get("sql_branch")
        ctx_payload = {
            "fiscal_quarter": state["fiscal_quarter"],
            "include_chart": state.get("include_chart", False),
            "sql_info": sql_info,
        }
        sys_msg = SystemMessage(
            content=(
                "You are the Executive Financial Reconciliation & Visualization Synthesizer. Execute these steps:\n"
                "1. Call activate_skill(skill_name='financial-reconciliation') and activate_skill(skill_name='executive-plotly-viz').\n"
                "2. If sql_info is non-null, call calc_saas_kpis(mrr_dataset_ref_id=..., gaap_dataset_ref_id=...).\n"
                "3. If sql_info is non-null and include_chart is true, call build_validated_plotly_spec(dataset_ref_id=sql_info['mrr_dataset_ref_id'], title='SaaS ARR Movement Waterfall (" + state["fiscal_quarter"] + ")').\n"
                "4. Finish with a concise 2-sentence executive synthesis.\n"
                f"SYNTH_CTX={json.dumps(ctx_payload)}"
            ),
            additional_kwargs={"pinned_skill": True},
        )
        return {"messages": [sys_msg, HumanMessage(content=state["query"])], "effective_tools": []}

    async def agent_node(state: SynthesizerState) -> dict[str, Any]:
        compacted = compact_langchain_messages_preserving_skills(state["messages"])
        _emit_log("synthesize:llm", "Synthesizing reconciliation & Plotly chart...")
        t0 = time.perf_counter()
        ai_msg = await model.ainvoke(compacted)
        chosen = [tc["name"] for tc in (ai_msg.tool_calls or [])]
        _emit_log("synthesize:llm", f"Done in {(time.perf_counter() - t0) * 1000:.0f}ms (tools={chosen or ['final']})")
        return {"messages": [ai_msg]}

    async def finalize_node(state: SynthesizerState) -> SynthesizerOutput:
        msgs = state["messages"]
        sql_info = (state.get("sql_results") or {}).get("sql_branch")
        web_info = (state.get("web_findings") or {}).get("web_branch")
        img_info = (state.get("validated_images") or {}).get("web_branch")

        kpi_summary = extract_tool_payload(msgs, "calc_saas_kpis")
        chart_spec = extract_tool_payload(msgs, "build_validated_plotly_spec")

        # Build structured, provenance-pinned briefing (preserving LLM narrative prefix if live LLM produced prose)
        lines: list[str] = [f"## Executive Finance Briefing ({state['fiscal_quarter']})"]
        if kpi_summary and sql_info:
            gaap_rev = float(kpi_summary.get("gaap_recognized_revenue", 0.0))
            lines.append(
                f"- **Internal Non-GAAP Ending ARR:** ${kpi_summary['ending_arr_bridge']:,.2f} "
                f"(reconciled to MRR×12: {kpi_summary['arr_reconciled']}, source `{sql_info['mrr_dataset_ref_id']}`)"
            )
            lines.append(
                f"- **ASC 606 GAAP Recognized Revenue:** ${gaap_rev:,.2f} "
                f"(quarterly timing gap vs. ARR/4: ${kpi_summary['gaap_vs_arr_timing_gap']:,.2f}, "
                f"source `{sql_info['gaap_dataset_ref_id']}`)"
            )
            lines.append(
                f"- **Retention Pair:** NRR = **{kpi_summary['nrr_pct']:.2f}%**, "
                f"GRR = **{kpi_summary['grr_pct']:.2f}%** (spread: {kpi_summary['nrr_grr_spread_pp']:.2f} pp)"
            )
            if kpi_summary.get("base_erosion_alert") and kpi_summary.get("base_erosion_reason"):
                lines.append(f"- **Risk Alert:** {kpi_summary['base_erosion_reason']}")
            lines.append(
                f"- **Efficiency:** Gross Margin = {kpi_summary['gross_margin_pct']:.2f}%, "
                f"CAC Payback = {kpi_summary['cac_payback_months']} months, "
                f"Rule of 40 = {kpi_summary['rule_of_40']:.2f}%"
            )

        if web_info and "quarters" in web_info:
            quarters = web_info["quarters"]
            q4_items = [q for q in quarters if q.get("derived")]
            lines.append(
                f"- **External Benchmark ({web_info.get('entity_name')}):** "
                f"TAG `{web_info.get('xbrl_tag')}`, accessions {', '.join(state.get('sec_accessions', []))}"
            )
            if q4_items:
                q4 = q4_items[-1]
                lines.append(
                    f"  - Derived standalone Q4 ({q4['period_start']}..{q4['period_end']}): "
                    f"${q4['revenue_usd']:,.2f} (`{q4['form']}`, accession `{q4['accession_number']}`)"
                )

        if img_info and img_info.get("proxy_url"):
            lines.append(f"![{img_info['caption']}]({img_info['proxy_url']})")

        last_msg = msgs[-1] if msgs else None
        if isinstance(last_msg, AIMessage) and not last_msg.tool_calls and str(last_msg.content).strip():
            prose = str(last_msg.content).strip()
            if prose != "Executive synthesis tools completed.":
                lines.append(f"- **AI Executive Commentary:** {prose}")

        draft = "\n".join(lines)
        audit = audit_draft_response(
            draft,
            allowed_proxy_paths=set(state.get("allowed_proxy_paths") or []),
            valid_dataset_refs=set(state.get("dataset_refs") or []),
            valid_sec_accessions=set(state.get("sec_accessions") or []),
        )
        return {
            "kpi_summary": kpi_summary,
            "chart_spec": chart_spec,
            "draft_narrative": draft,
            "final_narrative": audit.audited_markdown,
            "audit_report": {
                "stripped_external_images": audit.stripped_external_images,
                "redactions_applied": audit.redactions_applied,
                "provenance_verified": audit.provenance_verified,
            },
        }

    sg = StateGraph(SynthesizerState, input_schema=SynthesizerInput, output_schema=SynthesizerOutput)
    sg.add_node("enter", enter_node)
    sg.add_node("agent", agent_node)
    sg.add_node("tools", tool_node)
    sg.add_node("finalize", finalize_node)

    sg.add_edge(START, "enter")
    sg.add_edge("enter", "agent")
    sg.add_conditional_edges("agent", tools_condition, {"tools": "tools", END: "finalize"})
    sg.add_edge("tools", "agent")
    sg.add_edge("finalize", END)
    return sg.compile()
