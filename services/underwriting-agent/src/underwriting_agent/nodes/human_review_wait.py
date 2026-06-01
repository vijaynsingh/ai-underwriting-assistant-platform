"""
human_review_wait node — persists a pending_human_review assessment and ends the run.

The output_formatter is bypassed when human review is required, so this node
takes over the persistence responsibility. It reuses _insert_assessment and
_resolve_citations from output_formatter so the DB row is identical in structure;
only the status differs ('pending_human_review' vs 'completed').

A reviewer submits their decision via POST /v1/applications/{id}/review on the
underwriting-api, which updates reviewer_decision / reviewer_notes / reviewed_at
and flips status to 'completed'. No graph resumption is needed — the reviewer's
decision is the final output for flagged cases.
"""

from __future__ import annotations

import time
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncEngine

from underwriting_agent.nodes.output_formatter import _insert_assessment, _resolve_citations
from underwriting_shared.metrics_registry import workflow_node_duration
from underwriting_shared.state import UnderwritingState, make_audit_entry

log = structlog.get_logger(__name__)


async def human_review_wait_node(
    state: UnderwritingState,
    db_engine: AsyncEngine,
) -> dict[str, Any]:
    log.info(
        "node_enter",
        node="human_review_wait",
        application_id=state["application_id"],
        reason=state.get("human_review_reason", ""),
    )
    _t0 = time.perf_counter()

    # Resolve any retrieved chunk IDs → citation strings for the partial record
    citations = await _resolve_citations(db_engine, state.get("cited_chunk_ids", []))

    # Persist the partial assessment with status='pending_human_review'
    # _insert_assessment already sets status='pending_human_review' when
    # state["human_review_required"] is True.
    assessment_id = await _insert_assessment(db_engine, state, citations)

    workflow_node_duration.labels(node="human_review_wait", status="success").observe(
        time.perf_counter() - _t0
    )
    log.info(
        "human_review_assessment_persisted",
        assessment_id=assessment_id,
        reason=state.get("human_review_reason", ""),
    )

    return {
        "current_node": "human_review_wait",
        "audit_trail": [make_audit_entry(
            node="human_review_wait",
            actor="system",
            action="pending_human_review",
            metadata={
                "assessment_id": assessment_id,
                "reason": state.get("human_review_reason", ""),
            },
        )],
    }
