"""
Optional LangSmith integration for the evaluation harness.

When LANGSMITH_API_KEY is not set (or use_langsmith=False), this module
operates as a no-op — all methods succeed silently. This keeps the eval
runner functional in environments without LangSmith access.

When the API key is present:
  - Creates or reuses a LangSmith dataset named by EVAL_DATASET_NAME
  - Logs each case result as a LangSmith run with evaluator scores
  - Creates an experiment record grouping all runs under EVAL_EXPERIMENT_NAME

LangSmith project naming follows the CLAUDE.md convention:
  {env}-underwriting-{component}
  e.g., "ci-underwriting-evals", "prod-underwriting-agent"

Why LangSmith over a custom dashboard:
  LangSmith stores the full input/output/trace for every eval run, enabling:
  - Side-by-side comparison across experiments (did the last code change help?)
  - Root-cause analysis on failing cases (inspect the full workflow trace)
  - Dataset versioning (add new cases without rerunning old ones)
  Prometheus/Grafana can handle online monitoring; LangSmith handles the
  offline eval story where trace inspection is critical.
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

from evaluators.base import EvaluatorResult, MockRunResult


class LangSmithEvalClient:
    """
    Thin wrapper around the langsmith SDK.
    Instantiating with no API key produces a no-op client.
    """

    def __init__(
        self,
        api_key: str = "",
        project: str = "local-underwriting-evals",
        dataset_name: str = "underwriting-golden-v1",
        experiment_name: str = "",
    ) -> None:
        self._project = project
        self._dataset_name = dataset_name
        self._experiment_name = experiment_name or f"eval-{datetime.datetime.now(datetime.UTC).strftime('%Y%m%dT%H%M%S')}"
        self._client: Any = None
        self._dataset_id: str | None = None

        if api_key:
            try:
                from langsmith import Client  # type: ignore[import]
                self._client = Client(api_key=api_key)
            except ImportError:
                # langsmith package not installed — degrade gracefully
                self._client = None

    @property
    def enabled(self) -> bool:
        return self._client is not None

    def ensure_dataset(self, cases: list[dict]) -> str | None:
        """Create the LangSmith dataset if it doesn't exist; return dataset_id."""
        if not self.enabled:
            return None

        try:
            # Check if dataset already exists
            datasets = list(self._client.list_datasets(dataset_name=self._dataset_name))
            if datasets:
                self._dataset_id = str(datasets[0].id)
                return self._dataset_id

            # Create new dataset and upload examples
            dataset = self._client.create_dataset(
                dataset_name=self._dataset_name,
                description="AI Underwriting Assistant — golden evaluation cases v1",
            )
            self._dataset_id = str(dataset.id)

            # Upload examples (input/output pairs)
            examples = []
            for case in cases:
                examples.append({
                    "inputs": case["input"],
                    "outputs": case["expected"],
                    "metadata": {
                        "case_id": case["id"],
                        "case_name": case["case_name"],
                        "tags": case["tags"],
                    },
                })
            self._client.create_examples(
                dataset_id=self._dataset_id,
                inputs=[e["inputs"] for e in examples],
                outputs=[e["outputs"] for e in examples],
                metadata=[e["metadata"] for e in examples],
            )
            return self._dataset_id

        except Exception as exc:
            print(f"[LangSmith] dataset upload failed: {exc}")
            return None

    def log_case_result(
        self,
        case: dict,
        run_result: MockRunResult,
        eval_results: list[EvaluatorResult],
    ) -> None:
        """Log a single case evaluation result as a LangSmith run."""
        if not self.enabled:
            return

        try:
            feedback = {r.evaluator: r.score for r in eval_results if r.score is not None}

            # Extract LOB and other routing tags from case tags list
            lob = next(
                (t.split(":", 1)[1] for t in case.get("tags", []) if t.startswith("lob:")),
                "unknown",
            )
            scenario = next(
                (t.split(":", 1)[1] for t in case.get("tags", []) if t.startswith("scenario:")),
                "unknown",
            )

            run_id = str(uuid.uuid4())
            self._client.create_run(
                id=run_id,
                name=f"eval-{case['id']}",
                run_type="chain",
                project_name=self._project,
                inputs=case["input"],
                outputs={
                    "recommendation": run_result.recommendation,
                    "confidence_score": run_result.confidence_score,
                    "composite_risk_score": run_result.composite_risk_score,
                    "human_review_required": run_result.human_review_required,
                    "failure_reason": run_result.failure_reason,
                    "reasoning_narrative": (run_result.reasoning_narrative or "")[:500],
                },
                extra={
                    "metadata": {
                        # Required by CLAUDE.md trace tags
                        "lob": lob,
                        "recommendation": run_result.recommendation,
                        "workflow_version": "5.0.0",
                        "environment": "eval",
                        # Eval harness metadata
                        "case_id": case["id"],
                        "case_name": case["case_name"],
                        "scenario": scenario,
                        "tags": case["tags"],
                        "experiment": self._experiment_name,
                        "dataset": self._dataset_name,
                        # Run correlation fields — null in eval mode (no live run_id/user_id)
                        "run_id": getattr(run_result, "run_id", None),
                        "application_id": getattr(run_result, "application_id", None),
                        "user_id": None,
                    }
                },
                tags=[
                    f"lob:{lob}",
                    f"recommendation:{run_result.recommendation or 'failed'}",
                    f"scenario:{scenario}",
                    f"env:eval",
                ],
                end_time=datetime.datetime.now(datetime.UTC),
            )

            # Log evaluator scores as LangSmith feedback (enables score dashboards)
            for evaluator_name, score in feedback.items():
                self._client.create_feedback(
                    run_id=run_id,
                    key=evaluator_name,
                    score=score,
                )

        except Exception as exc:
            # LangSmith failures must never block eval reporting
            print(f"[LangSmith] failed to log case {case['id']}: {exc}")

    def log_experiment_summary(self, summary: dict[str, Any]) -> None:
        """Log a summary tag/note for this experiment."""
        if not self.enabled:
            return
        try:
            # LangSmith doesn't have a direct "experiment summary" endpoint;
            # log it as metadata on a synthetic summary run.
            self._client.create_run(
                name=f"eval-summary-{self._experiment_name}",
                run_type="chain",
                project_name=self._project,
                inputs={"experiment": self._experiment_name},
                outputs=summary,
                extra={"metadata": {"is_eval_summary": True}},
                end_time=datetime.datetime.now(datetime.UTC),
            )
        except Exception as exc:
            print(f"[LangSmith] failed to log summary: {exc}")
