#!/usr/bin/env python3
"""
AI Underwriting Eval Runner — Phase 5

Runs the golden dataset through the underwriting workflow (fake or full mode)
and scores each case against the evaluator suite. Exits with code 0 if all
blocking thresholds pass, 1 if any blocking threshold fails, 2 on config error.

Usage (from repo root):
  # Default: fake mode, smoke subset (10 cases), no real services needed
  python evals/run_evals.py

  # Full suite in fake mode
  python evals/run_evals.py --subset all

  # Filter by LOB
  python evals/run_evals.py --subset all --lob term_life

  # Full mode (real LangGraph workflow — requires TEST_DATABASE_URL)
  python evals/run_evals.py --mode full --subset ci

  # Push results to LangSmith
  python evals/run_evals.py --mode full --subset all --langsmith

  # JSON output for CI machine parsing
  python evals/run_evals.py --output json --subset ci

  # Stop on first blocking failure
  python evals/run_evals.py --fail-fast

Exit codes:
  0  All blocking thresholds passed (or no blocking evaluators applicable)
  1  One or more blocking thresholds failed
  2  Configuration or dataset error
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time

# Allow running from project root: python evals/run_evals.py
_EVALS_DIR = os.path.dirname(os.path.abspath(__file__))
if _EVALS_DIR not in sys.path:
    sys.path.insert(0, _EVALS_DIR)

from config import get_config
from dataset_loader import DatasetValidationError, dataset_summary, filter_cases, load_golden_cases
from evaluators import all_evaluators
from evaluators.base import EvaluatorResult, MockRunResult
from evaluators.latency import compute_p95
from langsmith_client import LangSmithEvalClient
from mock_runner import mock_run
from report import (
    aggregate_results,
    check_thresholds,
    format_json,
    format_table,
)


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="AI Underwriting Evaluation Runner — Phase 5",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument(
        "--mode",
        choices=["fake", "full"],
        default=None,
        help="fake=deterministic mock runner (default), full=real LangGraph workflow",
    )
    p.add_argument(
        "--subset",
        choices=["smoke", "ci", "all"],
        default=None,
        help="smoke=10 cases, ci=25 cases, all=50 cases (default: smoke)",
    )
    p.add_argument(
        "--lob",
        choices=["term_life", "whole_life", "ul", "iul", "gul", "vul"],
        default=None,
        help="Filter to a single line of business",
    )
    p.add_argument(
        "--tag",
        default=None,
        help="Filter by tag (e.g., 'edge_case:ofac')",
    )
    p.add_argument(
        "--output",
        choices=["table", "json"],
        default=None,
        help="Output format: table (default) or json",
    )
    p.add_argument(
        "--langsmith",
        action="store_true",
        default=False,
        help="Enable LangSmith logging (requires LANGSMITH_API_KEY)",
    )
    p.add_argument(
        "--fail-fast",
        action="store_true",
        default=False,
        help="Stop after first blocking threshold failure",
    )
    p.add_argument(
        "--case-id",
        default=None,
        help="Run a single case by ID (e.g., 'case-01') — ignores subset/lob/tag filters",
    )
    return p.parse_args()


def _build_full_runner():
    """Lazily import run_workflow for full mode (requires underwriting-agent installed)."""
    try:
        from underwriting_agent.runner import RunRequest, RunResult, run_workflow  # type: ignore[import]
        from underwriting_agent.config import AgentSettings  # type: ignore[import]
        from underwriting_agent.db.session import make_engine  # type: ignore[import]
        from underwriting_shared.models import ApplicantProfile, CoverageRequest  # type: ignore[import]
        return run_workflow, RunRequest, AgentSettings, make_engine, ApplicantProfile, CoverageRequest
    except ImportError as exc:
        print(
            f"ERROR: --mode full requires underwriting-agent to be installed.\n"
            f"  Run: uv pip install -e ./services/underwriting-agent -e ./evals [full]\n"
            f"  Error: {exc}",
            file=sys.stderr,
        )
        sys.exit(2)


async def _run_full_case(
    case: dict,
    run_workflow,
    RunRequest,
    AgentSettings,
    make_engine,
    ApplicantProfile,
    CoverageRequest,
    db_url: str,
) -> MockRunResult:
    """Execute one case through the real LangGraph workflow and return a MockRunResult."""
    settings = AgentSettings(
        database_url=db_url,
        environment="local",
        openai_api_key=os.getenv("OPENAI_API_KEY", ""),
    )
    db_engine = make_engine(settings)

    applicant_data = case["input"]["applicant"]
    coverage_data = case["input"]["coverage_request"]
    applicant = ApplicantProfile(**applicant_data)
    coverage = CoverageRequest(**coverage_data)

    req = RunRequest(
        applicant=applicant,
        coverage_request=coverage,
        submitted_documents=case["input"].get("submitted_documents", []),
        requesting_user_id="eval-runner",
        requesting_user_role="underwriter",
        trace_id=f"eval-{case['id']}",
    )

    start = time.monotonic()
    try:
        result = await run_workflow(req=req, settings=settings, db_engine=db_engine)
        latency = time.monotonic() - start
        return MockRunResult(
            run_id=result.run_id,
            application_id=result.application_id,
            status=result.status,
            recommendation=result.recommendation,
            confidence_score=result.confidence_score,
            composite_risk_score=result.composite_risk_score,
            reasoning_narrative=result.reasoning_narrative,
            suggested_conditions=result.suggested_conditions,
            human_review_required=result.human_review_required,
            human_review_reason=result.human_review_reason,
            failure_reason=result.failure_reason,
            errors=result.errors,
            latency_seconds=latency,
        )
    finally:
        await db_engine.dispose()


def run_eval_suite(
    cases: list[dict],
    mode: str,
    config,
    langsmith_client: LangSmithEvalClient,
) -> tuple[list[EvaluatorResult], list[MockRunResult]]:
    """
    Run all cases through the selected runner and score with all evaluators.
    Returns (flat_results, run_results).
    """
    evaluators = all_evaluators(mode=mode)
    flat_results: list[EvaluatorResult] = []
    run_results: list[MockRunResult] = []

    if mode == "full":
        # Full mode: build components once, run async
        components = _build_full_runner()
        db_url = config.test_database_url
        if not db_url:
            print(
                "ERROR: --mode full requires TEST_DATABASE_URL to be set.",
                file=sys.stderr,
            )
            sys.exit(2)

        async def _run_all():
            for case in cases:
                result = await _run_full_case(case, *components, db_url=db_url)
                run_results.append(result)
                for ev in evaluators:
                    flat_results.append(ev.evaluate(case, result))
                langsmith_client.log_case_result(case, result, flat_results[-len(evaluators):])

        asyncio.run(_run_all())

    else:
        # Fake mode: synchronous, deterministic
        for i, case in enumerate(cases):
            result = mock_run(case)
            run_results.append(result)

            case_results = []
            for ev in evaluators:
                er = ev.evaluate(case, result)
                flat_results.append(er)
                case_results.append(er)

            langsmith_client.log_case_result(case, result, case_results)

            # Fail-fast: check blocking thresholds after each case
            if config.fail_fast:
                agg = aggregate_results(flat_results)
                latency_results = [r for r in flat_results if r.evaluator == "latency"]
                passed, msgs = check_thresholds(agg, config.thresholds, latency_results)
                if not passed:
                    print(f"\n[fail-fast] Blocking threshold failed after case {i + 1}/{len(cases)}")
                    for msg in msgs:
                        print(f"  {msg}")
                    break

    return flat_results, run_results


def main() -> None:
    args = _parse_args()
    config = get_config()

    # CLI args override env-var config
    if args.mode is not None:
        config.mode = args.mode
    if args.subset is not None:
        config.subset = args.subset
    if args.lob is not None:
        config.lob_filter = args.lob
    if args.tag is not None:
        config.tag_filter = args.tag
    if args.output is not None:
        config.output_format = args.output
    if args.langsmith:
        config.use_langsmith = True
    if args.fail_fast:
        config.fail_fast = True

    # ── Load dataset ──────────────────────────────────────────────────────────
    try:
        all_cases = load_golden_cases()
    except (FileNotFoundError, DatasetValidationError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(2)

    if args.case_id:
        cases = [c for c in all_cases if c["id"] == args.case_id]
        if not cases:
            print(f"ERROR: case '{args.case_id}' not found in dataset", file=sys.stderr)
            sys.exit(2)
    else:
        cases = filter_cases(
            all_cases,
            subset=config.subset,
            lob=config.lob_filter,
            tag=config.tag_filter,
        )

    if not cases:
        print("WARNING: no cases matched the specified filters — nothing to run")
        sys.exit(0)

    # ── Print run header ──────────────────────────────────────────────────────
    summary = dataset_summary(cases)
    if config.output_format == "table":
        print(f"\nLoaded {summary['total']} cases | LOB: {summary['by_lob']} | Rec: {summary['by_recommendation']}")
        print(f"Mode: {config.mode} | Subset: {config.subset}\n")

    # ── LangSmith setup ───────────────────────────────────────────────────────
    ls_client = LangSmithEvalClient(
        api_key=config.langsmith_api_key if config.use_langsmith else "",
        project=config.langsmith_project,
        dataset_name=config.langsmith_dataset_name,
        experiment_name=config.experiment_name,
    )
    if ls_client.enabled:
        ls_client.ensure_dataset(all_cases)

    # ── Run evaluations ───────────────────────────────────────────────────────
    suite_start = time.monotonic()
    flat_results, run_results = run_eval_suite(cases, config.mode, config, ls_client)
    suite_duration = time.monotonic() - suite_start

    # ── Aggregate and report ──────────────────────────────────────────────────
    agg = aggregate_results(flat_results)
    latency_results = [r for r in flat_results if r.evaluator == "latency"]

    if config.output_format == "json":
        print(format_json(agg, config.thresholds, latency_results, len(cases), config.mode, config.subset))
    else:
        print(format_table(agg, config.thresholds, latency_results, len(cases), config.mode, config.subset))
        print(f"  Total eval time: {suite_duration:.2f}s\n")

    # ── LangSmith summary ─────────────────────────────────────────────────────
    all_passed, _ = check_thresholds(agg, config.thresholds, latency_results)
    ls_client.log_experiment_summary({
        "cases_run": len(cases),
        "all_blocking_passed": all_passed,
        "mode": config.mode,
        "subset": config.subset,
        "duration_seconds": round(suite_duration, 2),
    })

    # ── Exit code ─────────────────────────────────────────────────────────────
    sys.exit(0 if all_passed else 1)


if __name__ == "__main__":
    main()
