"""
underwriting-agent — Phase 4 FastAPI application + Redis queue consumer.

The agent exposes:
  GET /health  — liveness probe
  GET /ready   — readiness (DB connectivity)
  POST /run    — direct invocation (Phase 3 path, kept for local dev / testing)
  GET /runs/{run_id} — run status (Phase 3 path)

Phase 4 primary path: the agent's lifespan starts a background asyncio task that
consumes WorkflowTask messages from the Redis task queue (BLPOP) and dispatches
the LangGraph workflow. The underwriting-api enqueues tasks after creating the
application and agent_run DB rows.
"""

import asyncio
from contextlib import asynccontextmanager
from typing import Any

import structlog
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from prometheus_client import make_asgi_app
from pydantic import BaseModel
from sqlalchemy import text

from underwriting_agent.config import get_settings
from underwriting_agent.db.session import make_engine
from underwriting_agent.queue.consumer import consume_queue
from underwriting_agent.runner import RunRequest, RunResult, run_workflow
from underwriting_shared.logging import configure_logging, get_logger
from underwriting_shared.models import ApplicantProfile, CoverageRequest

log = get_logger(__name__)

_settings = get_settings()
VERSION = _settings.service_version
ENVIRONMENT = _settings.environment

_db_engine = None
_consumer_task: asyncio.Task | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):  # type: ignore[no-untyped-def]
    global _db_engine, _consumer_task
    configure_logging("underwriting-agent", VERSION, ENVIRONMENT, _settings.log_level)
    log.info("service_startup", message=f"underwriting-agent v{VERSION} starting", phase="4")

    _db_engine = make_engine(_settings)

    # Verify DB connectivity
    try:
        async with _db_engine.begin() as conn:
            await conn.execute(text("SELECT 1"))
        log.info("db_connected")
    except Exception as exc:
        log.warning("db_connect_warning", error=str(exc)[:200])

    # Start Redis queue consumer as a background task
    _consumer_task = asyncio.create_task(
        consume_queue(_settings, _db_engine),
        name="queue_consumer",
    )
    log.info("queue_consumer_started")

    yield

    # Graceful shutdown: cancel consumer and wait for it to exit
    if _consumer_task and not _consumer_task.done():
        _consumer_task.cancel()
        try:
            await _consumer_task
        except asyncio.CancelledError:
            pass

    if _db_engine:
        await _db_engine.dispose()
    log.info("service_shutdown")


app = FastAPI(
    title="Underwriting Agent",
    description="LangGraph workflow worker — Phase 6 (queue consumer + metrics)",
    version=VERSION,
    lifespan=lifespan,
    docs_url="/docs" if ENVIRONMENT == "local" else None,
)

app.mount("/metrics", make_asgi_app())


def _extract_user(x_dev_user: str | None, x_dev_role: str | None) -> tuple[str, str]:
    if ENVIRONMENT == "local" and x_dev_user:
        return x_dev_user, x_dev_role or _settings.model_config.get("dev_user_role", "underwriter")
    return "anonymous", "underwriter"


@app.get("/health", tags=["ops"])
async def health() -> JSONResponse:
    return JSONResponse({
        "status": "ok",
        "service": "underwriting-agent",
        "version": VERSION,
        "environment": ENVIRONMENT,
        "phase": "6",
        "consumer_running": _consumer_task is not None and not _consumer_task.done(),
    })


@app.get("/ready", tags=["ops"])
async def ready() -> JSONResponse:
    if _db_engine is None:
        return JSONResponse({"status": "not_ready", "reason": "db_engine_not_initialized"}, status_code=503)
    try:
        async with _db_engine.begin() as conn:
            await conn.execute(text("SELECT 1"))
        return JSONResponse({
            "status": "ready",
            "consumer_running": _consumer_task is not None and not _consumer_task.done(),
        })
    except Exception as exc:
        return JSONResponse({"status": "not_ready", "reason": str(exc)[:100]}, status_code=503)


# ── Direct invocation endpoint (Phase 3 path, kept for local dev) ─────────────

class RunApplicationRequest(BaseModel):
    applicant: ApplicantProfile
    coverage_request: CoverageRequest
    submitted_documents: list[str] = []


@app.post("/run", status_code=202, tags=["direct"])
async def run_application(
    body: RunApplicationRequest,
    x_dev_user: str | None = Header(default=None),
    x_dev_role: str | None = Header(default=None),
    x_trace_id: str | None = Header(default=None),
) -> dict[str, Any]:
    if _db_engine is None:
        raise HTTPException(status_code=503, detail="Service not ready")

    user_id, user_role = _extract_user(x_dev_user, x_dev_role)

    run_req = RunRequest(
        applicant=body.applicant,
        coverage_request=body.coverage_request,
        submitted_documents=body.submitted_documents,
        requesting_user_id=user_id,
        requesting_user_role=user_role,
        trace_id=x_trace_id or "",
    )

    result: RunResult = await run_workflow(
        req=run_req,
        settings=_settings,
        db_engine=_db_engine,
    )

    return {
        "run_id": result.run_id,
        "application_id": result.application_id,
        "status": result.status,
        "recommendation": result.recommendation,
        "confidence_score": result.confidence_score,
        "composite_risk_score": result.composite_risk_score,
        "reasoning_narrative": result.reasoning_narrative,
        "suggested_conditions": result.suggested_conditions,
        "human_review_required": result.human_review_required,
        "human_review_reason": result.human_review_reason,
        "failure_reason": result.failure_reason or None,
        "errors": result.errors,
    }


@app.get("/runs/{run_id}", tags=["direct"])
async def get_run(run_id: str) -> dict[str, Any]:
    if _db_engine is None:
        raise HTTPException(status_code=503, detail="Service not ready")

    async with _db_engine.begin() as conn:
        row = await conn.execute(
            text("""
                SELECT
                    ar.run_id::text,
                    ar.application_id::text,
                    ar.status AS run_status,
                    ar.current_node,
                    ar.started_at,
                    ar.completed_at,
                    ua.status AS assessment_status,
                    ua.recommendation,
                    ua.confidence_score,
                    ua.composite_risk_score,
                    ua.human_review_required,
                    ua.human_review_reason,
                    ua.failure_node,
                    ua.failure_reason
                FROM agent_runs ar
                LEFT JOIN underwriting_assessments ua ON ua.run_id = ar.run_id
                WHERE ar.run_id = CAST(:run_id AS uuid)
            """),
            {"run_id": run_id},
        )
        data = row.fetchone()

    if data is None:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")

    m = dict(data._mapping)
    return {
        "run_id": m["run_id"],
        "application_id": m["application_id"],
        "run_status": m["run_status"],
        "current_node": m["current_node"],
        "started_at": m["started_at"].isoformat() if m["started_at"] else None,
        "completed_at": m["completed_at"].isoformat() if m["completed_at"] else None,
        "assessment_status": m["assessment_status"],
        "recommendation": m["recommendation"],
        "confidence_score": float(m["confidence_score"]) if m["confidence_score"] is not None else None,
        "composite_risk_score": float(m["composite_risk_score"]) if m["composite_risk_score"] is not None else None,
        "human_review_required": m["human_review_required"],
        "human_review_reason": m["human_review_reason"],
        "failure_node": m["failure_node"],
        "failure_reason": m["failure_reason"],
    }
