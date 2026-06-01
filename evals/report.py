"""
Evaluation report generator.

Aggregates per-case EvaluatorResults into per-evaluator aggregate scores,
applies pass/fail thresholds, and formats the result as either a console
table or JSON. The exit code for the CI gate comes from this module.

Table format:
  EVALUATOR                  PASS  FAIL  SKIP  SCORE    THRESHOLD  STATUS
  recommendation_accuracy      46     4     0  92.0%      90.0%    ✅ PASS
  human_review_routing         48     2     0  96.0%      90.0%    ✅ PASS
  structured_output_validity   50     0     0 100.0%     100.0%    ✅ PASS
  risk_band_accuracy           42     8     0  84.0%      80.0%    ⚠  WARN
  faithfulness                 43     7     0  86.0%      80.0%    ✅ PASS
  citation_precision            0     0    50   N/A       75.0%    ⊘ SKIP
  rule_coverage                 0     0    50   N/A      100.0%    ⊘ SKIP
  latency (p95)                 —     —     —   0.003s    45.0s    ✅ PASS
  ─────────────────────────────────────────────────────────────────────────
  OVERALL                                                           ✅ PASS
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from config import EvalConfig, Threshold
from evaluators.base import EvaluatorResult
from evaluators.latency import P95_LATENCY_THRESHOLD_SECONDS, compute_p95


@dataclass
class AggregateResult:
    evaluator: str
    pass_count: int = 0
    fail_count: int = 0
    skip_count: int = 0
    scores: list[float] = field(default_factory=list)
    failures: list[dict[str, Any]] = field(default_factory=list)

    @property
    def total_applicable(self) -> int:
        return self.pass_count + self.fail_count

    @property
    def aggregate_score(self) -> float | None:
        if not self.scores:
            return None
        return sum(self.scores) / len(self.scores)

    @property
    def pass_rate(self) -> float | None:
        if self.total_applicable == 0:
            return None
        return self.pass_count / self.total_applicable


def aggregate_results(
    all_results: list[EvaluatorResult],
) -> dict[str, AggregateResult]:
    """Group flat EvaluatorResult list into per-evaluator aggregates."""
    agg: dict[str, AggregateResult] = {}

    for r in all_results:
        if r.evaluator not in agg:
            agg[r.evaluator] = AggregateResult(evaluator=r.evaluator)
        a = agg[r.evaluator]

        if r.passed is None:
            a.skip_count += 1
        elif r.passed:
            a.pass_count += 1
            if r.score is not None:
                a.scores.append(r.score)
        else:
            a.fail_count += 1
            if r.score is not None:
                a.scores.append(r.score)
            a.failures.append({
                "case_id": r.case_id,
                "case_name": r.case_name,
                "expected": r.expected,
                "actual": r.actual,
                "notes": r.notes,
            })

    return agg


def check_thresholds(
    agg: dict[str, AggregateResult],
    thresholds: dict[str, Threshold],
    latency_results: list[EvaluatorResult],
) -> tuple[bool, list[str]]:
    """
    Returns (all_blocking_passed: bool, failure_messages: list[str]).

    Blocking failures cause exit code 1 in CI. Warning-only failures are
    included in the messages but don't affect the return value.
    """
    all_blocking_passed = True
    messages: list[str] = []

    for name, threshold in thresholds.items():
        # Special case: p95 latency is computed across all latency results
        if name == "p95_latency_seconds":
            p95 = compute_p95(latency_results)
            passed = threshold.check(p95)
            if not passed:
                msg = f"{'[FAIL]' if threshold.blocking else '[WARN]'} {name}: p95={p95:.3f}s > {threshold.max}s"
                messages.append(msg)
                if threshold.blocking:
                    all_blocking_passed = False
            continue

        a = agg.get(name)
        if a is None or a.total_applicable == 0:
            continue  # no applicable cases — skip threshold check

        score = a.pass_rate
        if score is None:
            continue

        passed = threshold.check(score)
        if not passed:
            label = "[FAIL]" if threshold.blocking else "[WARN]"
            thresh_val = threshold.min if threshold.min is not None else threshold.max
            msg = f"{label} {name}: {score*100:.1f}% {'<' if threshold.min else '>'} threshold {thresh_val*100:.1f}%"
            messages.append(msg)
            if threshold.blocking:
                all_blocking_passed = False

    return all_blocking_passed, messages


def format_table(
    agg: dict[str, AggregateResult],
    thresholds: dict[str, Threshold],
    latency_results: list[EvaluatorResult],
    cases_run: int,
    mode: str,
    subset: str,
) -> str:
    lines: list[str] = []
    w = 28

    lines.append(f"\n{'═' * 76}")
    lines.append(f"  AI UNDERWRITING EVAL SUITE — Phase 5")
    lines.append(f"  Mode: {mode} | Subset: {subset} | Cases: {cases_run}")
    lines.append(f"{'═' * 76}")
    lines.append(
        f"  {'EVALUATOR':<{w}} {'PASS':>4} {'FAIL':>4} {'SKIP':>4}  "
        f"{'SCORE':>7}  {'THRESHOLD':>9}  STATUS"
    )
    lines.append(f"  {'─' * 74}")

    ordering = [
        "recommendation_accuracy",
        "human_review_routing",
        "structured_output_validity",
        "risk_band_accuracy",
        "faithfulness",
        "citation_precision",
        "rule_coverage",
        "latency",
    ]
    # Include any evaluators not in the ordering list (future-proofing)
    extra = [k for k in agg if k not in ordering and k != "latency"]
    for name in ordering + extra:
        if name == "latency":
            p95 = compute_p95(latency_results)
            threshold = thresholds.get("p95_latency_seconds", Threshold(max=P95_LATENCY_THRESHOLD_SECONDS, blocking=False))
            passed = threshold.check(p95)
            thresh_str = f"{threshold.max:.0f}s"
            status = _status(passed, threshold.blocking, skipped=False)
            lines.append(
                f"  {'latency (p95)':<{w}} {'—':>4} {'—':>4} {'—':>4}  "
                f"{p95:>6.3f}s  {thresh_str:>9}  {status}"
            )
            continue

        a = agg.get(name)
        if a is None:
            continue

        threshold = thresholds.get(name, Threshold(min=0.0, blocking=False))
        score = a.pass_rate
        skipped = a.total_applicable == 0

        if skipped or score is None:
            score_str = "N/A"
            thresh_str = _thresh_str(threshold)
            status = "⊘ SKIP"
        else:
            score_str = f"{score*100:.1f}%"
            thresh_str = _thresh_str(threshold)
            passed = threshold.check(score)
            status = _status(passed, threshold.blocking, skipped=False)

        lines.append(
            f"  {name:<{w}} {a.pass_count:>4} {a.fail_count:>4} {a.skip_count:>4}  "
            f"{score_str:>7}  {thresh_str:>9}  {status}"
        )

    all_blocking_passed, failure_msgs = check_thresholds(agg, thresholds, latency_results)

    lines.append(f"  {'─' * 74}")
    if all_blocking_passed:
        overall_status = "✅ ALL BLOCKING THRESHOLDS PASSED"
    else:
        overall_status = "❌ ONE OR MORE BLOCKING THRESHOLDS FAILED"
    lines.append(f"  {'OVERALL':<{w + 18}}  {overall_status}")
    lines.append(f"{'═' * 76}")

    if failure_msgs:
        lines.append("")
        for msg in failure_msgs:
            lines.append(f"  {msg}")

    lines.append("")
    return "\n".join(lines)


def format_json(
    agg: dict[str, AggregateResult],
    thresholds: dict[str, Threshold],
    latency_results: list[EvaluatorResult],
    cases_run: int,
    mode: str,
    subset: str,
) -> str:
    all_blocking_passed, failure_msgs = check_thresholds(agg, thresholds, latency_results)
    p95 = compute_p95(latency_results)

    output: dict[str, Any] = {
        "meta": {"mode": mode, "subset": subset, "cases_run": cases_run},
        "overall_passed": all_blocking_passed,
        "evaluators": {},
        "p95_latency_seconds": p95,
        "failures": failure_msgs,
    }

    for name, a in agg.items():
        output["evaluators"][name] = {
            "pass": a.pass_count,
            "fail": a.fail_count,
            "skip": a.skip_count,
            "score": a.pass_rate,
            "failed_cases": a.failures[:10],  # cap for readability
        }

    return json.dumps(output, indent=2, default=str)


def _thresh_str(t: Threshold) -> str:
    if t.min is not None:
        return f"{t.min*100:.0f}%"
    if t.max is not None:
        return f"{t.max:.0f}s"
    return "N/A"


def _status(passed: bool, blocking: bool, skipped: bool) -> str:
    if skipped:
        return "⊘ SKIP"
    if passed:
        return "✅ PASS"
    return "❌ FAIL" if blocking else "⚠  WARN"
