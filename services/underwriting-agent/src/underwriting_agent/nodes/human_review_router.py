"""
human_review_router node — decides whether human review is required.

Routing logic (any condition triggers human review):
  1. retrieval_degraded=True (policy context unavailable)
  2. composite_risk_score >= HUMAN_REVIEW_RISK_SCORE_THRESHOLD (default 85.0)
  3. confidence_score < HUMAN_REVIEW_CONFIDENCE_THRESHOLD (default 0.72)
  4. blocker_rules_failed=True (forces human review as final check)
  5. recommendation="refer" (synthesizer explicitly referred)

This node only sets human_review_required + human_review_reason. The graph's
conditional edge decides whether to route to human_review_wait or output_formatter.
"""

from __future__ import annotations

from typing import Any

import structlog

from underwriting_agent.config import AgentSettings
from underwriting_shared.state import UnderwritingState, make_audit_entry

log = structlog.get_logger(__name__)


async def human_review_router_node(
    state: UnderwritingState,
    settings: AgentSettings,
) -> dict[str, Any]:
    log.info("node_enter", node="human_review_router", application_id=state["application_id"])

    reasons: list[str] = []

    if state.get("retrieval_degraded"):
        reasons.append("policy_context_unavailable")

    composite = state.get("composite_risk_score", 0.0)
    if composite >= settings.human_review_risk_score_threshold:
        reasons.append(f"composite_risk_score:{composite:.1f}")

    confidence = state.get("confidence_score", 0.0)
    if confidence < settings.human_review_confidence_threshold:
        reasons.append(f"low_confidence:{confidence:.2f}")

    if state.get("blocker_rules_failed"):
        reasons.append("blocker_rule_failed")

    if state.get("recommendation") == "refer":
        reasons.append("synthesizer_referred")

    human_review_required = len(reasons) > 0
    human_review_reason = "; ".join(reasons) if reasons else ""

    log.info(
        "human_review_routing",
        human_review_required=human_review_required,
        reasons=reasons,
    )

    return {
        "current_node": "human_review_router",
        "human_review_required": human_review_required,
        "human_review_reason": human_review_reason,
        "audit_trail": [make_audit_entry(
            node="human_review_router",
            actor="system",
            action="routing_decision",
            metadata={
                "human_review_required": human_review_required,
                "reasons": reasons,
            },
        )],
    }
