"""
Prometheus HTTP metrics middleware for underwriting-api.

Records per-request latency and counts by method, path (normalized),
and HTTP status code. Skips /health, /ready, and /metrics to keep
cardinality low and avoid polluting dashboards with probe noise.

Path normalization collapses UUIDs in URL segments so Prometheus does
not create a separate time-series per application_id:
  /v1/applications/abc-123 → /v1/applications/{id}
  /v1/runs/xyz-456          → /v1/runs/{id}
"""

from __future__ import annotations

import re
import time

from prometheus_client import Counter, Histogram
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from underwriting_shared.metrics import DURATION_BUCKETS

_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)

_SKIPPED_PATHS = {"/health", "/ready", "/metrics"}

http_requests_total = Counter(
    "underwriting_api_http_requests_total",
    "Total HTTP requests to the underwriting API",
    ["method", "path", "status_code"],
)

http_request_duration = Histogram(
    "underwriting_api_http_request_duration_seconds",
    "HTTP request latency for the underwriting API",
    ["method", "path"],
    buckets=DURATION_BUCKETS,
)


def _normalize_path(path: str) -> str:
    return _UUID_RE.sub("{id}", path)


class PrometheusMetricsMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:  # type: ignore[override]
        path = request.url.path
        if path in _SKIPPED_PATHS:
            return await call_next(request)

        method = request.method
        normalized = _normalize_path(path)
        start = time.perf_counter()

        try:
            response = await call_next(request)
            status = str(response.status_code)
        except Exception:
            http_requests_total.labels(method=method, path=normalized, status_code="500").inc()
            http_request_duration.labels(method=method, path=normalized).observe(
                time.perf_counter() - start
            )
            raise

        elapsed = time.perf_counter() - start
        http_requests_total.labels(method=method, path=normalized, status_code=status).inc()
        http_request_duration.labels(method=method, path=normalized).observe(elapsed)
        return response
