"""LangChain BaseChatModel adapters: OpenAI-compatible HTTP client and zero-key deterministic policy."""

from __future__ import annotations

import json
import uuid
from typing import Any, Callable, Sequence

import httpx
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import Field

from src.orchestrator.llm_gateway import ResilientLLMGateway, is_retryable_gateway_error
from src.orchestrator.trace_events import emit_trace_log


class DeterministicFinanceChatModel(BaseChatModel):
    """Offline-capable BaseChatModel driving multi-step LangGraph ToolNode trajectories."""

    branch_role: str
    policy_fn: Callable[[list[BaseMessage]], AIMessage] = Field(exclude=True)
    bound_tool_names: list[str] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return f"deterministic-finance-{self.branch_role}"

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> Runnable[Any, BaseMessage]:
        names = [t.name if isinstance(t, BaseTool) else getattr(t, "__name__", str(t)) for t in tools]
        return DeterministicFinanceChatModel(
            branch_role=self.branch_role,
            policy_fn=self.policy_fn,
            bound_tool_names=names,
        )

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        ai_msg = self.policy_fn(messages)
        return ChatResult(generations=[ChatGeneration(message=ai_msg)])


def _to_openai_messages(messages: list[BaseMessage]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for msg in messages:
        if isinstance(msg, SystemMessage):
            out.append({"role": "system", "content": str(msg.content)})
        elif isinstance(msg, HumanMessage):
            out.append({"role": "user", "content": str(msg.content)})
        elif isinstance(msg, AIMessage):
            item: dict[str, Any] = {"role": "assistant", "content": str(msg.content) or ""}
            raw_tc_map: dict[str, dict[str, Any]] = (msg.additional_kwargs or {}).get("raw_tool_calls_by_id") or {}
            if msg.tool_calls:
                serialized_calls = []
                for tc in msg.tool_calls:
                    tc_obj: dict[str, Any] = {
                        "id": tc["id"],
                        "type": "function",
                        "function": {
                            "name": tc["name"],
                            "arguments": json.dumps(tc["args"]),
                        },
                    }
                    raw_tc = raw_tc_map.get(tc["id"])
                    if raw_tc and "extra_content" in raw_tc:
                        tc_obj["extra_content"] = raw_tc["extra_content"]
                    serialized_calls.append(tc_obj)
                item["tool_calls"] = serialized_calls
            out.append(item)
        elif isinstance(msg, ToolMessage):
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": msg.tool_call_id,
                    "content": str(msg.content),
                }
            )
    return out


def _parse_openai_response(data: dict[str, Any]) -> ChatResult:
    choice = data["choices"][0]["message"]
    content = choice.get("content") or ""
    raw_calls = choice.get("tool_calls") or []
    parsed_calls = []
    raw_by_id: dict[str, dict[str, Any]] = {}
    for tc in raw_calls:
        fn = tc.get("function") or {}
        args_raw = fn.get("arguments") or "{}"
        try:
            args = json.loads(args_raw) if isinstance(args_raw, str) else dict(args_raw)
        except json.JSONDecodeError:
            args = {}
        call_id = tc.get("id") or f"call_{uuid.uuid4().hex[:10]}"
        parsed_calls.append(
            {
                "id": call_id,
                "name": fn.get("name", ""),
                "args": args,
                "type": "tool_call",
            }
        )
        if "extra_content" in tc:
            raw_by_id[call_id] = {"extra_content": tc["extra_content"]}
    extra_kwargs = {"raw_tool_calls_by_id": raw_by_id} if raw_by_id else {}
    return ChatResult(
        generations=[
            ChatGeneration(
                message=AIMessage(content=content, tool_calls=parsed_calls, additional_kwargs=extra_kwargs)
            )
        ]
    )


