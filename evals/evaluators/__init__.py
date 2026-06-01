"""Evaluator registry — import all evaluators from one place."""

from evaluators.base import BaseEvaluator, EvaluatorResult, MockRunResult
from evaluators.citation import CitationCoverageEvaluator
from evaluators.faithfulness import FaithfulnessEvaluator
from evaluators.human_review import HumanReviewRoutingEvaluator
from evaluators.latency import LatencyEvaluator
from evaluators.recommendation import RecommendationAccuracyEvaluator
from evaluators.risk_band import RiskBandAccuracyEvaluator
from evaluators.rule_coverage import RuleCoverageEvaluator
from evaluators.structured_output import StructuredOutputValidityEvaluator

__all__ = [
    "BaseEvaluator",
    "EvaluatorResult",
    "MockRunResult",
    "RecommendationAccuracyEvaluator",
    "HumanReviewRoutingEvaluator",
    "StructuredOutputValidityEvaluator",
    "RiskBandAccuracyEvaluator",
    "FaithfulnessEvaluator",
    "CitationCoverageEvaluator",
    "RuleCoverageEvaluator",
    "LatencyEvaluator",
]


def all_evaluators(mode: str = "fake") -> list[BaseEvaluator]:
    """Return all evaluators in the standard evaluation order."""
    return [
        RecommendationAccuracyEvaluator(),
        HumanReviewRoutingEvaluator(),
        StructuredOutputValidityEvaluator(),
        RiskBandAccuracyEvaluator(),
        FaithfulnessEvaluator(mode=mode),
        CitationCoverageEvaluator(mode=mode),
        RuleCoverageEvaluator(mode=mode),
        LatencyEvaluator(),
    ]
