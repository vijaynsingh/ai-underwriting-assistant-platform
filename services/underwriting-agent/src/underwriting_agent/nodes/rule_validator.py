"""
rule_validator node — evaluates underwriting rules against the application.

Calls the rules engine (internal service, backed by DB). Returns individual
rule results with pass/fail and severity. Identifies blocker rule failures.

Failure handling: 2 retries on DB errors. If unavailable after retries,
this is a terminal condition — we cannot determine if blocker rules are
violated in a regulated environment.
"""

from __future__ import annotations

import time
from typing import Any

import structlog

from underwriting_agent.tools.rules_validation import RulesValidationClient
from underwriting_shared.metrics_registry import workflow_node_duration
from underwriting_shared.state import UnderwritingState, make_audit_entry

log = structlog.get_logger(__name__)


async def rule_validator_node(
    state: UnderwritingState,
    rules_client: RulesValidationClient,
) -> dict[str, Any]:
    log.info("node_enter", node="rule_validator", application_id=state["application_id"])
    _t0 = time.perf_counter()

    # Extract policy history from risk_scorer audit metadata if available
    policy_history: dict = {}
    for entry in reversed(state.get("audit_trail", [])):
        if entry.get("node") == "risk_scorer":
            policy_history = entry.get("metadata", {}).get("policy_history", {})
            break

    result = await rules_client.validate(
        applicant=state["applicant"],
        coverage_request=state["coverage_request"],
        risk_scores=state["risk_scores"],
        policy_history=policy_history,
    )

    if not result.success:
        workflow_node_duration.labels(node="rule_validator", status="failure").observe(
            time.perf_counter() - _t0
        )
        log.error("rules_engine_unavailable", error=result.error)
        return {
            "current_node": "rule_validator",
            "errors": [f"Rules engine unavailable: {result.error}"],
            "failure_node": "rule_validator",
            "failure_reason": "database_unavailable",
            "audit_trail": [make_audit_entry(
                node="rule_validator",
                actor="system",
                action="rules_engine_failed",
                metadata={"error": result.error},
            )],
        }

    data = result.data
    rule_results: list[dict] = data.get("results", [])
    blocker_failed: bool = data.get("blocker_failed", False)
    warning_count: int = sum(1 for r in rule_results if r.get("severity") == "warning" and not r.get("passed"))

    failed_rules = [r["rule_id"] for r in rule_results if not r.get("passed")]
    _status = "blocker_failed" if blocker_failed else "success"
    workflow_node_duration.labels(node="rule_validator", status=_status).observe(
        time.perf_counter() - _t0
    )
    log.info(
        "rule_validation_complete",
        blocker_failed=blocker_failed,
        warning_count=warning_count,
        failed_rules=failed_rules,
    )

    return {
        "current_node": "rule_validator",
        "rule_results": rule_results,
        "blocker_rules_failed": blocker_failed,
        "warning_count": warning_count,
        "audit_trail": [make_audit_entry(
            node="rule_validator",
            actor="system",
            action="rule_validation_complete",
            metadata={
                "blocker_failed": blocker_failed,
                "warning_count": warning_count,
                "failed_rules": failed_rules,
                "total_rules": len(rule_results),
            },
        )],
    }
