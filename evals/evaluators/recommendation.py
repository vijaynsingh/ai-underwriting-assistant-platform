"""
Recommendation accuracy evaluator.

For normal cases: exact match on recommendation ("approve" | "decline" | "refer").
For terminal failure cases: exact match on failure_reason instead of recommendation,
because the workflow exits before synthesis produces a recommendation value.

Pass threshold: ≥ 90% (blocking).
"""

from __future__ import annotations

from evaluators.base import BaseEvaluator, EvaluatorResult, MockRunResult


class RecommendationAccuracyEvaluator(BaseEvaluator):
    name = "recommendation_accuracy"

    def evaluate(self, case: dict, result: MockRunResult) -> EvaluatorResult:
        expected = case["expected"]

        if expected.get("is_terminal_failure", False):
            # OFAC hits and hard service failures exit before synthesis —
            # compare failure_reason rather than recommendation.
            expected_failure = expected.get("failure_reason") or ""
            actual_failure = result.failure_reason
            passed = expected_failure == actual_failure
            return self._result(
                case,
                passed=passed,
                score=1.0 if passed else 0.0,
                expected=f"failure:{expected_failure}",
                actual=f"failure:{actual_failure}",
                notes="terminal failure case — evaluating failure_reason, not recommendation",
            )

        expected_rec = expected.get("recommendation", "")
        actual_rec = result.recommendation
        passed = expected_rec == actual_rec

        notes = ""
        if not passed:
            notes = f"wrong recommendation: got '{actual_rec}', expected '{expected_rec}'"

        return self._result(
            case,
            passed=passed,
            score=1.0 if passed else 0.0,
            expected=expected_rec,
            actual=actual_rec,
            notes=notes,
        )
