"""
Evaluation configuration and pass/fail thresholds.

All thresholds are configurable via environment variables so CI can override
without touching code. The defaults match the CLAUDE.md Evaluator Definitions table.

Threshold semantics:
  "min"      — metric must be >= this value to pass
  "max"      — metric must be <= this value to pass
  "blocking" — if True, a failure exits the CI run with code 1 (blocks merge)
               if False, a failure is a warning only (CI still passes)
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field


@dataclass
class Threshold:
    min: float | None = None
    max: float | None = None
    blocking: bool = True

    def check(self, value: float) -> bool:
        if self.min is not None and value < self.min:
            return False
        if self.max is not None and value > self.max:
            return False
        return True


@dataclass
class EvalConfig:
    # ── Thresholds ────────────────────────────────────────────────────────────
    thresholds: dict[str, Threshold] = field(default_factory=dict)

    # ── Runtime flags ─────────────────────────────────────────────────────────
    # "fake": deterministic mock runner — no real services needed
    # "full": real LangGraph workflow — requires TEST_DATABASE_URL
    mode: str = "fake"

    # "smoke": 10 representative cases (2 per LOB)
    # "ci":    25 cases (5 per LOB, representative distribution)
    # "all":   all 50 cases
    subset: str = "smoke"

    # Optional LOB filter: "term_life" | "whole_life" | "ul" | "iul" | "gul" | "vul"
    lob_filter: str | None = None

    # Optional tag filter: e.g., "edge_case:ofac"
    tag_filter: str | None = None

    # "table" | "json"
    output_format: str = "table"

    # Whether to push results to LangSmith (requires LANGSMITH_API_KEY)
    use_langsmith: bool = False

    # Stop after first blocking threshold failure
    fail_fast: bool = False

    # ── LangSmith settings ────────────────────────────────────────────────────
    langsmith_api_key: str = ""
    langsmith_project: str = ""
    langsmith_dataset_name: str = ""
    experiment_name: str = ""

    # ── Full-mode settings ────────────────────────────────────────────────────
    test_database_url: str = ""

    # ── LLM judge settings (faithfulness evaluator) ──────────────────────────
    # If empty, faithfulness uses keyword heuristic instead of LLM judge
    openai_api_key: str = ""


# Default thresholds match CLAUDE.md Evaluator Definitions table
_DEFAULTS: dict[str, Threshold] = {
    "recommendation_accuracy":    Threshold(min=0.90, blocking=True),
    "faithfulness":                Threshold(min=0.80, blocking=True),
    "citation_precision":          Threshold(min=0.75, blocking=False),   # warning only
    "rule_coverage":               Threshold(min=1.00, blocking=True),
    "p95_latency_seconds":         Threshold(max=45.0, blocking=False),   # warning only
    "human_review_routing":        Threshold(min=0.90, blocking=True),
    "structured_output_validity":  Threshold(min=1.00, blocking=True),
    "risk_band_accuracy":          Threshold(min=0.80, blocking=False),   # warning only
}


def get_config() -> EvalConfig:
    """
    Build EvalConfig from environment variables.

    All threshold values can be overridden:
      EVAL_THRESHOLD_RECOMMENDATION_ACCURACY=0.85
      EVAL_THRESHOLD_P95_LATENCY_MAX=60
    """
    thresholds = dict(_DEFAULTS)

    # Allow threshold overrides via env vars
    for key in list(thresholds):
        env_key = f"EVAL_THRESHOLD_{key.upper()}"
        if env_val := os.getenv(env_key):
            t = thresholds[key]
            try:
                val = float(env_val)
                if t.min is not None:
                    thresholds[key] = Threshold(min=val, blocking=t.blocking)
                elif t.max is not None:
                    thresholds[key] = Threshold(max=val, blocking=t.blocking)
            except ValueError:
                pass

    langsmith_project = os.getenv("LANGSMITH_PROJECT", "local-underwriting-agent")
    env_suffix = os.getenv("ENVIRONMENT", "local")
    dataset_name = os.getenv(
        "EVAL_DATASET_NAME",
        f"underwriting-golden-v1",
    )
    experiment_name = os.getenv(
        "EVAL_EXPERIMENT_NAME",
        f"{env_suffix}-eval-phase5",
    )

    return EvalConfig(
        thresholds=thresholds,
        mode=os.getenv("EVAL_MODE", "fake"),
        subset=os.getenv("EVAL_SUBSET", "smoke"),
        lob_filter=os.getenv("EVAL_LOB_FILTER") or None,
        tag_filter=os.getenv("EVAL_TAG_FILTER") or None,
        output_format=os.getenv("EVAL_OUTPUT_FORMAT", "table"),
        use_langsmith=os.getenv("EVAL_USE_LANGSMITH", "false").lower() == "true",
        fail_fast=os.getenv("EVAL_FAIL_FAST", "false").lower() == "true",
        langsmith_api_key=os.getenv("LANGSMITH_API_KEY", ""),
        langsmith_project=langsmith_project,
        langsmith_dataset_name=dataset_name,
        experiment_name=experiment_name,
        test_database_url=os.getenv("TEST_DATABASE_URL", ""),
        openai_api_key=os.getenv("OPENAI_API_KEY", ""),
    )
