"""
Golden dataset loader and filter utilities.

Loads golden_cases.json, validates each case schema, and applies filters
for LOB, tag, and subset size (smoke / ci / full).

Subset definitions:
  smoke (10 cases)  — 2 per LOB; fastest possible sanity check
  ci    (25 cases)  — 5 per LOB; representative distribution for pre-merge gate
  all   (50 cases)  — complete suite; nightly or manual full run

Cases tagged "eval_tier:smoke" are included in the smoke subset.
Cases tagged "eval_tier:ci" are included in the ci subset (smoke cases also qualify).
All cases are included in the "all" subset.
"""

from __future__ import annotations

import json
import pathlib
from typing import Any

_DATASETS_DIR = pathlib.Path(__file__).parent / "datasets"
_GOLDEN_CASES_PATH = _DATASETS_DIR / "golden_cases.json"

_REQUIRED_CASE_KEYS = {"id", "schema_version", "case_name", "tags", "input", "expected"}
_REQUIRED_INPUT_KEYS = {"applicant", "coverage_request"}
_REQUIRED_APPLICANT_KEYS = {"applicant_id", "name"}
_REQUIRED_COVERAGE_KEYS = {"line_of_business", "face_amount", "effective_date"}
_REQUIRED_EXPECTED_KEYS = {
    "recommendation",
    "human_review_required",
    "confidence_min",
    "is_terminal_failure",
}

_VALID_LOBS = {"term_life", "whole_life", "ul", "iul", "gul", "vul"}
_VALID_RECOMMENDATIONS = {"approve", "decline", "refer", ""}


class DatasetValidationError(Exception):
    pass


def _validate_case(case: dict[str, Any], idx: int) -> None:
    missing = _REQUIRED_CASE_KEYS - set(case)
    if missing:
        raise DatasetValidationError(
            f"Case[{idx}] (id={case.get('id', '?')}) missing keys: {missing}"
        )

    inp = case.get("input", {})
    missing_inp = _REQUIRED_INPUT_KEYS - set(inp)
    if missing_inp:
        raise DatasetValidationError(f"Case {case['id']} input missing: {missing_inp}")

    applicant = inp.get("applicant", {})
    missing_app = _REQUIRED_APPLICANT_KEYS - set(applicant)
    if missing_app:
        raise DatasetValidationError(f"Case {case['id']} applicant missing: {missing_app}")

    coverage = inp.get("coverage_request", {})
    missing_cov = _REQUIRED_COVERAGE_KEYS - set(coverage)
    if missing_cov:
        raise DatasetValidationError(f"Case {case['id']} coverage_request missing: {missing_cov}")

    if coverage.get("line_of_business") not in _VALID_LOBS:
        raise DatasetValidationError(
            f"Case {case['id']} has invalid line_of_business: "
            f"{coverage.get('line_of_business')!r}"
        )

    expected = case.get("expected", {})
    missing_exp = _REQUIRED_EXPECTED_KEYS - set(expected)
    if missing_exp:
        raise DatasetValidationError(f"Case {case['id']} expected missing: {missing_exp}")

    if expected.get("recommendation") not in _VALID_RECOMMENDATIONS:
        raise DatasetValidationError(
            f"Case {case['id']} has invalid expected recommendation: "
            f"{expected.get('recommendation')!r}"
        )


def load_golden_cases(path: pathlib.Path | None = None) -> list[dict[str, Any]]:
    """Load and validate all golden cases from the dataset file."""
    p = path or _GOLDEN_CASES_PATH
    if not p.exists():
        raise FileNotFoundError(f"Golden dataset not found at {p}")

    with p.open() as f:
        raw = json.load(f)

    if not isinstance(raw, list):
        raise DatasetValidationError("golden_cases.json must be a JSON array at the top level")

    for idx, case in enumerate(raw):
        _validate_case(case, idx)

    return raw


def filter_cases(
    cases: list[dict[str, Any]],
    *,
    subset: str = "all",
    lob: str | None = None,
    tag: str | None = None,
) -> list[dict[str, Any]]:
    """
    Apply subset, LOB, and tag filters.

    subset:
      "smoke" — cases tagged "eval_tier:smoke" only
      "ci"    — cases tagged "eval_tier:smoke" or "eval_tier:ci"
      "all"   — all cases (default)
    """
    result = list(cases)

    # Subset filter
    if subset == "smoke":
        result = [c for c in result if "eval_tier:smoke" in c.get("tags", [])]
    elif subset == "ci":
        result = [
            c for c in result
            if "eval_tier:smoke" in c.get("tags", [])
            or "eval_tier:ci" in c.get("tags", [])
        ]
    # "all" passes all through

    # LOB filter
    if lob:
        result = [
            c for c in result
            if c["input"]["coverage_request"]["line_of_business"] == lob
        ]

    # Tag filter
    if tag:
        result = [c for c in result if tag in c.get("tags", [])]

    return result


def cases_by_lob(cases: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Group cases by line of business."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for case in cases:
        lob = case["input"]["coverage_request"]["line_of_business"]
        groups.setdefault(lob, []).append(case)
    return groups


def dataset_summary(cases: list[dict[str, Any]]) -> dict[str, Any]:
    """Return a summary of the loaded dataset for reporting."""
    lob_dist: dict[str, int] = {}
    rec_dist: dict[str, int] = {}
    terminal_count = 0

    for c in cases:
        lob = c["input"]["coverage_request"]["line_of_business"]
        rec = c["expected"].get("recommendation", "")
        is_terminal = c["expected"].get("is_terminal_failure", False)

        lob_dist[lob] = lob_dist.get(lob, 0) + 1
        if is_terminal:
            rec_dist["terminal_failure"] = rec_dist.get("terminal_failure", 0) + 1
            terminal_count += 1
        else:
            rec_dist[rec] = rec_dist.get(rec, 0) + 1

    return {
        "total": len(cases),
        "by_lob": lob_dist,
        "by_recommendation": rec_dist,
        "terminal_failure_count": terminal_count,
    }
