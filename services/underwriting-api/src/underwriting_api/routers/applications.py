"""
/v1/applications router.

POST /v1/applications
  - Validates the request
  - Creates underwriting_applications + agent_runs rows (within one DB transaction)
  - Enqueues a WorkflowTask to Redis
  - Returns 202 Accepted with application_id and run_id

GET /v1/applications/{application_id}
  - Returns application metadata

GET /v1/applications/{application_id}/assessment
  - Returns the assessment for the application (may still be processing)
  - Returns 404 if application doesn't exist
  - Returns 200 with run_status="queued|processing" when assessment is pending

RBAC:
  - POST: underwriter, senior_underwriter, manager, admin
  - GET:  underwriter, senior_underwriter, reviewer, manager, admin
"""

from __future__ import annotations

import uuid

import structlog
from fastapi import APIRouter, Depends, Header, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession
from structlog.contextvars import bind_contextvars

from underwriting_api.db.operations import (
    create_application,
    get_application,
    get_assessment_for_application,
    get_assessment_pending,
    list_applications,
    resolve_chunk_citations,
    submit_reviewer_decision,
)
from underwriting_api.db.session import get_db
from underwriting_api.errors import (
    ApplicationNotFound,
    AssessmentNotFound,
)
from underwriting_api.middleware.auth import UserContext, require_roles
from underwriting_api.middleware.correlation import get_correlation_id
from underwriting_api.queue.redis_queue import WorkflowTask, enqueue_workflow
from underwriting_api.schemas import (
    ApplicationAcceptedResponse,
    ApplicationListItem,
    ApplicationListResponse,
    ApplicationResponse,
    AssessmentResponse,
    PolicyCitation,
    ReviewDecisionRequest,
    SubmitApplicationRequest,
)
from underwriting_shared.models import ApplicantProfile, CoverageRequest

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/v1/applications", tags=["applications"])

_SUBMIT_ROLES = ("underwriter", "senior_underwriter", "manager", "admin")
_READ_ROLES = ("underwriter", "senior_underwriter", "reviewer", "manager", "admin")


@router.get(
    "",
    response_model=ApplicationListResponse,
)
async def list_applications_endpoint(
    page: int = 1,
    page_size: int = 20,
    db: AsyncSession = Depends(get_db),
    user: UserContext = Depends(require_roles(*_READ_ROLES)),
) -> ApplicationListResponse:
    """Paginated list of all applications with their latest run/assessment status."""
    page = max(1, page)
    page_size = min(100, max(1, page_size))
    offset = (page - 1) * page_size
    rows, total = await list_applications(db, limit=page_size, offset=offset)
    items = [
        ApplicationListItem(
            application_id=r["application_id"],
            applicant_name=r["applicant_name"],
            applicant_id=r["applicant_id"],
            line_of_business=r["line_of_business"],
            face_amount=float(r["requested_limit"]),
            effective_date=str(r["effective_date"]),
            submitted_by=r.get("submitted_by"),
            submitted_at=r.get("submitted_at"),
            run_id=r.get("run_id"),
            run_status=r.get("run_status"),
            assessment_id=r.get("assessment_id"),
            assessment_status=r.get("assessment_status"),
            recommendation=r.get("recommendation"),
            reviewer_decision=r.get("reviewer_decision"),
            confidence_score=float(r["confidence_score"]) if r.get("confidence_score") is not None else None,
            composite_risk_score=float(r["composite_risk_score"]) if r.get("composite_risk_score") is not None else None,
            human_review_required=bool(r.get("human_review_required", False)),
            blocker_rules_failed=bool(r.get("blocker_rules_failed", False)),
        )
        for r in rows
    ]
    return ApplicationListResponse(items=items, total=total, page=page, page_size=page_size)


