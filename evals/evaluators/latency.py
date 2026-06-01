"""
Latency evaluator.

Tracks per-case execution time and computes p95 across all cases in the eval run.
The per-case `evaluate()` method records the raw latency; the aggregate p95 is
computed by the report module across all LatencyEvaluatorResult objects.

In fake mode, latency values are near 0 (mock runner has no real I/O).
In full mode, latency reflects real LangGraph workflow execution time.

Pass threshold: p95 ≤ 45 seconds (warning only — latency doesn't block correctness).
"""

from __future__ import annotations

import statistics

from evaluators.base import BaseEvaluator, EvaluatorResult, MockRunResult

# SLA from CLAUDE.md Evaluator Definitions table
P95_LATENCY_THRESHOLD_SECONDS = 45.0


class LatencyEvaluator(BaseEvaluator):
    name = "latency"

    def evaluate(self, case: dict, result: MockRunResult) -> EvaluatorResult:
        latency = result.latency_seconds
        # Per-case: passed = under threshold (same threshold used for p95 comparison)
        passed = latency <= P95_LATENCY_THRESHOLD_SECONDS

        return self._result(
            case,
            passed=passed,
            score=max(0.0, 1.0 - (latency / P95_LATENCY_THRESHOLD_SECONDS)),
            expected=f"<= {P95_LATENCY_THRESHOLD_SECONDS}s",
            actual=f"{latency:.3f}s",
            notes=f"per-case latency: {latency:.3f}s",
        )


def compute_p95(results: list[EvaluatorResult]) -> float:
    """Compute p95 latency from a list of LatencyEvaluatorResult objects."""
    latencies = []
    for r in results:
        if r.evaluator == "latency" and r.actual is not None:
            try:
                # actual is stored as "X.XXXs"
                val = float(str(r.actual).rstrip("s"))
                latencies.append(val)
            except (ValueError, AttributeError):
                pass

    if not latencies:
        return 0.0

    latencies.sort()
    idx = int(len(latencies) * 0.95)
    idx = min(idx, len(latencies) - 1)
    return latencies[idx]
