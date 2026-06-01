"""
output_formatter node — persists the final assessment and resolves citations.

Responsibilities:
  1. Query policy_chunks table to resolve cited_chunk_ids → full citation strings
  2. Insert into underwriting_assessments (application_id is the internal UUID
     created by runner.py when it created the underwriting_applications row)
  3. Update agent_runs status to 'complete'

Citation format (from CLAUDE.md):
  [{document_name}, §{section_heading}, effective {effective_date}, p.{page_number}]

The LLM outputs chunk IDs; this node resolves them to full citation strings.
This prevents hallucinated citations — the formatter owns citation rendering.

db_engine is injected via functools.partial from graph.py.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any

_UUID_RE = re.compile(
    r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$',
    re.IGNORECASE,
)

def _valid_uuids(ids: list) -> list[str]:
    """Filter out any non-UUID values the LLM may have returned as cited_chunk_ids."""
    return [i for i in (ids or []) if isinstance(i, str) and _UUID_RE.match(i)]

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from underwriting_shared.metrics_registry import workflow_node_duration
from underwriting_shared.state import UnderwritingState, make_audit_entry

log = structlog.get_logger(__name__)


def _format_citation(row: dict) -> str:
    doc = row.get("document_name", "Unknown Document")
    section = row.get("section_heading") or ""
    eff = row.get("effective_date", "")
    page = row.get("page_number")

    parts = [doc]
    if section:
        parts.append(f"§{section}")
    if eff:
        parts.append(f"effective {eff}")
    if page:
        parts.append(f"p.{page}")

    return "[" + ", ".join(parts) + "]"


async def _resolve_citations(engine: AsyncEngine, chunk_ids: list[str]) -> list[str]:
    if not chunk_ids:
        return []
    async with engine.begin() as conn:
        placeholders = ", ".join(f":id_{i}" for i in range(len(chunk_ids)))
        params = {f"id_{i}": cid for i, cid in enumerate(chunk_ids)}
        result = await conn.execute(
            text(
                f"SELECT id::text, document_name, section_heading, "
                f"effective_date::text, page_number "
                f"FROM policy_chunks WHERE id::text IN ({placeholders})"
            ),
            params,
        )
        return [_format_citation(dict(row._mapping)) for row in result]


async def _insert_assessment(engine: AsyncEngine, state: UnderwritingState, citations: list[str]) -> str:
    assessment_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    status = "pending_human_review" if state.get("human_review_required") else "completed"

    async with engine.begin() as conn:
        await conn.execute(
            text("""
                INSERT INTO underwriting_assessments (
                    id, application_id, run_id,
                    status, recommendation, confidence_score,
                    composite_risk_score, risk_flags, risk_scores, rule_results,
                    blocker_rules_failed, reasoning_narrative,
                    underwriting_class, table_rating, flat_extra_per_thousand,
                    suggested_conditions,
                    retrieved_chunk_ids, policy_context_summary,
                    human_review_required, human_review_reason,
                    reviewer_id, reviewer_decision, reviewer_notes,
                    failure_node, failure_reason, partial_results,
                    workflow_version, prompt_tokens, updated_at
                ) VALUES (
                    CAST(:id AS uuid), CAST(:application_id AS uuid), CAST(:run_id AS uuid),
                    :status, :recommendation, :confidence_score,
                    :composite_risk_score, CAST(:risk_flags AS text[]),
                    CAST(:risk_scores AS jsonb), CAST(:rule_results AS jsonb),
                    :blocker_rules_failed, :reasoning_narrative,
                    :underwriting_class, :table_rating, :flat_extra_per_thousand,
                    CAST(:suggested_conditions AS text[]),
                    CAST(:retrieved_chunk_ids AS uuid[]), :policy_context_summary,
                    :human_review_required, :human_review_reason,
                    :reviewer_id, :reviewer_decision, :reviewer_notes,
                    :failure_node, :failure_reason, CAST(:partial_results AS jsonb),
                    :workflow_version, :prompt_tokens, :updated_at
                )
            """),
            {
                "id": assessment_id,
                "application_id": state["application_id"],
                "run_id": state["run_id"],
                "status": status,
                "recommendation": state.get("recommendation", ""),
                "confidence_score": state.get("confidence_score", 0.0),
                "composite_risk_score": state.get("composite_risk_score", 0.0),
                "risk_flags": list(state.get("risk_flags", [])),
                "risk_scores": json.dumps(state.get("risk_scores", [])),
                "rule_results": json.dumps(state.get("rule_results", [])),
                "blocker_rules_failed": state.get("blocker_rules_failed", False),
                "reasoning_narrative": state.get("reasoning_narrative", ""),
                "underwriting_class": state.get("underwriting_class"),
                "table_rating": state.get("table_rating"),
                "flat_extra_per_thousand": state.get("flat_extra_per_thousand"),
                "suggested_conditions": list(state.get("suggested_conditions") or []),
                "retrieved_chunk_ids": _valid_uuids(state.get("cited_chunk_ids", [])),
                "policy_context_summary": state.get("policy_context_summary", ""),
                "human_review_required": state.get("human_review_required", False),
                "human_review_reason": state.get("human_review_reason", ""),
                "reviewer_id": None,
                "reviewer_decision": None,
                "reviewer_notes": None,
                "failure_node": None,
                "failure_reason": None,
                "partial_results": "{}",
                "workflow_version": "3.0.0",
                "prompt_tokens": state.get("synthesis_prompt_tokens", 0),
                "updated_at": now,
            },
        )
    return assessment_id


async def output_formatter_node(
    state: UnderwritingState,
    db_engine: AsyncEngine,
) -> dict[str, Any]:
    log.info("node_enter", node="output_formatter", application_id=state["application_id"])
    _t0 = time.perf_counter()

    # Resolve chunk IDs → citation strings
    citations = await _resolve_citations(db_engine, state.get("cited_chunk_ids", []))

    # Persist assessment
    assessment_id = await _insert_assessment(db_engine, state, citations)

    workflow_node_duration.labels(node="output_formatter", status="success").observe(
        time.perf_counter() - _t0
    )
    log.info(
        "assessment_persisted",
        assessment_id=assessment_id,
        recommendation=state.get("recommendation"),
        status="pending_human_review" if state.get("human_review_required") else "completed",
    )

    return {
        "current_node": "output_formatter",
        "audit_trail": [make_audit_entry(
            node="output_formatter",
            actor="system",
            action="assessment_persisted",
            metadata={
                "assessment_id": assessment_id,
                "recommendation": state.get("recommendation"),
                "citations_resolved": len(citations),
                "status": "pending_human_review" if state.get("human_review_required") else "completed",
            },
        )],
    }