@router.post(
    "",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ApplicationAcceptedResponse,
)
async def submit_application(
    body: SubmitApplicationRequest,
    db: AsyncSession = Depends(get_db),
    user: UserContext = Depends(require_roles(*_SUBMIT_ROLES)),
    x_trace_id: str | None = Header(default=None),
) -> ApplicationAcceptedResponse:
    """
    Submit a new underwriting application.

    Creates the application record, enqueues the LangGraph workflow,
    and returns 202 Accepted immediately. The caller polls
    GET /v1/applications/{application_id}/assessment for the result.
    """
    run_id = str(uuid.uuid4())

    bind_contextvars(user_id=user.user_id)
    log.info(
        "application_submit",
        applicant_id=body.applicant.applicant_id,
        lob=body.coverage_request.line_of_business,
        run_id=run_id,
    )

    # Build shared-model instances for validation (ensures types match agent expectations)
    applicant = ApplicantProfile(
        applicant_id=body.applicant.applicant_id,
        name=body.applicant.name,
        dob=body.applicant.dob,
        address=body.applicant.address,
        gender=body.applicant.gender,
        height_inches=body.applicant.height_inches,
        weight_lbs=body.applicant.weight_lbs,
        nicotine_status=body.applicant.nicotine_status,  # type: ignore[arg-type]
        medical_conditions=body.applicant.medical_conditions,
        current_medications=body.applicant.current_medications,
        family_history=body.applicant.family_history,
        occupation=body.applicant.occupation,
        hazardous_activities=body.applicant.hazardous_activities,
        annual_income=body.applicant.annual_income,
    )
    coverage = CoverageRequest(
        line_of_business=body.coverage_request.line_of_business,  # type: ignore[arg-type]
        face_amount=body.coverage_request.face_amount,
        benefit_period_years=body.coverage_request.benefit_period_years,
        requested_premium=body.coverage_request.requested_premium,
        premium_mode=body.coverage_request.premium_mode,  # type: ignore[arg-type]
        effective_date=body.coverage_request.effective_date,
        riders=body.coverage_request.riders,
        index_strategy=body.coverage_request.index_strategy,
        participation_rate=body.coverage_request.participation_rate,
        cap_rate=body.coverage_request.cap_rate,
        floor_rate=body.coverage_request.floor_rate,
    )

    # Persist application + queued run row (single transaction via get_db session)
    app_id, run_id = await create_application(
        db,
        applicant_id=applicant.applicant_id,
        applicant_name=applicant.name,
        applicant_dob=applicant.dob,
        line_of_business=coverage.line_of_business,
        requested_limit=float(coverage.face_amount),  # DB column is still requested_limit
        effective_date=coverage.effective_date,
        submitted_by=user.user_id,
        run_id=run_id,
        raw_application={
            "applicant": applicant.model_dump(),
            "coverage_request": coverage.model_dump(),
        },
    )

    bind_contextvars(application_id=app_id, run_id=run_id)

    # Enqueue workflow task (raises QueueUnavailable on Redis failure)
    from underwriting_api.config import get_settings
    settings = get_settings()
    task = WorkflowTask(
        task_id=run_id,
        run_id=run_id,
        application_id=app_id,
        requesting_user_id=user.user_id,
        requesting_user_role=user.role,
        trace_id=x_trace_id or "",
        correlation_id=get_correlation_id(),
        applicant=applicant.model_dump(),
        coverage_request=coverage.model_dump(),
        submitted_documents=body.submitted_documents,
    )
    await enqueue_workflow(task, settings)

    log.info("application_accepted", application_id=app_id, run_id=run_id)

    return ApplicationAcceptedResponse(
        application_id=app_id,
        run_id=run_id,
        status="queued",
        message="Application accepted. Workflow dispatched.",
    )


@router.get(
    "/{application_id}",
    response_model=ApplicationResponse,
)
async def get_application_endpoint(
    application_id: str,
    db: AsyncSession = Depends(get_db),
    user: UserContext = Depends(require_roles(*_READ_ROLES)),
) -> ApplicationResponse:
    bind_contextvars(application_id=application_id, user_id=user.user_id)

    row = await get_application(db, application_id)
    if row is None:
        raise ApplicationNotFound(application_id)

    return ApplicationResponse(
        application_id=row["application_id"],
        applicant_id=row["applicant_id"],
        applicant_name=row["applicant_name"],
        applicant_dob=row.get("applicant_dob"),
        line_of_business=row["line_of_business"],
        face_amount=float(row["requested_limit"]),  # DB column name is requested_limit
        effective_date=row["effective_date"],
        status=row["status"],
        submitted_by=row.get("submitted_by"),
        submitted_at=row.get("submitted_at"),
        created_at=row.get("created_at"),
        updated_at=row.get("updated_at"),
    )


