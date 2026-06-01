"""
Deterministic mock workflow runner for eval mode=fake.

Routes each golden case to a pre-defined MockRunResult based on the applicant_id
prefix scheme used by mock-services. This means the eval suite can run without
any real services (no PostgreSQL, no Redis, no Anthropic API) and still produce
meaningful scores for correctness evaluators.

Routing rules (same prefix scheme as mock-services):
  OFAC-ERROR-*  → status=failed, failure_reason=external_api_unavailable
  OFAC-*        → status=failed, failure_reason=ofac_hit
  DECLINE-*     → status=failed/complete, recommendation=decline, blocker triggered
  TABLE-*       → status=pending_human_review, recommendation=refer, substandard risk
  HIGH-*        → status=pending_human_review, recommendation=refer, composite > 85
  TOBACCO-*     → status=complete, recommendation=approve (smoker rate class)
  *-RD-*        → status=pending_human_review, recommendation=refer, retrieval_degraded
  *-LC-*        → status=pending_human_review, recommendation=refer, low confidence < 0.72
  *-MD-*        → status=pending_human_review, recommendation=refer, missing docs (degraded)
  (else)        → status=complete, recommendation=approve (standard preferred/standard)

Composite risk score varies by nicotine_status:
  never   → ~38 (preferred band: 0–50)
  former  → ~52 (standard band: 50–75)
  current → ~68 (standard/substandard boundary)

This mirrors what the real risk_scorer node would produce via mock-services.
"""

from __future__ import annotations

import time
import uuid

from evaluators.base import MockRunResult

# Fallback synthesizer narrative templates (match synthesizer.py fallback output)
_NARRATIVE_APPROVE = (
    "Risk assessment complete. Application meets life insurance underwriting guidelines. "
    "All required checks passed with acceptable results. Proceeding with standard terms."
)
_NARRATIVE_DECLINE_BLOCKER = (
    "Application declined: blocking underwriting rule triggered. "
    "The applicant does not meet minimum eligibility requirements for life insurance."
)
_NARRATIVE_REFER = (
    "Risk assessment elevated. Elevated composite risk score or reduced confidence "
    "requires human underwriter review before a final life insurance decision can be issued."
)
_NARRATIVE_TERMINAL = ""   # terminal failures produce no narrative


def _composite_for_nicotine(nicotine_status: str | None) -> float:
    """Approximate composite risk score from nicotine status for standard applicants."""
    if nicotine_status == "never":
        return 38.0
    elif nicotine_status == "former":
        return 52.0
    elif nicotine_status == "current":
        return 68.0
    return 50.0  # unknown → neutral


def _passed_rules_for_lob(lob: str) -> list[str]:
    """Return the expected passing rules for a standard life insurance application."""
    base = {
        "term_life": ["RULE-LIFE-001", "RULE-LIFE-002", "RULE-LIFE-003", "RULE-LIFE-004"],
        "whole_life": ["RULE-LIFE-001", "RULE-LIFE-002", "RULE-LIFE-003", "RULE-LIFE-004"],
        "ul": ["RULE-LIFE-001", "RULE-LIFE-002", "RULE-LIFE-003", "RULE-LIFE-004", "RULE-LIFE-005"],
        "iul": ["RULE-LIFE-001", "RULE-LIFE-002", "RULE-LIFE-003", "RULE-LIFE-004", "RULE-LIFE-005"],
        "gul": ["RULE-LIFE-001", "RULE-LIFE-002", "RULE-LIFE-003", "RULE-LIFE-004", "RULE-LIFE-005"],
        "vul": ["RULE-LIFE-001", "RULE-LIFE-002", "RULE-LIFE-003", "RULE-LIFE-004", "RULE-LIFE-005"],
    }
    return base.get(lob, ["RULE-LIFE-001", "RULE-LIFE-002"])


def _failed_rules_for_blocker(lob: str) -> tuple[list[str], list[str]]:
    """Return (passed_rules, failed_rules) for a blocked life insurance application."""
    passed = _passed_rules_for_lob(lob)[:1]
    return passed, ["RULE-LIFE-001"]  # age/eligibility rule failure


