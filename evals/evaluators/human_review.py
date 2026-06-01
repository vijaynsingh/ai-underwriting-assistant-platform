"""
Human review routing accuracy evaluator.

Checks whether human_review_required matches the expected value.
Skipped for terminal failure cases (workflow exits before the router runs).

Pass threshold: ≥ 90% (blocking).
"""

from __future__ import annotations

from evaluators.base import BaseEvaluator, EvaluatorResult, MockRunResult


class HumanReviewRoutingEvaluator(BaseEvaluator):
    name = "human_review_routing"

    def evaluate(self, case: dict, result: MockRunResult) -> EvaluatorResult:
        expected = case["expected"]

        # Terminal failures never reach the human_review_router node
        if expected.get("is_terminal_failure", False):
            return self._skip(case, "terminal failure — router node never reached")

        expected_hr = bool(expected.get("human_review_required", False))
        actual_hr = result.human_review_required
        passed = expected_hr == actual_hr

        notes = ""
        if not passed:
            if expected_hr and not actual_hr:
                notes = "human review was required but not triggered"
            else:
                notes = "human review triggered unexpectedly"

        return self._result(
            case,
            passed=passed,
            score=1.0 if passed else 0.0,
            expected=expected_hr,
            actual=actual_hr,
            notes=notes,
        )
