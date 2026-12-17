"""Resilient LLM Gateway with CLOSED/OPEN/HALF_OPEN circuit breaker, retries, and model failover."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Literal

import httpx


CircuitState = Literal["CLOSED", "OPEN", "HALF_OPEN"]
RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504, 529})


class CircuitBreakerOpenError(RuntimeError):
    """Raised immediately (0 ms fast-fail) when the upstream circuit is OPEN."""


@dataclass
class CircuitBreaker:
    """Thread/async-safe circuit breaker guarding upstream LLM/provider calls."""

    failure_threshold: int = 5
    recovery_timeout_seconds: float = 60.0
    _state: CircuitState = "CLOSED"
    _consecutive_failures: int = 0
    _opened_at: float = 0.0
    _clock: Callable[[], float] = field(default=time.monotonic)

    @property
    def state(self) -> CircuitState:
        if self._state == "OPEN" and (self._clock() - self._opened_at) >= self.recovery_timeout_seconds:
            self._state = "HALF_OPEN"
        return self._state

    def before_call(self) -> None:
        if self.state == "OPEN":
            raise CircuitBreakerOpenError(
                f"Circuit breaker OPEN after {self._consecutive_failures} consecutive failures"
            )

    def record_success(self) -> None:
        self._consecutive_failures = 0
        self._state = "CLOSED"

    def record_failure(self) -> None:
        self._consecutive_failures += 1
        if self._state == "HALF_OPEN" or self._consecutive_failures >= self.failure_threshold:
            self._state = "OPEN"
            self._opened_at = self._clock()


@dataclass
class GatewayMetrics:
    requests_total: int = 0
    retries_total: int = 0
    failovers_total: int = 0
    fast_fails_total: int = 0
    deterministic_fallbacks_total: int = 0
    last_failover_reason: str | None = None

    def snapshot(self, breaker: CircuitBreaker) -> dict[str, Any]:
        return {
            "circuit_state": breaker.state,
            "consecutive_failures": breaker._consecutive_failures,
            "requests_total": self.requests_total,
            "retries_total": self.retries_total,
            "failovers_total": self.failovers_total,
            "fast_fails_total": self.fast_fails_total,
            "deterministic_fallbacks_total": self.deterministic_fallbacks_total,
            "last_failover_reason": self.last_failover_reason,
        }


def _parse_fallback_models(primary_model: str, fallback_model: str | None) -> list[str]:
    if not fallback_model:
        return []
    seen: set[str] = {primary_model}
    candidates: list[str] = []
    for raw in fallback_model.split(","):
        candidate = raw.strip()
        if candidate and candidate not in seen:
            seen.add(candidate)
            candidates.append(candidate)
    return candidates


def is_retryable_gateway_error(exc: Exception) -> bool:
    if isinstance(exc, (CircuitBreakerOpenError, httpx.TimeoutException, httpx.TransportError)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in RETRYABLE_STATUS_CODES
    return False


class ResilientLLMGateway:
    """Executes primary->fallback LLM calls with exponential backoff and circuit breaking."""

    def __init__(
        self,
        *,
        failure_threshold: int = 5,
        recovery_timeout_seconds: float = 60.0,
        max_retries: int = 2,
        base_backoff_seconds: float = 0.25,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.breaker = CircuitBreaker(
            failure_threshold=failure_threshold,
            recovery_timeout_seconds=recovery_timeout_seconds,
            _clock=clock,
        )
        self.max_retries = max_retries
        self.base_backoff_seconds = base_backoff_seconds
        self.metrics = GatewayMetrics()

    async def call_with_resilience(
        self,
        *,
        primary_model: str,
        fallback_model: str | None,
        invoker: Callable[[str], Awaitable[Any]],
    ) -> Any:
        self.metrics.requests_total += 1
        fallbacks = _parse_fallback_models(primary_model, fallback_model)
        last_exc: Exception | None = None

        try:
            self.breaker.before_call()
        except CircuitBreakerOpenError as open_exc:
            self.metrics.fast_fails_total += 1
            if not fallbacks:
                raise
            self.metrics.failovers_total += 1
            self.metrics.last_failover_reason = "circuit_open_fast_fail"
            last_exc = open_exc
            for candidate in fallbacks:
                try:
                    return await invoker(candidate)
                except Exception as exc:
                    if not is_retryable_gateway_error(exc):
                        raise
                    last_exc = exc
            raise last_exc

        for attempt in range(self.max_retries + 1):
            try:
                result = await invoker(primary_model)
                self.breaker.record_success()
                return result
            except httpx.HTTPStatusError as exc:
                last_exc = exc
                if exc.response.status_code not in RETRYABLE_STATUS_CODES:
                    self.breaker.record_failure()
                    raise
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc

            self.breaker.record_failure()
            if attempt < self.max_retries:
                self.metrics.retries_total += 1
                await asyncio.sleep(self.base_backoff_seconds * (2**attempt))

        if fallbacks:
            self.metrics.failovers_total += 1
            self.metrics.last_failover_reason = type(last_exc).__name__ if last_exc else "primary_exhausted"
            for candidate in fallbacks:
                try:
                    return await invoker(candidate)
                except Exception as exc:
                    if not is_retryable_gateway_error(exc):
                        raise
                    last_exc = exc

        if last_exc is not None:
            raise last_exc
        raise RuntimeError("LLM gateway failed without exception details")

    def call_with_resilience_sync(
        self,
        *,
        primary_model: str,
        fallback_model: str | None,
        invoker: Callable[[str], Any],
    ) -> Any:
        """Synchronous counterpart to call_with_resilience for deprecated sync chat invocation."""
        self.metrics.requests_total += 1
        fallbacks = _parse_fallback_models(primary_model, fallback_model)
        last_exc: Exception | None = None

        try:
            self.breaker.before_call()
        except CircuitBreakerOpenError as open_exc:
            self.metrics.fast_fails_total += 1
            if not fallbacks:
                raise
            self.metrics.failovers_total += 1
            self.metrics.last_failover_reason = "circuit_open_fast_fail"
            last_exc = open_exc
            for candidate in fallbacks:
                try:
                    return invoker(candidate)
                except Exception as exc:
                    if not is_retryable_gateway_error(exc):
                        raise
                    last_exc = exc
            raise last_exc

        for attempt in range(self.max_retries + 1):
            try:
                result = invoker(primary_model)
                self.breaker.record_success()
                return result
            except httpx.HTTPStatusError as exc:
                last_exc = exc
                if exc.response.status_code not in RETRYABLE_STATUS_CODES:
                    self.breaker.record_failure()
                    raise
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc

            self.breaker.record_failure()
            if attempt < self.max_retries:
                self.metrics.retries_total += 1
                time.sleep(self.base_backoff_seconds * (2**attempt))

        if fallbacks:
            self.metrics.failovers_total += 1
            self.metrics.last_failover_reason = type(last_exc).__name__ if last_exc else "primary_exhausted"
            for candidate in fallbacks:
                try:
                    return invoker(candidate)
                except Exception as exc:
                    if not is_retryable_gateway_error(exc):
                        raise
                    last_exc = exc

        if last_exc is not None:
            raise last_exc
        raise RuntimeError("LLM gateway failed without exception details")
