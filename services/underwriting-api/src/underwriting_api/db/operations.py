"""
Database operations for the underwriting-api service.

All queries use SQLAlchemy Core (text()) — no ORM models.
The DB schema is defined by Alembic migrations in migrations/versions/.

Naming conventions:
  create_*  — INSERT, returns the new row's primary key as string UUID
  get_*     — SELECT, returns a dict or None
  update_*  — UPDATE, returns nothing
"""

from __future__ import annotations

import json
import uuid
from datetime import date as _date, datetime, timezone
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


# ── Applications ──────────────────────────────────────────────────────────────

async def create_application(
    db: AsyncSession,
    *,
    applicant_id: str,
    applicant_name: str,
    applicant_dob: str | None,
    line_of_business: str,
    requested_limit: float,
    effective_date: str,
    submitted_by: str,    # Okta sub in production, X-Dev-User header in local dev
    run_id: str,          # pre-assigned UUID for the agent_runs row
    raw_application: dict[str, Any],
) -> tuple[str, str]:
    """
    Creates underwriting_applications + agent_runs rows atomically.
    Returns (application_id, run_id) as string UUIDs.

    Both rows are created in the same session transaction so the FK constraint
    on agent_runs.application_id is always satisfied.
    """
    app_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)

    await db.execute(
        text("""
            INSERT INTO underwriting_applications (
                id, applicant_id, applicant_name, applicant_dob,
                line_of_business, requested_limit, effective_date,
                raw_application, submitted_by,
                status, submitted_at, created_at, updated_at
            ) VALUES (
                CAST(:id AS uuid), :applicant_id, :applicant_name,
                CAST(:applicant_dob AS date),
                :line_of_business, :requested_limit,
                CAST(:effective_date AS date),
                CAST(:raw_application AS jsonb), :submitted_by,
                'submitted', :now, :now, :now
            )
        """),
        {
            "id": app_id,
            "applicant_id": applicant_id,
            "applicant_name": applicant_name,
            "applicant_dob": _date.fromisoformat(applicant_dob) if applicant_dob else None,
            "line_of_business": line_of_business,
            "requested_limit": requested_limit,
            "effective_date": _date.fromisoformat(effective_date),
            "raw_application": json.dumps(raw_application),
            "submitted_by": submitted_by,
            "now": now,
        },
    )

    await db.execute(
        text("""
            INSERT INTO agent_runs (
                run_id, application_id, status,
                created_at, updated_at
            ) VALUES (
                CAST(:run_id AS uuid), CAST(:application_id AS uuid),
                'queued', :now, :now
            )
        """),
        {"run_id": run_id, "application_id": app_id, "now": now},
    )

    return app_id, run_id


async def get_application(db: AsyncSession, application_id: str) -> dict[str, Any] | None:
    result = await db.execute(
        text("""
            SELECT
                id::text            AS application_id,
                applicant_id,
                applicant_name,
                applicant_dob::text AS applicant_dob,
                line_of_business,
                requested_limit,
                effective_date::text AS effective_date,
                status,
                submitted_by,
                submitted_at,
                created_at,
                updated_at
            FROM underwriting_applications
            WHERE id = CAST(:id AS uuid)
        """),
        {"id": application_id},
    )
    row = result.fetchone()
    return dict(row._mapping) if row else None


# ── Assessments ───────────────────────────────────────────────────────────────

async def get_assessment_for_application(
    db: AsyncSession,
    application_id: str,
) -> dict[str, Any] | None:
    """
    Returns the most recent assessment for an application.
    Joins to agent_runs to get the run_id and current_node.
    """
    result = await db.execute(
        text("""
            SELECT
                ua.id::text                     AS assessment_id,
                ua.application_id::text,
                ua.run_id::text,
                ua.status,
                ua.recommendation,
                ua.confidence_score,
                ua.composite_risk_score,
                ua.reasoning_narrative,
                ua.suggested_conditions,
                ua.underwriting_class,
                ua.table_rating,
                ua.flat_extra_per_thousand,
                ua.human_review_required,
                ua.human_review_reason,
                ua.reviewer_id::text            AS reviewer_id,
                ua.reviewer_decision,
                ua.reviewer_notes,
                ua.reviewed_at,
                ua.failure_node,
                ua.failure_reason,
                ua.risk_flags,
                ua.blocker_rules_failed,
                ua.workflow_version,
                ua.prompt_tokens,
                ua.created_at,
                ua.updated_at,
                ua.reviewer_decision,
                ua.reviewer_notes,
                ua.reviewed_at,
                COALESCE(
                    ARRAY(SELECT unnest(ua.retrieved_chunk_ids)::text),
                    ARRAY[]::text[]
                ) AS retrieved_chunk_ids,
                ar.status                       AS run_status,
                ar.current_node,
                ar.started_at,
                ar.completed_at
            FROM underwriting_assessments ua
            JOIN agent_runs ar ON ar.run_id = ua.run_id
            WHERE ua.application_id = CAST(:application_id AS uuid)
            ORDER BY ua.created_at DESC
            LIMIT 1
        """),
        {"application_id": application_id},
    )
    row = result.fetchone()
    return dict(row._mapping) if row else None


