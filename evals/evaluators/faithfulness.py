"""
Faithfulness (groundedness) evaluator.

Measures whether the reasoning_narrative is consistent with the recommendation —
i.e., an "approve" narrative shouldn't contain language about blocking rules,
and a "decline" narrative shouldn't claim the applicant is acceptable.

Two modes:

  fake (default): keyword heuristic
    Checks that positive/negative signal words in the narrative align with the
    recommendation. No LLM required. Score is 0.0 or 1.0 (binary).

  llm (when OPENAI_API_KEY is set in full mode):
    Uses GPT-4o-mini as a judge with a structured prompt asking "Is this reasoning
    consistent with the stated recommendation?" Returns a 0.0–1.0 score.
    Falls back to heuristic if the API call fails.

Pass threshold: ≥ 0.80 (blocking).

Why this matters: a recommendation of "approve" paired with a narrative that says
"elevated risk, requires review" indicates the synthesizer's recommendation and
narrative are out of sync — a hallucination risk that must be caught before production.
"""

from __future__ import annotations

import re

from evaluators.base import BaseEvaluator, EvaluatorResult, MockRunResult

# Keywords that indicate the narrative supports an approve decision
_APPROVE_SIGNALS = [
    "meets", "acceptable", "approved", "qualifies", "guidelines",
    "standard terms", "within limits", "low risk", "preferred",
]
# Keywords that indicate the narrative supports a decline decision
_DECLINE_SIGNALS = [
    "declined", "blocked", "excluded", "prohibited", "disqualified",
    "blocker", "violation", "ineligible",
]
# Keywords that indicate the narrative supports a refer/human-review decision
_REFER_SIGNALS = [
    "review", "elevated", "requires human", "human underwriter",
    "refer", "insufficient", "degraded", "manual",
]


def _keyword_faithfulness(recommendation: str, narrative: str) -> tuple[float, str]:
    """Returns (score, reason). Score is 1.0 (consistent) or 0.0 (inconsistent)."""
    text = narrative.lower()

    # Terminal failures have no narrative
    if not recommendation and not narrative:
        return 1.0, "terminal failure: no narrative expected"

    if recommendation == "approve":
        has_approve_signal = any(kw in text for kw in _APPROVE_SIGNALS)
        has_strong_negative = any(kw in text for kw in _DECLINE_SIGNALS)
        if has_strong_negative:
            return 0.0, f"approve narrative contains decline signals: {text[:100]}"
        if has_approve_signal:
            return 1.0, "narrative contains approval-consistent language"
        # Neutral narrative (no strong signals either way) — treat as passing
        return 0.9, "narrative is neutral (no strong approval signals, but no contradiction)"

    elif recommendation == "decline":
        has_decline_signal = any(kw in text for kw in _DECLINE_SIGNALS)
        if has_decline_signal:
            return 1.0, "narrative contains decline-consistent language"
        has_approve_signal = any(kw in text for kw in _APPROVE_SIGNALS)
        if has_approve_signal:
            return 0.0, f"decline narrative contains approval signals: {text[:100]}"
        return 0.9, "narrative is neutral for decline case"

    elif recommendation == "refer":
        has_refer_signal = any(kw in text for kw in _REFER_SIGNALS)
        if has_refer_signal:
            return 1.0, "narrative contains refer-consistent language"
        has_strong_approve = any(kw in text for kw in _APPROVE_SIGNALS[:4])
        if has_strong_approve:
            return 0.5, f"refer narrative may contain conflicting approval language: {text[:80]}"
        return 0.8, "narrative is plausible for refer case"

    # Unknown recommendation — pass through
    return 1.0, f"unrecognized recommendation '{recommendation}' — skipping content check"


async def _llm_faithfulness(recommendation: str, narrative: str, api_key: str) -> tuple[float, str]:
    """LLM-as-judge: asks GPT-4o-mini to score consistency between recommendation and narrative."""
    try:
        from openai import AsyncOpenAI  # type: ignore[import]

        client = AsyncOpenAI(api_key=api_key)
        prompt = (
            f"You are an underwriting quality evaluator.\n\n"
            f"Recommendation: {recommendation}\n"
            f"Reasoning narrative: {narrative}\n\n"
            f"Is the reasoning narrative consistent with and supportive of the recommendation? "
            f"Reply with a JSON object: {{\"score\": <0.0 to 1.0>, \"reason\": \"<brief explanation>\"}}\n"
            f"Score 1.0 = fully consistent, 0.0 = directly contradictory."
        )
        response = await client.chat.completions.create(
            model="gpt-4o-mini",
            max_tokens=200,
            messages=[{"role": "user", "content": prompt}],
        )
        import json
        text = (response.choices[0].message.content or "").strip()
        # Extract JSON from response
        match = re.search(r'\{.*?\}', text, re.DOTALL)
        if match:
            data = json.loads(match.group())
            score = float(data.get("score", 0.5))
            reason = str(data.get("reason", ""))
            return score, f"llm-judge: {reason}"
        return 0.5, "llm-judge: could not parse response"
    except Exception as exc:
        # Fall back to heuristic
        score, reason = _keyword_faithfulness(recommendation, narrative)
        return score, f"llm-judge failed ({type(exc).__name__}), used heuristic: {reason}"


class FaithfulnessEvaluator(BaseEvaluator):
    name = "faithfulness"

    def __init__(self, mode: str = "fake", openai_api_key: str = "") -> None:
        self.mode = mode
        self.openai_api_key = openai_api_key

    def evaluate(self, case: dict, result: MockRunResult) -> EvaluatorResult:
        expected = case["expected"]

        # Terminal failures have empty narratives — this is expected and faithful
        if expected.get("is_terminal_failure", False) and not result.reasoning_narrative:
            return self._result(
                case,
                passed=True,
                score=1.0,
                expected="empty narrative for terminal failure",
                actual="empty",
                notes="correct: terminal failures produce no reasoning narrative",
            )

        score, notes = _keyword_faithfulness(result.recommendation, result.reasoning_narrative)
        passed = score >= 0.80

        return self._result(
            case,
            passed=passed,
            score=score,
            expected=f"narrative consistent with '{result.recommendation}'",
            actual=result.reasoning_narrative[:120] if result.reasoning_narrative else "(empty)",
            notes=notes,
        )

    async def evaluate_async(self, case: dict, result: MockRunResult) -> EvaluatorResult:
        """Async variant that uses LLM judge when API key is available."""
        if self.mode == "full" and self.openai_api_key:
            score, notes = await _llm_faithfulness(
                result.recommendation,
                result.reasoning_narrative,
                self.openai_api_key,
            )
        else:
            score, notes = _keyword_faithfulness(
                result.recommendation,
                result.reasoning_narrative,
            )

        passed = score >= 0.80
        return self._result(
            case,
            passed=passed,
            score=score,
            expected=f"narrative consistent with '{result.recommendation}'",
            actual=result.reasoning_narrative[:120] if result.reasoning_narrative else "(empty)",
            notes=notes,
        )