class OpenAICompatibleChatModel(BaseChatModel):
    """Production OpenAI/LiteLLM/OpenRouter-compatible BaseChatModel with circuit-breaker gateway."""

    api_key: str
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4o-mini"
    fallback_model: str | None = None
    temperature: float = 0.0
    timeout_seconds: float = 30.0
    gateway: ResilientLLMGateway = Field(default_factory=ResilientLLMGateway, exclude=True)
    branch_role: str = "llm_agent"
    fallback_policy_fn: Callable[[list[BaseMessage]], AIMessage] | None = Field(default=None, exclude=True)
    bound_tools_schema: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return f"openai-compatible-{self.model}"

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> Runnable[Any, BaseMessage]:
        schemas = [convert_to_openai_tool(t) for t in tools]
        return OpenAICompatibleChatModel(
            api_key=self.api_key,
            base_url=self.base_url,
            model=self.model,
            fallback_model=self.fallback_model,
            temperature=self.temperature,
            timeout_seconds=self.timeout_seconds,
            gateway=self.gateway,
            branch_role=self.branch_role,
            fallback_policy_fn=self.fallback_policy_fn,
            bound_tools_schema=schemas,
        )

    def _build_payload(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None,
        *,
        model_override: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model_override or self.model,
            "temperature": self.temperature,
            "messages": _to_openai_messages(messages),
        }
        if self.bound_tools_schema:
            payload["tools"] = self.bound_tools_schema
            payload["tool_choice"] = "auto"
        if stop:
            payload["stop"] = stop
        return payload

    def _degrade_to_deterministic(self, messages: list[BaseMessage], exc: Exception) -> ChatResult:
        """Execute deterministic policy fallback when all live LLM models experience transient failures."""
        assert self.fallback_policy_fn is not None
        status_code = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
        self.gateway.metrics.deterministic_fallbacks_total += 1
        self.gateway.metrics.last_failover_reason = (
            f"http_{status_code}_deterministic" if status_code else f"{type(exc).__name__}_deterministic"
        )
        emit_trace_log(
            "llm_gateway",
            (
                f"[{self.branch_role}] Upstream LLM unavailable ({status_code or type(exc).__name__}); "
                "degraded cleanly to deterministic policy engine."
            ),
            level="warn",
            details={
                "branch": self.branch_role,
                "primary_model": self.model,
                "fallback_model": self.fallback_model,
                "status_code": status_code,
                "error_type": type(exc).__name__,
            },
        )
        return ChatResult(generations=[ChatGeneration(message=self.fallback_policy_fn(messages))])

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        url = f"{self.base_url.rstrip('/')}/chat/completions"
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

        def _invoke(selected_model: str) -> ChatResult:
            with httpx.Client(timeout=self.timeout_seconds) as client:
                resp = client.post(
                    url,
                    headers=headers,
                    json=self._build_payload(messages, stop, model_override=selected_model),
                )
                resp.raise_for_status()
                return _parse_openai_response(resp.json())

        try:
            return self.gateway.call_with_resilience_sync(
                primary_model=self.model,
                fallback_model=self.fallback_model,
                invoker=_invoke,
            )
        except Exception as exc:
            if self.fallback_policy_fn is not None and is_retryable_gateway_error(exc):
                return self._degrade_to_deterministic(messages, exc)
            raise

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        url = f"{self.base_url.rstrip('/')}/chat/completions"
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

        async def _invoke(selected_model: str) -> ChatResult:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                resp = await client.post(
                    url,
                    headers=headers,
                    json=self._build_payload(messages, stop, model_override=selected_model),
                )
                resp.raise_for_status()
                return _parse_openai_response(resp.json())

        try:
            return await self.gateway.call_with_resilience(
                primary_model=self.model,
                fallback_model=self.fallback_model,
                invoker=_invoke,
            )
        except Exception as exc:
            if self.fallback_policy_fn is not None and is_retryable_gateway_error(exc):
                return self._degrade_to_deterministic(messages, exc)
            raise


def make_tool_call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {"name": name, "args": args, "id": f"call_{uuid.uuid4().hex[:10]}", "type": "tool_call"}


def executed_tool_names(messages: list[BaseMessage]) -> list[str]:
    return [m.name for m in messages if isinstance(m, ToolMessage) and m.name]


def extract_tool_payload(messages: list[BaseMessage], tool_name: str, index: int = 0) -> dict[str, Any] | None:
    matches = [m for m in messages if isinstance(m, ToolMessage) and m.name == tool_name and m.status != "error"]
    if index >= len(matches):
        return None
    raw = matches[index].content
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {"text": raw}
    return None

def extract_all_tool_payloads(messages: list[BaseMessage], tool_name: str) -> list[dict[str, Any]]:
    """Return all successful JSON payloads produced by a given tool in chronological order."""
    out: list[dict[str, Any]] = []
    for m in messages:
        if isinstance(m, ToolMessage) and m.name == tool_name and m.status != "error":
            raw = m.content
            if isinstance(raw, str):
                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, dict):
                        out.append(parsed)
                except json.JSONDecodeError:
                    pass
    return out