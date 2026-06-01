"""
Unit tests for synthesizer node.

Tests cover the fallback rule-based synthesizer path (OPENAI_API_KEY absent).
The LLM path is tested in integration tests (requires real or mocked API).
"""

from __future__ import annotations

import pytest

from underwriting_agent.config import AgentSettings
from underwriting_agent.nodes.synthesizer import _fallback_synthesis
from underwriting_shared.models import ApplicantProfile, CoverageRequest
from underwriting_shared.state import create_initial_state


def _make_state(**overrides):
    applicant = ApplicantProfile(applicant_id="TEST-001", name="Jane Smith")
    coverage = CoverageRequest(line_of_business="term_life", face_amount=500_000.0, effective_date="2024-06-01")
    state = create_initial_state(
        application_id="aaaaaaaa-0000-0000-0000-000000000001",
        requesting_user_id="user-001",
        requesting_user_role="underwriter",
        applicant=applicant,
        coverage_request=coverage,
    )
    state.update(overrides)
    return state


def test_fallback_decline_on_blocker_rule():
    state = _make_state(blocker_rules_failed=True, composite_risk_score=50.0)
    output = _fallback_synthesis(state)
    assert output.recommendation == "decline"
    assert output.confidence_score >= 0.9


def test_fallback_refer_on_high_risk_score():
    state = _make_state(blocker_rules_failed=False, composite_risk_score=90.0, retrieval_degraded=False)
    output = _fallback_synthesis(state)
    assert output.recommendation == "refer"


def test_fallback_refer_when_retrieval_degraded():
    state = _make_state(blocker_rules_failed=False, composite_risk_score=40.0, retrieval_degraded=True)
    output = _fallback_synthesis(state)
    assert output.recommendation == "refer"
    assert "unavailable" in output.reasoning_narrative.lower()


def test_fallback_approve_standard_risk():
    state = _make_state(blocker_rules_failed=False, composite_risk_score=45.0, retrieval_degraded=False, risk_flags=[])
    output = _fallback_synthesis(state)
    assert output.recommendation == "approve"
    assert 0.0 < output.confidence_score <= 1.0


def test_fallback_decline_overrides_low_risk():
    """Blocker rule takes precedence even with low composite score."""
    state = _make_state(blocker_rules_failed=True, composite_risk_score=10.0)
    output = _fallback_synthesis(state)
    assert output.recommendation == "decline"


pytestmark = pytest.mark.asyncio


async def test_synthesizer_node_uses_fallback_without_api_key():
    """When OPENAI_API_KEY is empty, the node must use the fallback path."""
    from underwriting_agent.nodes.synthesizer import synthesizer_node

    settings = AgentSettings(openai_api_key="")
    state = _make_state(blocker_rules_failed=False, composite_risk_score=45.0, retrieval_degraded=False)

    result = await synthesizer_node(state, settings=settings)

    assert result["recommendation"] in ("approve", "decline", "refer")
    assert result["confidence_score"] > 0.0
    assert result["audit_trail"][0]["metadata"]["used_fallback"] is True
