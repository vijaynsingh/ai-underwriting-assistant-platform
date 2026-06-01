"""
risk_scorer node — runs all external life insurance risk data tools concurrently.

Tools called: MIB report, Rx check, health profile, financial review, life history.
All run via asyncio.gather() — parallel external API calls minimize latency.

Failure handling (per CLAUDE.md retry matrix):
  - Each tool has built-in retry (2 attempts) in BaseToolClient
  - After exhaustion: mark score as "unavailable", add to risk_flags, continue
  - OFAC is NOT called here (handled in intake_validator)
  - Composite score is computed from available scores only
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import structlog

from underwriting_agent.tools.fraud_detection import FinancialReviewClient
from underwriting_agent.tools.policy_history import LifePolicyHistoryClient
from underwriting_agent.tools.risk_profile import HealthProfileClient, MIBClient, RxCheckClient
from underwriting_shared.metrics_registry import workflow_node_duration
from underwriting_shared.state import UnderwritingState, make_audit_entry

log = structlog.get_logger(__name__)

_CLASS_SCORES = {
    "preferred_plus": 10.0,
    "preferred": 25.0,
    "standard_plus": 40.0,
    "standard": 55.0,
    "substandard": 78.0,
    "decline": 95.0,
}


def _compute_composite_score(risk_scores: list[dict]) -> float:  # type: ignore[type-arg]
    available = [s for s in risk_scores if s.get("score") is not None and s["score"] != "unavailable"]
    if not available:
        return 50.0  # neutral default when all tools unavailable
    total = sum(float(s["score"]) for s in available)
    return round(total / len(available), 2)


async def risk_scorer_node(
    state: UnderwritingState,
    mib_client: MIBClient,
    rx_check_client: RxCheckClient,
    health_profile_client: HealthProfileClient,
    financial_review_client: FinancialReviewClient,
    life_history_client: LifePolicyHistoryClient,
) -> dict[str, Any]:
    log.info("node_enter", node="risk_scorer", application_id=state["application_id"])
    _t0 = time.perf_counter()

    applicant_id = state["applicant"]["applicant_id"]
    applicant = state["applicant"]
    coverage = state["coverage_request"]

    # Run all tools concurrently
    (
        mib_result,
        rx_result,
        health_result,
        financial_result,
        history_result,
    ) = await asyncio.gather(
        mib_client.get_mib_report(applicant_id),
        rx_check_client.get_rx_history(applicant_id),
        health_profile_client.get_health_profile(applicant_id),
        financial_review_client.assess(applicant_id, {
            "application_id": state["application_id"],
            "face_amount": coverage.get("face_amount", 0),
            "annual_income": applicant.get("annual_income"),
            "line_of_business": coverage.get("line_of_business"),
        }),
        life_history_client.get_history(applicant_id),
        return_exceptions=False,
    )

    risk_scores: list[dict] = []  # type: ignore[type-arg]
    risk_flags: list[str] = []
    errors: list[str] = []

    # ── MIB report ────────────────────────────────────────────────────────────
    if mib_result.success:
        data = mib_result.data
        uw_class = data.get("underwriting_class_hint", "standard")
        score = _CLASS_SCORES.get(uw_class, 55.0)
        mib_score = max(score, float(data.get("risk_score", score)))
        risk_scores.append({"source": "mib", "score": mib_score, "uw_class": uw_class, "raw": data})
        if uw_class in ("substandard", "decline"):
            risk_flags.append(f"mib:elevated_class:{uw_class}")
        if data.get("mib_code_count", 0) > 0:
            risk_flags.append(f"mib:codes_on_file:{data['mib_code_count']}")
    else:
        risk_scores.append({"source": "mib", "score": None, "uw_class": "unavailable"})
        risk_flags.append("mib:unavailable")
        errors.append(f"mib unavailable: {mib_result.error}")

    # ── Rx check ──────────────────────────────────────────────────────────────
    if rx_result.success:
        data = rx_result.data
        rx_score = float(data.get("risk_score", 50.0))
        risk_scores.append({"source": "rx_check", "score": rx_score, "raw": data})
        if data.get("high_risk_medications"):
            risk_flags.append(f"rx:high_risk_medications:{len(data['high_risk_medications'])}")
        if rx_score > 70:
            risk_flags.append("rx:elevated_risk")
    else:
        risk_scores.append({"source": "rx_check", "score": None})
        risk_flags.append("rx_check:unavailable")
        errors.append(f"rx_check unavailable: {rx_result.error}")

    # ── Health profile ────────────────────────────────────────────────────────
    if health_result.success:
        data = health_result.data
        uw_class = data.get("underwriting_class_hint", "standard")
        health_score = float(data.get("composite_score", _CLASS_SCORES.get(uw_class, 55.0)))
        risk_scores.append({"source": "health_profile", "score": health_score, "uw_class": uw_class, "raw": data})
        if data.get("nicotine_confirmed"):
            risk_flags.append("health:nicotine_confirmed")
        if data.get("condition_flags"):
            risk_flags.append(f"health:conditions:{','.join(data['condition_flags'][:3])}")
    else:
        risk_scores.append({"source": "health_profile", "score": None})
        risk_flags.append("health_profile:unavailable")
        errors.append(f"health_profile unavailable: {health_result.error}")

    # ── Financial review / STOLI ──────────────────────────────────────────────
    if financial_result.success:
        data = financial_result.data
        stoli_score = float(data.get("stoli_risk_score", 0.0)) * 100.0
        risk_scores.append({"source": "financial_review", "score": stoli_score, "raw": data})
        if data.get("stoli_risk_level") in ("medium", "high"):
            risk_flags.append(f"stoli:{data['stoli_risk_level']}_risk")
        if data.get("income_multiple_flag"):
            risk_flags.append("financial:income_multiple_exceeded")
    else:
        risk_scores.append({"source": "financial_review", "score": None})
        risk_flags.append("financial_review:unavailable")
        errors.append(f"financial_review unavailable: {financial_result.error}")

    # ── Life policy history (informational only — failure does not block) ─────
    history_data = history_result.data if history_result.success else {}
    if history_result.success:
        if history_data.get("lapse_count", 0) >= 2:
            risk_flags.append(f"history:multiple_lapses:{history_data['lapse_count']}")
        if history_data.get("replacement_flag"):
            risk_flags.append("history:replacement_policy")
        if history_data.get("mib_history_flags"):
            risk_flags.append("history:mib_prior_disclosures")

    composite = _compute_composite_score(risk_scores)

    _status = "degraded" if errors else "success"
    workflow_node_duration.labels(node="risk_scorer", status=_status).observe(
        time.perf_counter() - _t0
    )
    log.info(
        "risk_scoring_complete",
        composite_score=composite,
        flags=risk_flags,
        unavailable_count=len([s for s in risk_scores if s.get("score") is None]),
    )

    return {
        "current_node": "risk_scorer",
        "risk_scores": risk_scores,
        "composite_risk_score": composite,
        "risk_flags": risk_flags,
        "errors": errors,
        "audit_trail": [make_audit_entry(
            node="risk_scorer",
            actor="system",
            action="risk_scoring_complete",
            metadata={
                "composite_score": composite,
                "flags": risk_flags,
                "tools_succeeded": len([s for s in risk_scores if s.get("score") is not None]),
                "tools_failed": len([s for s in risk_scores if s.get("score") is None]),
                "life_history_available": history_result.success,
                "life_history_summary": {
                    "lapse_count": history_data.get("lapse_count", 0),
                    "replacement_flag": history_data.get("replacement_flag", False),
                    "total_in_force": history_data.get("total_in_force_face_amount", 0),
                },
            },
        )],
    }
