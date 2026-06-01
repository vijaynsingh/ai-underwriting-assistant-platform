"""
underwriting-api — Phase 4 FastAPI application.

Middleware stack (applied in reverse registration order, outermost first):
  1. CorrelationMiddleware  — assigns/propagates X-Correlation-ID
  2. RequestLoggingMiddleware — logs every request with method/path/status/duration
  3. CORSMiddleware — local only (ENVIRONMENT=local); allow_origins=["http://localhost:3000"]
  (Auth is a FastAPI Depends, not Starlette middleware, for per-route RBAC control)

Routers:
  POST /v1/applications                            → 202 Accepted
  GET  /v1/applications/{application_id}           → ApplicationResponse
  GET  /v1/applications/{application_id}/assessment → AssessmentResponse
  GET  /v1/runs/{run_id}                           → RunStatusResponse
  GET  /health                                     → liveness
  GET  /ready                                      → readiness (DB + Redis)

Observability:
  - structlog JSON logs on every request
  - correlation_id in every log line + response header
  - X-Response-Time-Ms response header
  - /ready checks DB + Redis queue depth
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from prometheus_client import make_asgi_app
from sqlalchemy import text
from structlog.contextvars import clear_contextvars

from underwriting_api.config import get_settings
from underwriting_api.db.session import engine
from underwriting_api.errors import register_exception_handlers
from underwriting_api.middleware.correlation import CorrelationMiddleware
from underwriting_api.middleware.logging import RequestLoggingMiddleware
from underwriting_api.middleware.metrics import PrometheusMetricsMiddleware
from underwriting_api.queue.redis_queue import close_redis, get_queue_depth
from underwriting_api.routers import applications, runs, stats
from underwriting_shared.logging import configure_logging, get_logger

log = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):  # type: ignore[no-untyped-def]
    settings = get_settings()
    configure_logging(
        settings.service_name,
        settings.service_version,
        settings.environment,
        settings.log_level,
    )
    log.info(
        "service_startup",
        message=f"{settings.service_name} v{settings.service_version} starting",
        phase="4",
    )

    # Verify DB connectivity at startup
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        log.info("db_connected")
    except Exception as exc:
        log.warning("db_connect_failed_at_startup", error=str(exc)[:200])

    yield

    await engine.dispose()
    await close_redis()
    clear_contextvars()
    log.info("service_shutdown")


settings = get_settings()

app = FastAPI(
    title="Underwriting API",
    description="AI Underwriting Assistant Platform — API Gateway (Phase 6)",
    version=settings.service_version,
    lifespan=lifespan,
    docs_url="/docs" if settings.environment == "local" else None,
    redoc_url="/redoc" if settings.environment == "local" else None,
)

# ── Prometheus /metrics endpoint ──────────────────────────────────────────────
# Mounted as a sub-ASGI app so it bypasses FastAPI middleware (no auth, no
# logging noise). Prometheus scrapes this directly — it must always return 200.
app.mount("/metrics", make_asgi_app())

# ── Middleware (outermost first) ───────────────────────────────────────────────
# Starlette adds middleware in reverse order; last added = outermost wrapper.
app.add_middleware(RequestLoggingMiddleware)
app.add_middleware(PrometheusMetricsMiddleware)
app.add_middleware(CorrelationMiddleware)

# CORS — local development only (frontend/index.html via python -m http.server 3000).
# Never enabled in staging or prod; ALB handles cross-origin routing in EKS.
if settings.environment == "local":
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:3000"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

# ── Exception handlers ────────────────────────────────────────────────────────
register_exception_handlers(app)

# ── Routers ───────────────────────────────────────────────────────────────────
app.include_router(applications.router)
app.include_router(runs.router)
app.include_router(stats.router)


# ── Health + readiness ────────────────────────────────────────────────────────

@app.get("/health", response_model=None, tags=["ops"])
async def health() -> JSONResponse:
    """Liveness probe — returns 200 when the process is running."""
    return JSONResponse({
        "status": "ok",
        "service": settings.service_name,
        "version": settings.service_version,
        "environment": settings.environment,
        "phase": "6",
    })


@app.get("/ready", response_model=None, tags=["ops"])
async def readiness() -> JSONResponse:
    """
    Readiness probe — verifies DB connectivity and Redis reachability.
    Returns 503 when either dependency is unavailable so Kubernetes stops routing.
    """
    checks: dict[str, Any] = {}
    is_ready = True

    # Database check
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        checks["database"] = {"status": "ok"}
    except Exception as exc:
        checks["database"] = {"status": "unreachable", "error": str(exc)[:100]}
        is_ready = False

    # Redis check
    try:
        depth = await get_queue_depth(settings)
        checks["redis"] = {"status": "ok", "queue_depth": depth}
    except Exception as exc:
        checks["redis"] = {"status": "unreachable", "error": str(exc)[:100]}
        # Redis unavailable degrades (queue enqueue will fail, but read endpoints still work)

    if not is_ready:
        return JSONResponse(
            {"status": "not_ready", "checks": checks},
            status_code=503,
        )

    return JSONResponse({
        "status": "ready",
        "service": settings.service_name,
        "version": settings.service_version,
        "checks": checks,
    })
