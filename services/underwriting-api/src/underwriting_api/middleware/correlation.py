"""
Correlation ID middleware.

Assigns a UUID4 correlation_id to every request. The ID is:
  1. Read from the incoming X-Correlation-ID header (if the caller provides one)
  2. Generated fresh if the header is absent
  3. Stored in a contextvars.ContextVar so any code in the request lifetime can read it
  4. Bound into structlog context vars so every log line emitted during the request
     includes correlation_id automatically
  5. Written to the X-Correlation-ID response header so callers can reference it

This is distinct from trace_id (which comes from the ALB/load balancer via X-Trace-ID
and represents the distributed trace). correlation_id is the per-request identifier
within the underwriting-api service.
"""

from __future__ import annotations

import uuid
from contextvars import ContextVar

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from structlog.contextvars import bind_contextvars, clear_contextvars

_correlation_id_var: ContextVar[str] = ContextVar("correlation_id", default="")


def get_correlation_id() -> str:
    """Returns the current request's correlation_id (empty string outside request scope)."""
    return _correlation_id_var.get()


class CorrelationMiddleware(BaseHTTPMiddleware):
    """Assigns + propagates correlation_id for every request."""

    async def dispatch(self, request: Request, call_next) -> Response:  # type: ignore[override]
        correlation_id = request.headers.get("X-Correlation-ID") or str(uuid.uuid4())
        trace_id = request.headers.get("X-Trace-ID", "")

        token = _correlation_id_var.set(correlation_id)

        # Bind into structlog context so all log lines in this request include these fields
        clear_contextvars()
        bind_contextvars(
            trace_id=trace_id or None,
            correlation_id=correlation_id,
        )

        try:
            response = await call_next(request)
        finally:
            _correlation_id_var.reset(token)
            clear_contextvars()

        response.headers["X-Correlation-ID"] = correlation_id
        if trace_id:
            response.headers["X-Trace-ID"] = trace_id
        return response
