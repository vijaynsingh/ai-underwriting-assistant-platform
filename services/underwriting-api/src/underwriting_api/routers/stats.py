"""GET /v1/stats — aggregate dashboard metrics."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from underwriting_api.db.operations import get_dashboard_stats, get_lob_stats
from underwriting_api.db.session import get_db
from underwriting_api.middleware.auth import UserContext, require_roles
from underwriting_api.schemas import DashboardStats, LobStat

router = APIRouter(prefix="/v1/stats", tags=["dashboard"])

_READ_ROLES = ("underwriter", "senior_underwriter", "reviewer", "manager", "admin")


@router.get("", response_model=DashboardStats)
async def get_stats(
    db: AsyncSession = Depends(get_db),
    user: UserContext = Depends(require_roles(*_READ_ROLES)),
) -> DashboardStats:
    """Aggregate KPI stats for the dashboard."""
    agg, lob_rows = await get_dashboard_stats(db), await get_lob_stats(db)
    return DashboardStats(
        total=int(agg.get("total") or 0),
        approved=int(agg.get("approved") or 0),
        declined=int(agg.get("declined") or 0),
        referred=int(agg.get("referred") or 0),
        pending_review=int(agg.get("pending_review") or 0),
        failed=int(agg.get("failed") or 0),
        human_review_count=int(agg.get("human_review_count") or 0),
        avg_risk_score=float(agg["avg_risk_score"]) if agg.get("avg_risk_score") is not None else None,
        avg_confidence=float(agg["avg_confidence"]) if agg.get("avg_confidence") is not None else None,
        by_lob=[
            LobStat(
                line_of_business=r["line_of_business"],
                count=int(r["count"]),
                approved=int(r.get("approved") or 0),
                declined=int(r.get("declined") or 0),
                referred=int(r.get("referred") or 0),
                avg_risk_score=float(r["avg_risk_score"]) if r.get("avg_risk_score") is not None else None,
            )
            for r in lob_rows
        ],
    )