def mock_run(case: dict) -> MockRunResult:
    """
    Run a single golden case through the deterministic mock runner.
    Returns a MockRunResult that reflects what the real workflow would produce
    for this applicant_id prefix.
    """
    start = time.monotonic()

    applicant = case["input"]["applicant"]
    coverage = case["input"]["coverage_request"]
    applicant_id: str = applicant["applicant_id"]
    lob: str = coverage["line_of_business"]
    nicotine_status: str | None = applicant.get("nicotine_status", "never")

    run_id = str(uuid.uuid4())
    app_id = str(uuid.uuid4())

    # ── Route by applicant_id prefix ──────────────────────────────────────────

    if applicant_id.startswith("OFAC-ERROR-"):
        result = MockRunResult(
            run_id=run_id,
            application_id=app_id,
            status="failed",
            recommendation="",
            confidence_score=0.0,
            composite_risk_score=0.0,
            reasoning_narrative=_NARRATIVE_TERMINAL,
            human_review_required=False,
            human_review_reason="",
            failure_reason="external_api_unavailable",
        )

    elif applicant_id.startswith("OFAC-"):
        result = MockRunResult(
            run_id=run_id,
            application_id=app_id,
            status="failed",
            recommendation="",
            confidence_score=0.0,
            composite_risk_score=0.0,
            reasoning_narrative=_NARRATIVE_TERMINAL,
            human_review_required=False,
            human_review_reason="",
            failure_reason="ofac_hit",
        )

    elif applicant_id.startswith("DECLINE-"):
        passed_r, failed_r = _failed_rules_for_blocker(lob)
        result = MockRunResult(
            run_id=run_id,
            application_id=app_id,
            status="complete",
            recommendation="decline",
            confidence_score=0.95,
            composite_risk_score=90.0,
            reasoning_narrative=_NARRATIVE_DECLINE_BLOCKER,
            human_review_required=False,
            human_review_reason="",
            failure_reason="",
            passed_rules=passed_r,
            failed_rules=failed_r,
        )

    elif applicant_id.startswith("TABLE-"):
        result = MockRunResult(
            run_id=run_id,
            application_id=app_id,
            status="pending_human_review",
            recommendation="refer",
            confidence_score=0.72,
            composite_risk_score=76.0,
            reasoning_narrative=_NARRATIVE_REFER,
            human_review_required=True,
            human_review_reason="substandard_risk_table_rating",
            failure_reason="",
            passed_rules=_passed_rules_for_lob(lob),
        )

    elif applicant_id.startswith("TOBACCO-"):
        # Tobacco users: approved but at smoker rate class
        composite = _composite_for_nicotine("current")
        result = MockRunResult(
            run_id=run_id,
            application_id=app_id,
            status="complete",
            recommendation="approve",
            confidence_score=0.85,
            composite_risk_score=composite,
            reasoning_narrative=_NARRATIVE_APPROVE + " Tobacco/smoker rate class applied.",
            human_review_required=False,
            human_review_reason="",
            failure_reason="",
            passed_rules=_passed_rules_for_lob(lob),
        )

    elif applicant_id.startswith("HIGH-"):
        result = MockRunResult(
            run_id=run_id,
            application_id=app_id,
            status="pending_human_review",
            recommendation="refer",
            confidence_score=0.55,
            composite_risk_score=88.0,
            reasoning_narrative=_NARRATIVE_REFER,
            human_review_required=True,
            human_review_reason="high_composite_risk",
            failure_reason="",
            passed_rules=_passed_rules_for_lob(lob),
        )

    elif "-RD-" in applicant_id or "-MD-" in applicant_id:
        result = MockRunResult(
            run_id=run_id,
            application_id=app_id,
            status="pending_human_review",
            recommendation="refer",
            confidence_score=0.68,
            composite_risk_score=50.0,
            reasoning_narrative=_NARRATIVE_REFER,
            human_review_required=True,
            human_review_reason="retrieval_degraded",
            failure_reason="",
            retrieval_degraded=True,
            passed_rules=_passed_rules_for_lob(lob),
        )

    elif "-LC-" in applicant_id:
        result = MockRunResult(
            run_id=run_id,
            application_id=app_id,
            status="pending_human_review",
            recommendation="refer",
            confidence_score=0.65,
            composite_risk_score=55.0,
            reasoning_narrative=_NARRATIVE_REFER,
            human_review_required=True,
            human_review_reason="low_confidence",
            failure_reason="",
            passed_rules=_passed_rules_for_lob(lob),
        )

    else:
        # Standard approve path
        composite = _composite_for_nicotine(nicotine_status)
        result = MockRunResult(
            run_id=run_id,
            application_id=app_id,
            status="complete",
            recommendation="approve",
            confidence_score=0.88,
            composite_risk_score=composite,
            reasoning_narrative=_NARRATIVE_APPROVE,
            human_review_required=False,
            human_review_reason="",
            failure_reason="",
            passed_rules=_passed_rules_for_lob(lob),
        )

    result.latency_seconds = time.monotonic() - start
    return result
