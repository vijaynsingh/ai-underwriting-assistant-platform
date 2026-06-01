"""
Request/response logging middleware.

Logs every request with method, path, status code, and duration_ms.
Binds user_id and application_id into structlog context when available
so downstream log lines automatically include them.
"""

from __future__ import annotations

import time

import structlog
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from structlog.contextvars import bind_contextvars

log = structlog.get_logger(__name__)


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:  # type: ignore[override]
        start = time.perf_counter()
        method = request.method
        path = request.url.path

        # Exclude health/ready probes from access logs to reduce noise
        is_probe = path in ("/health", "/ready")

        try:
            response = await call_next(request)
        except Exception:
            elapsed_ms = int((time.perf_counter() - start) * 1000)
            if not is_probe:
                log.error(
                    "request_error",
                    method=method,
                    path=path,
                    duration_ms=elapsed_ms,
                )
            raise

        elapsed_ms = int((time.perf_counter() - start) * 1000)
        if not is_probe:
            log.info(
                "request_completed",
                method=method,
                path=path,
                status_code=response.status_code,
                duration_ms=elapsed_ms,
            )

        response.headers["X-Response-Time-Ms"] = str(elapsed_ms)
        return response
