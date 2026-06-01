"""
Unit tests for human_review_router node.

Tests cover each trigger condition independently and in combination.
"""

from __future__ import annotations

import pytest

from underwriting_agent.config import AgentSettings
from underwriting_agent.nodes.human_review_router import human_review_router_node
from underwriting_shared.models import ApplicantProfile, CoverageRequest
from underwriting_shared.state import create_initial_state

pytestmark = pytest.mark.asyncio


def _settings():
    return AgentSettings(
        human_review_confidence_threshold=0.72,
        human_review_risk_score_threshold=85.0,
        openai_api_key="",
    )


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


async def test_no_review_needed_for_clean_approve():
    state = _make_state(
        recommendation="approve",
        confidence_score=0.90,
        composite_risk_score=40.0,
        blocker_rules_failed=False,
        retrieval_degraded=False,
    )
    result = await human_review_router_node(state, settings=_settings())
    assert result["human_review_required"] is False
    assert result["human_review_reason"] == ""


async def test_review_triggered_by_low_confidence():
    state = _make_state(
        recommendation="approve",
        confidence_score=0.60,  # below 0.72
        composite_risk_score=40.0,
        blocker_rules_failed=False,
        retrieval_degraded=False,
    )
    result = await human_review_router_node(state, settings=_settings())
    assert result["human_review_required"] is True
    assert "low_confidence" in result["human_review_reason"]


async def test_review_triggered_by_high_risk_score():
    state = _make_state(
        recommendation="approve",
        confidence_score=0.90,
        composite_risk_score=90.0,  # above 85.0
        blocker_rules_failed=False,
        retrieval_degraded=False,
    )
    result = await human_review_router_node(state, settings=_settings())
    assert result["human_review_required"] is True
    assert "composite_risk_score" in result["human_review_reason"]


async def test_review_triggered_by_retrieval_degraded():
    state = _make_state(
        recommendation="approve",
        confidence_score=0.90,
        composite_risk_score=40.0,
        blocker_rules_failed=False,
        retrieval_degraded=True,
    )
    result = await human_review_router_node(state, settings=_settings())
    assert result["human_review_required"] is True
    assert "policy_context_unavailable" in result["human_review_reason"]


async def test_review_triggered_by_blocker_rule():
    state = _make_state(
        recommendation="decline",
        confidence_score=0.95,
        composite_risk_score=40.0,
        blocker_rules_failed=True,
        retrieval_degraded=False,
    )
    result = await human_review_router_node(state, settings=_settings())
    assert result["human_review_required"] is True
    assert "blocker_rule_failed" in result["human_review_reason"]


async def test_review_triggered_by_synthesizer_refer():
    state = _make_state(
        recommendation="refer",
        confidence_score=0.80,
        composite_risk_score=50.0,
        blocker_rules_failed=False,
        retrieval_degraded=False,
    )
    result = await human_review_router_node(state, settings=_settings())
    assert result["human_review_required"] is True
    assert "synthesizer_referred" in result["human_review_reason"]


async def test_multiple_reasons_combined():
    state = _make_state(
        recommendation="refer",
        confidence_score=0.50,
        composite_risk_score=90.0,
        blocker_rules_failed=True,
        retrieval_degraded=True,
    )
    result = await human_review_router_node(state, settings=_settings())
    assert result["human_review_required"] is True
    # Multiple reasons should all appear
    reason = result["human_review_reason"]
    assert "low_confidence" in reason
    assert "composite_risk_score" in reason
    assert "blocker_rule_failed" in reason
