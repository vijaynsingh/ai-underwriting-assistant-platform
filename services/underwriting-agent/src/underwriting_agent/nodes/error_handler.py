"""
error_handler node — terminal failure handler for the workflow.

Receives control from any node that sets failure_node/failure_reason.
Also receives control from the MAX_ITERATIONS guard.

Responsibilities:
  1. Persist a "failed" record to underwriting_assessments (partial_results from state)
  2. Classify the raw error into a human-readable category
  3. Write the terminal audit event
  4. Increment iteration_count (logged for diagnostics)

Raw exceptions must NOT be persisted (may contain sensitive data and are not
meaningful to an underwriter or auditor). Failures are classified into categories:
  database_unavailable | external_api_unavailable | llm_unavailable |
  validation_failed | ofac_hit | unknown

db_engine is injected via functools.partial from graph.py.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from underwriting_shared.state import UnderwritingState, make_audit_entry

log = structlog.get_logger(__name__)

_KNOWN_REASONS = {
    "database_unavailable",
    "external_api_unavailable",
    "llm_unavailable",
    "validation_failed",
    "ofac_hit",
    "max_iterations_exceeded",
}


def _classify_reason(reason: str | None) -> str:
    if reason in _KNOWN_REASONS:
        return reason
    return "unknown"


async def _persist_failed_assessment(engine: AsyncEngine, state: UnderwritingState) -> None:
    partial_results = {
        "composite_risk_score": state.get("composite_risk_score"),
        "recommendation": state.get("recommendation"),
        "confidence_score": state.get("confidence_score"),
        "risk_flags": state.get("risk_flags", []),
        "rule_results": state.get("rule_results", []),
        "errors": state.get("errors", []),
    }
    now = datetime.now(timezone.utc)
    assessment_id = str(uuid.uuid4())
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text("""
                    INSERT INTO underwriting_assessments (
                        id, application_id, run_id, status,
                        failure_node, failure_reason, partial_results,
                        failed_at, workflow_version, updated_at
                    ) VALUES (
                        CAST(:id AS uuid), CAST(:application_id AS uuid), CAST(:run_id AS uuid),
                        'failed',
                        :failure_node, :failure_reason, CAST(:partial_results AS jsonb),
                        :failed_at, :workflow_version, :updated_at
                    )
                    ON CONFLICT (run_id) DO UPDATE SET
                        status = 'failed',
                        failure_node = EXCLUDED.failure_node,
                        failure_reason = EXCLUDED.failure_reason,
                        partial_results = EXCLUDED.partial_results,
                        failed_at = EXCLUDED.failed_at,
                        updated_at = EXCLUDED.updated_at
                """),
                {
                    "id": assessment_id,
                    "application_id": state["application_id"],
                    "run_id": state["run_id"],
                    "failure_node": state.get("failure_node", "unknown"),
                    "failure_reason": _classify_reason(state.get("failure_reason")),
                    "partial_results": json.dumps(partial_results),
                    "failed_at": now,
                    "workflow_version": "3.0.0",
                    "updated_at": now,
                },
            )
    except Exception as exc:
        # DB write failed — log but don't raise; we're already in a failure path
        log.error("failed_assessment_persist_error", error=type(exc).__name__, msg=str(exc)[:200])


async def error_handler_node(
    state: UnderwritingState,
    db_engine: AsyncEngine,
) -> dict[str, Any]:
    failure_node = state.get("failure_node", "unknown")
    failure_reason = _classify_reason(state.get("failure_reason"))
    iteration_count = state.get("iteration_count", 0) + 1

    log.error(
        "workflow_failed",
        application_id=state["application_id"],
        failure_node=failure_node,
        failure_reason=failure_reason,
        iteration_count=iteration_count,
    )

    await _persist_failed_assessment(db_engine, state)

    return {
        "current_node": "error_handler",
        "iteration_count": iteration_count,
        "audit_trail": [make_audit_entry(
            node="error_handler",
            actor="system",
            action="workflow_failed",
            metadata={
                "failure_node": failure_node,
                "failure_reason": failure_reason,
                "iteration_count": iteration_count,
                "errors": state.get("errors", []),
            },
        )],
    }