@router.get(
    "/{application_id}/assessment",
    response_model=AssessmentResponse,
)
async def get_application_assessment(
    application_id: str,
    db: AsyncSession = Depends(get_db),
    user: UserContext = Depends(require_roles(*_READ_ROLES)),
) -> AssessmentResponse:
    """
    Returns the assessment for an application.

    If the workflow is still running (queued/processing), returns 200 with
    run_status reflecting the current state and assessment fields as null.
    Returns 404 only when the application itself doesn't exist.
    """
    bind_contextvars(application_id=application_id, user_id=user.user_id)

    # First verify the application exists
    app_row = await get_application(db, application_id)
    if app_row is None:
        raise ApplicationNotFound(application_id)

    # Check for a completed/failed assessment
    assessment_row = await get_assessment_for_application(db, application_id)
    if assessment_row:
        chunk_ids = list(assessment_row.get("retrieved_chunk_ids") or [])
        citations = await resolve_chunk_citations(db, chunk_ids)
        return _build_assessment_response(assessment_row, citations)

    # No assessment yet — workflow still in flight
    run_row = await get_assessment_pending(db, application_id)
    if run_row is None:
        # Application exists but no run row — should not happen in normal flow
        raise AssessmentNotFound(application_id)

    return AssessmentResponse(
        assessment_id=None,
        application_id=application_id,
        run_id=run_row["run_id"],
        run_status=run_row["status"],
        current_node=run_row.get("current_node"),
        started_at=run_row.get("started_at"),
        completed_at=run_row.get("completed_at"),
        assessment_status=None,
        recommendation=None,
        confidence_score=None,
        composite_risk_score=None,
        reasoning_narrative=None,
        suggested_conditions=[],
        underwriting_class=None,
        table_rating=None,
        flat_extra_per_thousand=None,
        human_review_required=False,
        human_review_reason=None,
        risk_flags=[],
        blocker_rules_failed=False,
        failure_node=None,
        failure_reason=None,
        workflow_version=None,
    )


_REVIEW_ROLES = ("reviewer", "senior_underwriter", "manager", "admin")


@router.post(
    "/{application_id}/review",
    response_model=AssessmentResponse,
)
async def submit_review(
    application_id: str,
    body: ReviewDecisionRequest,
    db: AsyncSession = Depends(get_db),
    user: UserContext = Depends(require_roles(*_REVIEW_ROLES)),
) -> AssessmentResponse:
    """
    Submit a human reviewer's decision for a pending_human_review application.

    Accepts decision (approve | decline | refer) and optional notes.
    Updates underwriting_assessments.status to 'completed' and records
    reviewer_id, reviewer_decision, reviewer_notes, reviewed_at.
    Returns 409 if no pending assessment exists for this application.
    """
    bind_contextvars(application_id=application_id, user_id=user.user_id)

    app_row = await get_application(db, application_id)
    if app_row is None:
        raise ApplicationNotFound(application_id)

    updated = await submit_reviewer_decision(
        db,
        application_id=application_id,
        reviewer_id=user.user_id,
        decision=body.decision,
        notes=body.notes,
    )
    if not updated:
        from fastapi import HTTPException
        raise HTTPException(
            status_code=409,
            detail=f"No pending_human_review assessment found for application {application_id}",
        )

    log.info(
        "review_submitted",
        application_id=application_id,
        reviewer=user.user_id,
        decision=body.decision,
    )

    assessment_row = await get_assessment_for_application(db, application_id)
    if assessment_row is None:
        raise AssessmentNotFound(application_id)

    chunk_ids = list(assessment_row.get("retrieved_chunk_ids") or [])
    citations = await resolve_chunk_citations(db, chunk_ids)
    return _build_assessment_response(assessment_row, citations)


def _build_assessment_response(row: dict, citations: list[dict] | None = None) -> AssessmentResponse:
    suggested = row.get("suggested_conditions") or []
    risk_flags = row.get("risk_flags") or []
    chunk_ids = list(row.get("retrieved_chunk_ids") or [])
    resolved = [PolicyCitation(**c) for c in (citations or [])]
    return AssessmentResponse(
        assessment_id=row.get("assessment_id"),
        application_id=row["application_id"],
        run_id=row.get("run_id"),
        run_status=row.get("run_status", ""),
        current_node=row.get("current_node"),
        started_at=row.get("started_at"),
        completed_at=row.get("completed_at"),
        assessment_status=row.get("status"),
        recommendation=row.get("recommendation"),
        confidence_score=float(row["confidence_score"]) if row.get("confidence_score") is not None else None,
        composite_risk_score=float(row["composite_risk_score"]) if row.get("composite_risk_score") is not None else None,
        reasoning_narrative=row.get("reasoning_narrative"),
        suggested_conditions=list(suggested),
        underwriting_class=row.get("underwriting_class"),
        table_rating=row.get("table_rating"),
        flat_extra_per_thousand=float(row["flat_extra_per_thousand"]) if row.get("flat_extra_per_thousand") is not None else None,
        human_review_required=bool(row.get("human_review_required", False)),
        human_review_reason=row.get("human_review_reason"),
        risk_flags=list(risk_flags),
        blocker_rules_failed=bool(row.get("blocker_rules_failed", False)),
        failure_node=row.get("failure_node"),
        failure_reason=row.get("failure_reason"),
        workflow_version=row.get("workflow_version"),
        cited_chunk_ids=chunk_ids,
        cited_chunks=resolved,
        reviewer_decision=row.get("reviewer_decision"),
        reviewer_notes=row.get("reviewer_notes"),
        reviewed_at=row.get("reviewed_at"),
    )
