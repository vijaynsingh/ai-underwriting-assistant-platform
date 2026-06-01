"""
intake_validator node — validates the incoming application and screens OFAC.

Responsibilities:
  1. Validate required fields are present and within acceptable ranges
  2. Call OFAC screening
  3. Terminate immediately on OFAC hit or OFAC service failure

No retries: validation failures are final (invalid data does not become valid on retry).
OFAC terminal: per CLAUDE.md — cannot proceed without sanctions screening in a
regulated environment.
"""

from __future__ import annotations

import time
from typing import Any

import structlog

from underwriting_agent.tools.ofac import OFACClient
from underwriting_shared.metrics_registry import workflow_node_duration
from underwriting_shared.state import UnderwritingState, make_audit_entry

log = structlog.get_logger(__name__)

_VALID_LINES_OF_BUSINESS = {"term_life", "whole_life", "ul", "iul", "gul", "vul"}
_VALID_ROLES = {"underwriter", "senior_underwriter", "manager", "admin"}


def _validate_application(state: UnderwritingState) -> list[str]:
    errors: list[str] = []
    applicant = state["applicant"]
    coverage = state["coverage_request"]

    if not applicant.get("applicant_id"):
        errors.append("applicant_id is required")
    if not applicant.get("name"):
        errors.append("applicant.name is required")
    if not coverage.get("line_of_business"):
        errors.append("coverage_request.line_of_business is required")
    elif coverage["line_of_business"] not in _VALID_LINES_OF_BUSINESS:
        errors.append(f"unsupported line_of_business: {coverage['line_of_business']}")
    if not coverage.get("face_amount") or coverage["face_amount"] <= 0:
        errors.append("coverage_request.face_amount must be positive")
    if state["requesting_user_role"] not in _VALID_ROLES:
        errors.append(f"unauthorized role: {state['requesting_user_role']}")

    return errors


async def intake_validator_node(
    state: UnderwritingState,
    ofac_client: OFACClient,
) -> dict[str, Any]:
    log.info("node_enter", node="intake_validator", application_id=state["application_id"])
    _t0 = time.perf_counter()

    # Schema / business rule validation
    validation_errors = _validate_application(state)
    if validation_errors:
        log.warning("validation_failed", errors=validation_errors)
        workflow_node_duration.labels(node="intake_validator", status="failure").observe(
            time.perf_counter() - _t0
        )
        return {
            "current_node": "intake_validator",
            "errors": validation_errors,
            "failure_node": "intake_validator",
            "failure_reason": "validation_failed",
            "audit_trail": [make_audit_entry(
                node="intake_validator",
                actor=state["requesting_user_id"],
                action="validation_failed",
                metadata={"errors": validation_errors},
            )],
        }

    # OFAC screening
    applicant = state["applicant"]
    ofac_result = await ofac_client.screen(
        applicant_id=applicant["applicant_id"],
        name=applicant.get("name", ""),
        date_of_birth=applicant.get("dob", ""),
    )

    if not ofac_result.success:
        log.error("ofac_service_unavailable", error=ofac_result.error)
        workflow_node_duration.labels(node="intake_validator", status="failure").observe(
            time.perf_counter() - _t0
        )
        return {
            "current_node": "intake_validator",
            "errors": [f"OFAC service unavailable: {ofac_result.error}"],
            "failure_node": "intake_validator",
            "failure_reason": "external_api_unavailable",
            "audit_trail": [make_audit_entry(
                node="intake_validator",
                actor="system",
                action="ofac_service_failed",
                metadata={"error": ofac_result.error},
            )],
        }

    if ofac_result.data.get("match_found"):
        match_score = ofac_result.data.get("match_score", 0.0)
        log.error("ofac_match_found", match_score=match_score, applicant_id=applicant["applicant_id"])
        workflow_node_duration.labels(node="intake_validator", status="failure").observe(
            time.perf_counter() - _t0
        )
        return {
            "current_node": "intake_validator",
            "errors": ["OFAC sanctions match — application cannot proceed"],
            "failure_node": "intake_validator",
            "failure_reason": "ofac_hit",
            "audit_trail": [make_audit_entry(
                node="intake_validator",
                actor="system",
                action="ofac_match_found",
                metadata={"match_score": match_score, "matched_list": ofac_result.data.get("matched_list", "")},
            )],
        }

    workflow_node_duration.labels(node="intake_validator", status="success").observe(
        time.perf_counter() - _t0
    )
    log.info("intake_validation_passed", application_id=state["application_id"])
    return {
        "current_node": "intake_validator",
        "audit_trail": [make_audit_entry(
            node="intake_validator",
            actor=state["requesting_user_id"],
            action="intake_validation_passed",
            metadata={"ofac_screened_at": ofac_result.data.get("screened_at", "")},
        )],
    }
