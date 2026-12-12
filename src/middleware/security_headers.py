"""Production HTTP security headers, request correlation ID, and sliding-window rate limiter."""

from __future__ import annotations

import time
import uuid
from collections import defaultdict, deque
from typing import Callable

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware


class SlidingWindowRateLimiter:
    """Per-client sliding-window rate limiter for API endpoints."""

    def __init__(self, max_requests: int = 60, window_seconds: int = 60) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, client_key: str) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        q = self._hits[client_key]
        while q and q[0] < cutoff:
            q.popleft()
        if len(q) >= self.max_requests:
            retry_after = max(1, int(self.window_seconds - (now - q[0])))
            return False, retry_after
        q.append(now)
        return True, 0


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Attach strict HTTP security headers, request IDs, and rate-limit protection."""

    def __init__(self, app, *, rate_limiter: SlidingWindowRateLimiter | None = None) -> None:
        super().__init__(app)
        self.rate_limiter = rate_limiter or SlidingWindowRateLimiter()

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        client_ip = request.client.host if request.client else "unknown"

        if request.url.path.startswith("/api/v1/analyze"):
            allowed, retry_after = self.rate_limiter.allow(client_ip)
            if not allowed:
                return Response(
                    content='{"detail":"Rate limit exceeded. Retry later."}',
                    status_code=429,
                    media_type="application/json",
                    headers={"Retry-After": str(retry_after), "X-Request-ID": request_id},
                )

        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if request.url.path.startswith("/api/v1/analyze") or request.url.path.startswith("/api/v1/audit"):
            response.headers["Cache-Control"] = "no-store"
        return response
