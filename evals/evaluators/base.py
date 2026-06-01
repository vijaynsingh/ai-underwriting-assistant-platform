"""
Shared types for the underwriting evaluation framework.

MockRunResult mirrors the relevant output fields of runner.RunResult, plus
eval-specific fields (retrieval_degraded, passed_rules, latency_seconds) that
the real RunResult doesn't surface directly. The mock runner populates these
deterministically; the full runner extracts them from the workflow state.

EvaluatorResult is the return type for every evaluator. `passed=None` means
the evaluator was skipped (not applicable for this case/mode combination).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class MockRunResult:
    """
    Deterministic workflow result used in fake eval mode and as the common
    type passed to evaluators in both fake and full mode.
    """
    run_id: str
    application_id: str
    status: str              # "complete" | "pending_human_review" | "failed"
    recommendation: str      # "approve" | "decline" | "refer" | ""
    confidence_score: float
    composite_risk_score: float
    reasoning_narrative: str
    suggested_conditions: list[str] = field(default_factory=list)
    human_review_required: bool = False
    human_review_reason: str = ""
    failure_reason: str = ""
    errors: list[str] = field(default_factory=list)
    retrieval_degraded: bool = False
    passed_rules: list[str] = field(default_factory=list)
    failed_rules: list[str] = field(default_factory=list)
    citation_ids: list[str] = field(default_factory=list)
    latency_seconds: float = 0.001


@dataclass
class EvaluatorResult:
    """
    Structured result from a single evaluator on a single golden case.

    score:  0.0–1.0 for numeric evaluators; None for skipped cases.
    passed: True/False for pass/fail; None when the evaluator is not applicable.
    """
    evaluator: str
    case_id: str
    case_name: str
    passed: bool | None        # None = skipped / not applicable
    score: float | None        # None = skipped
    expected: Any = None
    actual: Any = None
    notes: str = ""


class BaseEvaluator:
    """Abstract base class; all evaluators must implement evaluate()."""
    name: str = "base"

    def evaluate(self, case: dict, result: MockRunResult) -> EvaluatorResult:
        raise NotImplementedError

    def _skip(self, case: dict, reason: str) -> EvaluatorResult:
        return EvaluatorResult(
            evaluator=self.name,
            case_id=case["id"],
            case_name=case["case_name"],
            passed=None,
            score=None,
            notes=f"skipped: {reason}",
        )

    def _result(
        self,
        case: dict,
        passed: bool,
        score: float,
        expected: Any = None,
        actual: Any = None,
        notes: str = "",
    ) -> EvaluatorResult:
        return EvaluatorResult(
            evaluator=self.name,
            case_id=case["id"],
            case_name=case["case_name"],
            passed=passed,
            score=score,
            expected=expected,
            actual=actual,
            notes=notes,
        )
