"""Structured SSE custom-event and live-log helpers for LangGraph streaming."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Literal

from langgraph.config import get_stream_writer

LogLevel = Literal["info", "success", "warn", "error", "security"]

logger = logging.getLogger("finops.trace")

_SECRET_EXACT_KEYS = frozenset({"key", "token", "secret", "password", "passwd", "authorization"})
_SECRET_SUBSTRINGS = (
    "api_key",
    "secret_key",
    "private_key",
    "access_token",
    "refresh_token",
    "auth_token",
    "bearer_token",
    "client_secret",
    "password",
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _is_secret_key(key: str) -> bool:
    k = key.lower().strip()
    return k in _SECRET_EXACT_KEYS or any(sub in k for sub in _SECRET_SUBSTRINGS)


def redact_secrets(value: Any) -> Any:
    """Recursively redact secret fields without truncating strings, lists, or dicts."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (list, tuple)):
        return [redact_secrets(v) for v in value]
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            out[key_str] = "[REDACTED]" if _is_secret_key(key_str) else redact_secrets(v)
        return out
    return str(value)


def sanitize_preview(value: Any, *, max_str: int = 180, max_items: int = 8) -> Any:
    """Bounded preview helper retained for compact server-side logging if needed."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value if len(value) <= max_str else f"{value[:max_str]}…"
    if isinstance(value, (list, tuple)):
        items = [sanitize_preview(v, max_str=max_str, max_items=max_items) for v in value[:max_items]]
        if len(value) > max_items:
            items.append(f"…+{len(value) - max_items} more")
        return items
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for idx, (k, v) in enumerate(value.items()):
            if idx >= max_items:
                out["_truncated"] = f"+{len(value) - max_items} keys"
                break
            key_str = str(k)
            out[key_str] = "[REDACTED]" if _is_secret_key(key_str) else sanitize_preview(v, max_str=max_str, max_items=max_items)
        return out
    return str(value)[:max_str]


def emit_custom_event(event_type: str, payload: dict[str, Any]) -> None:
    """Emit a timestamped LangGraph custom stream chunk with full untruncated data."""
    enriched = {"ts": utc_now_iso(), **redact_secrets(payload)}
    try:
        writer = get_stream_writer()
        writer({"event": event_type, "data": enriched})
    except Exception:
        pass


def emit_trace_log(
    stage: str,
    message: str,
    *,
    level: LogLevel = "info",
    duration_ms: float | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Write both to server logs and the frontend Live Logs SSE channel without truncating details."""
    log_fn = logger.warning if level in ("warn", "security") else logger.error if level == "error" else logger.info
    suffix = f" ({duration_ms:.1f}ms)" if duration_ms is not None else ""
    log_fn("[%s] %s%s", stage, message, suffix)

    payload: dict[str, Any] = {
        "stage": stage,
        "level": level,
        "message": message,
    }
    if duration_ms is not None:
        payload["duration_ms"] = round(duration_ms, 1)
    if details is not None:
        payload["details"] = redact_secrets(details)
    emit_custom_event("trace_log", payload)