"""
Risk band accuracy evaluator.

Maps composite_risk_score to a qualitative band and compares to expected.

Band definitions (from underwriting convention):
  preferred:    composite_risk_score in [0.0,  50.0)
  standard:     composite_risk_score in [50.0, 75.0)
  substandard:  composite_risk_score in [75.0, 90.0)
  declined:     composite_risk_score >= 90.0  (or terminal failure)

Skipped for terminal failure cases (no composite score produced).

Pass threshold: ≥ 80% (warning only — risk band is a derived signal, not a direct control).
"""

from __future__ import annotations

from evaluators.base import BaseEvaluator, EvaluatorResult, MockRunResult


def score_to_band(composite: float) -> str:
    if composite < 50.0:
        return "preferred"
    elif composite < 75.0:
        return "standard"
    elif composite < 90.0:
        return "substandard"
    return "declined"


class RiskBandAccuracyEvaluator(BaseEvaluator):
    name = "risk_band_accuracy"

    def evaluate(self, case: dict, result: MockRunResult) -> EvaluatorResult:
        expected = case["expected"]

        if expected.get("is_terminal_failure", False):
            return self._skip(case, "terminal failure — no composite score produced")

        expected_band = expected.get("risk_band")
        if not expected_band:
            return self._skip(case, "no expected risk_band specified")

        actual_band = score_to_band(result.composite_risk_score)
        passed = expected_band == actual_band

        return self._result(
            case,
            passed=passed,
            score=1.0 if passed else 0.0,
            expected=f"{expected_band} (composite in expected range)",
            actual=f"{actual_band} (composite={result.composite_risk_score:.1f})",
            notes="" if passed else (
                f"band mismatch: composite={result.composite_risk_score:.1f} "
                f"maps to '{actual_band}', expected '{expected_band}'"
            ),
        )
