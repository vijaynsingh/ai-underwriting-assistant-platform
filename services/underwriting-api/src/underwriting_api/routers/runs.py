"""
/v1/runs router.

GET /v1/runs/{run_id}
  - Returns the full run status and assessment summary for a given run_id
  - run_id is returned in the 202 response from POST /v1/applications
  - Allows polling without knowing the application_id

RBAC: underwriter, senior_underwriter, reviewer, manager, admin
"""

from __future__ import annotations

import structlog
from fastapi import APIRouter, Depends
from structlog.contextvars import bind_contextvars

from underwriting_api.db.operations import get_run_with_assessment
from underwriting_api.db.session import get_db
from underwriting_api.errors import RunNotFound
from underwriting_api.middleware.auth import UserContext, require_roles
from underwriting_api.schemas import RunStatusResponse
from sqlalchemy.ext.asyncio import AsyncSession

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/v1/runs", tags=["runs"])

_READ_ROLES = ("underwriter", "senior_underwriter", "reviewer", "manager", "admin")


@router.get("/{run_id}", response_model=RunStatusResponse)
async def get_run_status(
    run_id: str,
    db: AsyncSession = Depends(get_db),
    user: UserContext = Depends(require_roles(*_READ_ROLES)),
) -> RunStatusResponse:
    bind_contextvars(run_id=run_id, user_id=user.user_id)

    row = await get_run_with_assessment(db, run_id)
    if row is None:
        raise RunNotFound(run_id)

    return RunStatusResponse(
        run_id=row["run_id"],
        application_id=row["application_id"],
        run_status=row["run_status"],
        current_node=row.get("current_node"),
        started_at=row.get("started_at"),
        completed_at=row.get("completed_at"),
        assessment_id=row.get("assessment_id"),
        assessment_status=row.get("assessment_status"),
        recommendation=row.get("recommendation"),
        confidence_score=float(row["confidence_score"]) if row.get("confidence_score") is not None else None,
        composite_risk_score=float(row["composite_risk_score"]) if row.get("composite_risk_score") is not None else None,
        human_review_required=bool(row.get("human_review_required")) if row.get("human_review_required") is not None else None,
        failure_node=row.get("failure_node"),
        failure_reason=row.get("failure_reason"),
    )
