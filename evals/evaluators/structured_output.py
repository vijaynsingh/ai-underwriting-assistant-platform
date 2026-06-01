"""
Structured output validity evaluator.

Verifies that the workflow output conforms to the expected schema:
  - recommendation is one of the valid values (non-empty for non-terminal cases)
  - confidence_score is in [0.0, 1.0]
  - composite_risk_score is in [0.0, 100.0]
  - failure_reason is a known classification (not a raw exception message)

For terminal failure cases: verifies that failure_reason is a known category.

Pass threshold: 100% (blocking) — any schema violation is a bug.
"""

from __future__ import annotations

from evaluators.base import BaseEvaluator, EvaluatorResult, MockRunResult

_VALID_RECOMMENDATIONS = {"approve", "decline", "refer", ""}
_VALID_FAILURE_REASONS = {
    "",
    "ofac_hit",
    "external_api_unavailable",
    "database_unavailable",
    "llm_unavailable",
    "validation_failed",
    "unknown",
}


class StructuredOutputValidityEvaluator(BaseEvaluator):
    name = "structured_output_validity"

    def evaluate(self, case: dict, result: MockRunResult) -> EvaluatorResult:
        violations: list[str] = []
        expected = case["expected"]
        is_terminal = expected.get("is_terminal_failure", False)

        # recommendation must be a valid value
        if result.recommendation not in _VALID_RECOMMENDATIONS:
            violations.append(f"recommendation={result.recommendation!r} is not valid")

        # non-terminal cases must have a non-empty recommendation
        if not is_terminal and not result.recommendation:
            violations.append("recommendation is empty on a non-terminal case")

        # confidence_score must be in [0.0, 1.0]
        if not is_terminal:
            if not (0.0 <= result.confidence_score <= 1.0):
                violations.append(
                    f"confidence_score={result.confidence_score} out of range [0.0, 1.0]"
                )

        # composite_risk_score must be in [0.0, 100.0]
        if not is_terminal:
            if not (0.0 <= result.composite_risk_score <= 100.0):
                violations.append(
                    f"composite_risk_score={result.composite_risk_score} out of range [0.0, 100.0]"
                )

        # failure_reason must be a known classification (never a raw exception)
        if result.failure_reason not in _VALID_FAILURE_REASONS:
            violations.append(
                f"failure_reason={result.failure_reason!r} is not a known classification"
            )

        # status must be one of the expected values
        valid_statuses = {"complete", "pending_human_review", "failed"}
        if result.status not in valid_statuses:
            violations.append(f"status={result.status!r} is not valid")

        passed = len(violations) == 0
        return self._result(
            case,
            passed=passed,
            score=1.0 if passed else 0.0,
            expected="valid schema",
            actual=violations if violations else "valid",
            notes="; ".join(violations) if violations else "",
        )