async def get_assessment_pending(
    db: AsyncSession,
    application_id: str,
) -> dict[str, Any] | None:
    """
    Returns run metadata when the assessment is still processing (no assessment row yet).
    Used to return 202-style status for in-flight runs.
    """
    result = await db.execute(
        text("""
            SELECT
                ar.run_id::text,
                ar.application_id::text,
                ar.status,
                ar.current_node,
                ar.started_at,
                ar.completed_at,
                ar.updated_at
            FROM agent_runs ar
            WHERE ar.application_id = CAST(:application_id AS uuid)
            ORDER BY ar.created_at DESC
            LIMIT 1
        """),
        {"application_id": application_id},
    )
    row = result.fetchone()
    return dict(row._mapping) if row else None


# ── Runs ──────────────────────────────────────────────────────────────────────

async def submit_reviewer_decision(
    db: AsyncSession,
    *,
    application_id: str,
    reviewer_id: str,
    decision: str,
    notes: str | None,
) -> bool:
    """
    Record a human reviewer's decision on a pending_human_review assessment.

    Updates underwriting_assessments, agent_runs, and underwriting_applications
    in a single transaction. Returns True if a row was updated, False if no
    pending assessment was found for this application.
    """
    now = datetime.now(timezone.utc)

    result = await db.execute(
        text("""
            UPDATE underwriting_assessments
            SET
                reviewer_id       = :reviewer_id,
                reviewer_decision = :decision,
                reviewer_notes    = :notes,
                reviewed_at       = :now,
                status            = 'completed',
                updated_at        = :now
            WHERE application_id = CAST(:application_id AS uuid)
              AND status = 'pending_human_review'
            RETURNING id::text AS assessment_id, run_id::text AS run_id
        """),
        {
            "application_id": application_id,
            "reviewer_id": reviewer_id,
            "decision": decision,
            "notes": notes,
            "now": now,
        },
    )
    row = result.fetchone()
    if row is None:
        return False

    run_id = dict(row._mapping)["run_id"]

    await db.execute(
        text("""
            UPDATE agent_runs
            SET status = 'complete', current_node = 'human_review_wait',
                completed_at = :now, updated_at = :now
            WHERE run_id = CAST(:run_id AS uuid)
        """),
        {"run_id": run_id, "now": now},
    )

    await db.execute(
        text("""
            UPDATE underwriting_applications
            SET status = 'complete', updated_at = :now
            WHERE id = CAST(:application_id AS uuid)
        """),
        {"application_id": application_id, "now": now},
    )

    return True


