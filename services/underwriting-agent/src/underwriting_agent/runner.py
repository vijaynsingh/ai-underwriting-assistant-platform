"""
runner.py — workflow entry point and DB persistence wrapper.

Responsibilities:
  1. Create underwriting_applications row (or find existing by applicant_id + lob)
  2. Create agent_runs row (status=processing)
  3. Build initial UnderwritingState and compile the graph
  4. Execute the graph via astream_events or ainvoke
  5. Update agent_runs status on completion/failure
  6. Return the final state for the API response

The graph is compiled fresh per run in Phase 3 (MemorySaver checkpointer, in-memory).
Redis-backed checkpointing and graph persistence across API calls is deferred to Phase 6.

LangSmith tracing: LANGCHAIN_TRACING_V2=true enables automatic tracing via env var.
RunnableConfig metadata adds application_id, run_id, and lob tags to every trace.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

import structlog
from langgraph.checkpoint.memory import MemorySaver
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from underwriting_agent.config import AgentSettings
from underwriting_shared.metrics_registry import (
    assessment_latency,
    assessments_total,
    human_review_total,
    workflow_failures_total,
)
from underwriting_agent.graph import build_graph
from underwriting_agent.tools.fraud_detection import FinancialReviewClient
from underwriting_agent.tools.ofac import OFACClient
from underwriting_agent.tools.policy_history import LifePolicyHistoryClient
from underwriting_agent.tools.retrieval_client import RetrievalClient
from underwriting_agent.tools.risk_profile import HealthProfileClient, MIBClient, RxCheckClient
from underwriting_agent.tools.rules_validation import RulesValidationClient
from underwriting_shared.models import ApplicantProfile, CoverageRequest
from underwriting_shared.state import UnderwritingState, create_initial_state

log = structlog.get_logger(__name__)


class RunRequest(BaseModel):
    applicant: ApplicantProfile
    coverage_request: CoverageRequest
    submitted_documents: list[str] = []
    requesting_user_id: str
    requesting_user_role: str
    trace_id: str = ""


@dataclass
class RunResult:
    run_id: str
    application_id: str  # internal DB UUID
    status: str          # completed | pending_human_review | failed
    recommendation: str
    confidence_score: float
    composite_risk_score: float
    reasoning_narrative: str
    suggested_conditions: list[str]
    human_review_required: bool
    human_review_reason: str
    failure_reason: str
    errors: list[str]


async def _create_application_row(engine: AsyncEngine, req: RunRequest) -> str:
    """Insert underwriting_applications row; return internal UUID."""
    app_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    applicant = req.applicant
    coverage = req.coverage_request

    async with engine.begin() as conn:
        await conn.execute(
            text("""
                INSERT INTO underwriting_applications (
                    id, applicant_id, applicant_name, applicant_dob,
                    line_of_business, requested_limit, effective_date,
                    raw_application, status, submitted_at, created_at, updated_at
                ) VALUES (
                    CAST(:id AS uuid), :applicant_id, :applicant_name, CAST(:applicant_dob AS date),
                    :line_of_business, :face_amount, CAST(:effective_date AS date),
                    CAST(:raw_application AS jsonb), 'submitted', :submitted_at, :created_at, :updated_at
                )
            """),
            {
                "id": app_id,
                "applicant_id": applicant.applicant_id,
                "applicant_name": applicant.name,
                "applicant_dob": applicant.dob or None,
                "line_of_business": coverage.line_of_business,
                "face_amount": float(coverage.face_amount),
                "effective_date": coverage.effective_date or str(now.date()),
                "raw_application": json.dumps({
                    "applicant": applicant.model_dump(),
                    "coverage_request": coverage.model_dump(),
                }),
                "submitted_at": now,
                "created_at": now,
                "updated_at": now,
            },
        )
    return app_id


async def _create_agent_run_row(engine: AsyncEngine, app_uuid: str, run_id: str) -> None:
    now = datetime.now(timezone.utc)
    async with engine.begin() as conn:
        await conn.execute(
            text("""
                INSERT INTO agent_runs (
                    run_id, application_id, status, started_at, created_at, updated_at
                ) VALUES (
                    CAST(:run_id AS uuid), CAST(:application_id AS uuid),
                    'processing', :started_at, :created_at, :updated_at
                )
            """),
            {
                "run_id": run_id,
                "application_id": app_uuid,
                "started_at": now,
                "created_at": now,
                "updated_at": now,
            },
        )


async def _update_agent_run(engine: AsyncEngine, run_id: str, status: str, current_node: str) -> None:
    now = datetime.now(timezone.utc)
    async with engine.begin() as conn:
        await conn.execute(
            text("""
                UPDATE agent_runs SET
                    status = :status,
                    current_node = :current_node,
                    completed_at = :completed_at,
                    updated_at = :updated_at
                WHERE run_id = CAST(:run_id AS uuid)
            """),
            {
                "run_id": run_id,
                "status": status,
                "current_node": current_node,
                "completed_at": now,
                "updated_at": now,
            },
        )


async def _update_application_status(engine: AsyncEngine, app_uuid: str, status: str) -> None:
    now = datetime.now(timezone.utc)
    async with engine.begin() as conn:
        await conn.execute(
            text("""
                UPDATE underwriting_applications
                SET status = :status, updated_at = :updated_at
                WHERE id = CAST(:id AS uuid)
            """),
            {"id": app_uuid, "status": status, "updated_at": now},
        )


def _build_clients(settings: AgentSettings) -> dict:  # type: ignore[type-arg]
    return {
        "ofac_client": OFACClient(base_url=settings.ofac_base_url, api_key=settings.ofac_api_key),
        "retrieval_client": RetrievalClient(base_url=settings.retrieval_base_url),
        "mib_client": MIBClient(base_url=settings.mib_base_url, api_key=settings.mib_api_key),
        "rx_check_client": RxCheckClient(base_url=settings.rx_check_base_url, api_key=settings.rx_check_api_key),
        "health_profile_client": HealthProfileClient(base_url=settings.health_profile_base_url),
        "financial_review_client": FinancialReviewClient(base_url=settings.financial_review_base_url),
        "life_history_client": LifePolicyHistoryClient(base_url=settings.life_history_base_url),
        "rules_client": RulesValidationClient(base_url=settings.rules_base_url),
    }


async def run_workflow(
    req: RunRequest,
    settings: AgentSettings,
    db_engine: AsyncEngine,
    application_id: str | None = None,   # pre-created by underwriting-api (Phase 4 queue path)
    run_id: str | None = None,            # pre-assigned by underwriting-api
) -> RunResult:
    """
    Execute the LangGraph underwriting workflow.

    Phase 3 (direct call): application_id and run_id are None — runner creates them.
    Phase 4 (queue path):  application_id and run_id are pre-created by the API.
      The API already created underwriting_applications (status='submitted') and
      agent_runs (status='queued') rows. We update agent_runs to 'processing' and
      proceed without re-creating any rows.
    """
    run_id = run_id or str(uuid.uuid4())
    lob = req.coverage_request.line_of_business
    _t0 = time.perf_counter()
    log.info("workflow_start", run_id=run_id, applicant_id=req.applicant.applicant_id)

    # 1. Persist application + run rows (only when not pre-created by the API)
    if application_id:
        app_uuid = application_id
        # Update the pre-existing queued row to processing
        await _update_agent_run(db_engine, run_id, "processing", "starting")
    else:
        app_uuid = await _create_application_row(db_engine, req)
        await _create_agent_run_row(db_engine, app_uuid, run_id)

    # 2. Build initial state (application_id = internal DB UUID)
    initial_state: UnderwritingState = create_initial_state(
        application_id=app_uuid,
        requesting_user_id=req.requesting_user_id,
        requesting_user_role=req.requesting_user_role,
        applicant=req.applicant,
        coverage_request=req.coverage_request,
        submitted_documents=req.submitted_documents,
        run_id=run_id,
    )

    # 3. Build graph with injected clients
    clients = _build_clients(settings)
    graph = build_graph(settings=settings, db_engine=db_engine, **clients)
    compiled = graph.compile(checkpointer=MemorySaver())

    # 4. LangSmith RunnableConfig — metadata is attached to every LangSmith trace
    config = {
        "configurable": {"thread_id": run_id},
        "metadata": {
            "application_id": app_uuid,
            "run_id": run_id,
            "lob": req.coverage_request.line_of_business,
            "environment": settings.environment,
            "workflow_version": "3.0.0",
            "trace_id": req.trace_id,
        },
        "tags": [
            f"lob:{req.coverage_request.line_of_business}",
            f"env:{settings.environment}",
        ],
        "run_name": f"underwriting-{req.applicant.applicant_id}",
    }

    # 5. Execute graph
    final_state: UnderwritingState = initial_state
    run_status = "failed"
    try:
        final_state = await compiled.ainvoke(initial_state, config=config)
        current_node = final_state.get("current_node", "")
        failure_reason = final_state.get("failure_reason")

        recommendation = final_state.get("recommendation", "")
        if failure_reason:
            run_status = "failed"
        elif final_state.get("human_review_required"):
            run_status = "pending_human_review"
        else:
            run_status = "complete"

        await _update_agent_run(db_engine, run_id, run_status, current_node)
        await _update_application_status(db_engine, app_uuid, run_status)

        # ── Prometheus metrics ────────────────────────────────────────────
        elapsed = time.perf_counter() - _t0
        _rec = recommendation or "failed"
        assessments_total.labels(status=run_status, recommendation=_rec, lob=lob).inc()
        assessment_latency.labels(lob=lob, recommendation=_rec).observe(elapsed)
        if run_status == "pending_human_review":
            _reason = final_state.get("human_review_reason", "unknown") or "unknown"
            human_review_total.labels(lob=lob, reason=_reason[:50]).inc()
        if failure_reason:
            _node = final_state.get("failure_node", "unknown") or "unknown"
            workflow_failures_total.labels(
                failure_reason=failure_reason, failure_node=_node, lob=lob
            ).inc()

        log.info(
            "workflow_complete",
            run_id=run_id,
            status=run_status,
            recommendation=recommendation,
            elapsed_seconds=round(elapsed, 3),
        )

    except Exception as exc:
        elapsed = time.perf_counter() - _t0
        assessments_total.labels(status="failed", recommendation="failed", lob=lob).inc()
        assessment_latency.labels(lob=lob, recommendation="failed").observe(elapsed)
        workflow_failures_total.labels(failure_reason="unknown", failure_node="unknown", lob=lob).inc()
        log.error("workflow_exception", run_id=run_id, error=type(exc).__name__, msg=str(exc)[:200])
        await _update_agent_run(db_engine, run_id, "failed", "unknown")
        await _update_application_status(db_engine, app_uuid, "failed")
        return RunResult(
            run_id=run_id,
            application_id=app_uuid,
            status="failed",
            recommendation="",
            confidence_score=0.0,
            composite_risk_score=0.0,
            reasoning_narrative="",
            suggested_conditions=[],
            human_review_required=False,
            human_review_reason="",
            failure_reason="unknown",
            errors=[f"{type(exc).__name__}: {str(exc)[:200]}"],
        )

    return RunResult(
        run_id=run_id,
        application_id=app_uuid,
        status=run_status,
        recommendation=final_state.get("recommendation", ""),
        confidence_score=final_state.get("confidence_score", 0.0),
        composite_risk_score=final_state.get("composite_risk_score", 0.0),
        reasoning_narrative=final_state.get("reasoning_narrative", ""),
        suggested_conditions=final_state.get("suggested_conditions", []),
        human_review_required=final_state.get("human_review_required", False),
        human_review_reason=final_state.get("human_review_reason", ""),
        failure_reason=final_state.get("failure_reason", ""),
        errors=final_state.get("errors", []),
    )
