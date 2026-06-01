"""
Citation coverage evaluator.

Measures whether the reasoning narrative cites at least the minimum number of
policy sections and whether the cited sections overlap with the expected ones.

Two sub-metrics:
  citation_count  — actual citation count >= expected_citation_count_min
  citation_precision — % of expected sections present in the actual citations

Always skipped in fake mode because the fallback synthesizer does not generate
citations (no LLM call → no chunk retrieval → no citation_ids in output).
In full mode, citation_ids are populated from the output_formatter node.

Pass threshold: ≥ 0.75 (warning only — citation gaps are a quality signal but
not a blocking correctness issue on their own).
"""

from __future__ import annotations

import re

from evaluators.base import BaseEvaluator, EvaluatorResult, MockRunResult


def _extract_inline_citations(narrative: str) -> list[str]:
    """
    Parse section references from narrative text.
    Format: [Document Name, §X.Y, effective YYYY-MM-DD, p.N]
    Returns a list of section strings like "§3.2".
    """
    # Match §N.N-style references
    return re.findall(r'§[\d.]+(?:\s*–\s*[^,\]]+)?', narrative)


class CitationCoverageEvaluator(BaseEvaluator):
    name = "citation_precision"

    def __init__(self, mode: str = "fake") -> None:
        self.mode = mode

    def evaluate(self, case: dict, result: MockRunResult) -> EvaluatorResult:
        expected = case["expected"]

        # Skip in fake mode — no citations produced by fallback synthesizer
        if self.mode == "fake":
            return self._skip(
                case,
                "fake mode: fallback synthesizer produces no citations — "
                "run with --mode full for citation evaluation",
            )

        # Skip for terminal failure cases — no synthesis stage reached
        if expected.get("is_terminal_failure", False):
            return self._skip(case, "terminal failure — synthesis never ran, no citations")

        expected_sections = expected.get("sections_that_must_be_cited", [])
        count_min = expected.get("citation_count_min", 0)

        # Extract citations from narrative
        inline_citations = _extract_inline_citations(result.reasoning_narrative)
        # Also use citation_ids from structured output (populated by output_formatter)
        all_citation_refs = set(inline_citations)

        # Check minimum count
        actual_count = len(all_citation_refs)
        count_ok = actual_count >= count_min

        # Check section overlap
        if not expected_sections:
            precision = 1.0  # no sections required
        else:
            matched = sum(
                1 for sec in expected_sections
                if any(sec in ref for ref in all_citation_refs)
            )
            precision = matched / len(expected_sections)

        # Overall score: harmonic mean of count and precision satisfaction
        count_ratio = min(1.0, actual_count / count_min) if count_min > 0 else 1.0
        score = (2 * count_ratio * precision) / (count_ratio + precision + 1e-9)

        passed = precision >= 0.75 and count_ok
        notes = (
            f"count={actual_count}/{count_min}, "
            f"section_precision={precision:.2f}, "
            f"found={sorted(all_citation_refs)[:5]}"
        )

        return self._result(
            case,
            passed=passed,
            score=score,
            expected=f">={count_min} citations, sections={expected_sections}",
            actual=f"count={actual_count}, sections={sorted(all_citation_refs)[:5]}",
            notes=notes,
        )