async def list_applications(
    db: AsyncSession,
    *,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    """
    Returns a paginated list of applications with their latest run + assessment
    joined in. Used by the dashboard. Returns (rows, total_count).
    """
    count_result = await db.execute(text("SELECT COUNT(*) FROM underwriting_applications"))
    total = count_result.scalar() or 0

    result = await db.execute(
        text("""
            SELECT
                a.id::text              AS application_id,
                a.applicant_name,
                a.applicant_id,
                a.line_of_business,
                a.requested_limit,
                a.effective_date::text  AS effective_date,
                a.submitted_by,
                a.submitted_at,
                a.status                AS application_status,
                ar.run_id::text         AS run_id,
                ar.status               AS run_status,
                ar.current_node,
                ar.completed_at,
                ua.id::text             AS assessment_id,
                ua.recommendation,
                ua.confidence_score,
                ua.composite_risk_score,
                ua.human_review_required,
                ua.reviewer_decision,
                ua.blocker_rules_failed,
                ua.status               AS assessment_status
            FROM underwriting_applications a
            LEFT JOIN LATERAL (
                SELECT * FROM agent_runs
                WHERE application_id = a.id
                ORDER BY created_at DESC LIMIT 1
            ) ar ON TRUE
            LEFT JOIN LATERAL (
                SELECT * FROM underwriting_assessments
                WHERE application_id = a.id
                ORDER BY created_at DESC LIMIT 1
            ) ua ON TRUE
            ORDER BY a.submitted_at DESC
            LIMIT :limit OFFSET :offset
        """),
        {"limit": limit, "offset": offset},
    )
    rows = [dict(r._mapping) for r in result.fetchall()]
    return rows, int(total)


async def get_dashboard_stats(db: AsyncSession) -> dict[str, Any]:
    """Aggregate counts and averages for the dashboard KPI cards."""
    result = await db.execute(text("""
        SELECT
            COUNT(*)                                                    AS total,
            COUNT(*) FILTER (WHERE ua.recommendation = 'approve')      AS approved,
            COUNT(*) FILTER (WHERE ua.recommendation = 'decline')      AS declined,
            COUNT(*) FILTER (WHERE ua.recommendation = 'refer')        AS referred,
            COUNT(*) FILTER (WHERE ar.status = 'pending_human_review') AS pending_review,
            COUNT(*) FILTER (WHERE ar.status = 'failed')               AS failed,
            ROUND(AVG(ua.composite_risk_score)::numeric, 1)            AS avg_risk_score,
            ROUND(AVG(ua.confidence_score)::numeric, 3)                AS avg_confidence,
            COUNT(*) FILTER (WHERE ua.human_review_required = TRUE)    AS human_review_count
        FROM underwriting_applications a
        LEFT JOIN LATERAL (
            SELECT * FROM agent_runs WHERE application_id = a.id ORDER BY created_at DESC LIMIT 1
        ) ar ON TRUE
        LEFT JOIN LATERAL (
            SELECT * FROM underwriting_assessments WHERE application_id = a.id ORDER BY created_at DESC LIMIT 1
        ) ua ON TRUE
    """))
    row = result.fetchone()
    return dict(row._mapping) if row else {}


async def get_lob_stats(db: AsyncSession) -> list[dict[str, Any]]:
    """Per-line-of-business breakdown for the dashboard bar chart."""
    result = await db.execute(text("""
        SELECT
            a.line_of_business,
            COUNT(*)                                                AS count,
            COUNT(*) FILTER (WHERE ua.recommendation = 'approve') AS approved,
            COUNT(*) FILTER (WHERE ua.recommendation = 'decline') AS declined,
            COUNT(*) FILTER (WHERE ua.recommendation = 'refer')   AS referred,
            ROUND(AVG(ua.composite_risk_score)::numeric, 1)       AS avg_risk_score
        FROM underwriting_applications a
        LEFT JOIN LATERAL (
            SELECT * FROM underwriting_assessments WHERE application_id = a.id ORDER BY created_at DESC LIMIT 1
        ) ua ON TRUE
        GROUP BY a.line_of_business
        ORDER BY count DESC
    """))
    return [dict(r._mapping) for r in result.fetchall()]


async def resolve_chunk_citations(
    db: AsyncSession,
    chunk_ids: list[str],
) -> list[dict[str, Any]]:
    """
    Resolves a list of policy_chunk UUIDs into full citation objects.
    Returns rows ordered by chunk_index so citations appear in document order.
    Content is truncated to 200 chars for the API response — the full text
    lives in policy_chunks and is available via the document-ingestion service.
    """
    if not chunk_ids:
        return []
    placeholders = ", ".join(f":id_{i}" for i in range(len(chunk_ids)))
    params = {f"id_{i}": cid for i, cid in enumerate(chunk_ids)}
    result = await db.execute(
        text(f"""
            SELECT
                id::text            AS chunk_id,
                document_name,
                section_heading,
                effective_date::text AS effective_date,
                page_number,
                LEFT(content, 200)  AS content
            FROM policy_chunks
            WHERE id::text IN ({placeholders})
              AND is_active = TRUE
            ORDER BY chunk_index
        """),
        params,
    )
    return [dict(row._mapping) for row in result.fetchall()]


async def get_run_with_assessment(
    db: AsyncSession,
    run_id: str,
) -> dict[str, Any] | None:
    result = await db.execute(
        text("""
            SELECT
                ar.run_id::text,
                ar.application_id::text,
                ar.status                       AS run_status,
                ar.current_node,
                ar.started_at,
                ar.completed_at,
                ua.id::text                     AS assessment_id,
                ua.status                       AS assessment_status,
                ua.recommendation,
                ua.confidence_score,
                ua.composite_risk_score,
                ua.reasoning_narrative,
                ua.suggested_conditions,
                ua.underwriting_class,
                ua.table_rating,
                ua.flat_extra_per_thousand,
                ua.human_review_required,
                ua.human_review_reason,
                ua.failure_node,
                ua.failure_reason,
                ua.risk_flags,
                ua.blocker_rules_failed,
                ua.workflow_version
            FROM agent_runs ar
            LEFT JOIN underwriting_assessments ua ON ua.run_id = ar.run_id
            WHERE ar.run_id = CAST(:run_id AS uuid)
        """),
        {"run_id": run_id},
    )
    row = result.fetchone()
    return dict(row._mapping) if row else None
