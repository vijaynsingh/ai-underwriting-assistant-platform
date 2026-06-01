"""
Unit tests for risk_scorer node.

Tests cover:
  - all tools succeed → composite score computed
  - one tool fails → degrades gracefully, risk_flags updated
  - all tools fail → returns neutral composite (50.0), all flags set
  - elevated underwriting class → adds blocker flag
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from underwriting_agent.nodes.risk_scorer import _compute_composite_score, risk_scorer_node
from underwriting_agent.tools.base import ToolResult
from underwriting_agent.tools.fraud_detection import FinancialReviewClient
from underwriting_agent.tools.policy_history import LifePolicyHistoryClient
from underwriting_agent.tools.risk_profile import HealthProfileClient, MIBClient, RxCheckClient
from underwriting_shared.models import ApplicantProfile, CoverageRequest
from underwriting_shared.state import create_initial_state

pytestmark = pytest.mark.asyncio


def _make_state(applicant_id: str = "TEST-001"):
    applicant = ApplicantProfile(applicant_id=applicant_id, name="Jane Smith")
    coverage = CoverageRequest(line_of_business="term_life", face_amount=500_000.0, effective_date="2024-06-01")
    return create_initial_state(
        application_id="aaaaaaaa-0000-0000-0000-000000000001",
        requesting_user_id="user-001",
        requesting_user_role="underwriter",
        applicant=applicant,
        coverage_request=coverage,
    )


def _make_clients(
    mib_data=None,
    rx_data=None,
    health_data=None,
    financial_data=None,
    history_data=None,
    mib_fail=False,
    rx_fail=False,
    health_fail=False,
    financial_fail=False,
):
    mib = AsyncMock(spec=MIBClient)
    mib.get_mib_report.return_value = (
        ToolResult(success=False, error="503", degraded=True)
        if mib_fail
        else ToolResult(success=True, data=mib_data or {
            "underwriting_class_hint": "standard",
            "risk_score": 55.0,
            "mib_code_count": 0,
        })
    )

    rx = AsyncMock(spec=RxCheckClient)
    rx.get_rx_history.return_value = (
        ToolResult(success=False, error="503", degraded=True)
        if rx_fail
        else ToolResult(success=True, data=rx_data or {"risk_score": 30.0, "high_risk_medications": []})
    )

    health = AsyncMock(spec=HealthProfileClient)
    health.get_health_profile.return_value = (
        ToolResult(success=False, error="503", degraded=True)
        if health_fail
        else ToolResult(success=True, data=health_data or {
            "underwriting_class_hint": "standard",
            "composite_score": 45.0,
            "nicotine_confirmed": False,
            "condition_flags": [],
        })
    )

    fr = AsyncMock(spec=FinancialReviewClient)
    fr.assess.return_value = (
        ToolResult(success=False, error="503", degraded=True)
        if financial_fail
        else ToolResult(success=True, data=financial_data or {
            "stoli_risk_score": 0.05,
            "stoli_risk_level": "low",
            "income_multiple_flag": False,
        })
    )

    lh = AsyncMock(spec=LifePolicyHistoryClient)
    lh.get_history.return_value = ToolResult(
        success=True, data=history_data or {"lapse_count": 0, "replacement_flag": False}
    )

    return mib, rx, health, fr, lh


async def test_all_tools_succeed_computes_composite():
    state = _make_state()
    mib, rx, health, fr, lh = _make_clients()

    result = await risk_scorer_node(state, mib, rx, health, fr, lh)

    assert result["composite_risk_score"] > 0.0
    assert len(result["risk_scores"]) == 4
    assert result["errors"] == []


async def test_one_tool_fails_degrades_gracefully():
    state = _make_state()
    mib, rx, health, fr, lh = _make_clients(mib_fail=True)

    result = await risk_scorer_node(state, mib, rx, health, fr, lh)

    assert result["composite_risk_score"] > 0.0
    assert "mib:unavailable" in result["risk_flags"]
    assert len(result["errors"]) == 1
    assert "failure_node" not in result


async def test_all_tools_fail_returns_neutral_score():
    state = _make_state()
    mib, rx, health, fr, lh = _make_clients(
        mib_fail=True, rx_fail=True, health_fail=True, financial_fail=True
    )

    result = await risk_scorer_node(state, mib, rx, health, fr, lh)

    assert result["composite_risk_score"] == 50.0  # neutral default
    assert len(result["errors"]) == 4


async def test_elevated_mib_class_adds_flag():
    state = _make_state()
    mib, rx, health, fr, lh = _make_clients(
        mib_data={"underwriting_class_hint": "substandard", "risk_score": 78.0, "mib_code_count": 2}
    )

    result = await risk_scorer_node(state, mib, rx, health, fr, lh)

    assert any("mib:elevated_class" in f for f in result["risk_flags"])
    assert any("mib:codes_on_file" in f for f in result["risk_flags"])


async def test_nicotine_confirmed_adds_flag():
    state = _make_state()
    mib, rx, health, fr, lh = _make_clients(
        health_data={
            "underwriting_class_hint": "standard",
            "composite_score": 55.0,
            "nicotine_confirmed": True,
            "condition_flags": [],
        }
    )

    result = await risk_scorer_node(state, mib, rx, health, fr, lh)

    assert "health:nicotine_confirmed" in result["risk_flags"]


async def test_stoli_risk_adds_flag():
    state = _make_state()
    mib, rx, health, fr, lh = _make_clients(
        financial_data={"stoli_risk_score": 0.75, "stoli_risk_level": "high", "income_multiple_flag": True}
    )

    result = await risk_scorer_node(state, mib, rx, health, fr, lh)

    assert any("stoli:high_risk" in f for f in result["risk_flags"])
    assert "financial:income_multiple_exceeded" in result["risk_flags"]


def test_compute_composite_score_all_available():
    scores = [
        {"source": "mib", "score": 40.0},
        {"source": "health_profile", "score": 60.0},
    ]
    assert _compute_composite_score(scores) == 50.0


def test_compute_composite_score_partial():
    scores = [
        {"source": "mib", "score": None},
        {"source": "rx_check", "score": 80.0},
    ]
    assert _compute_composite_score(scores) == 80.0


def test_compute_composite_score_all_unavailable():
    scores = [{"source": "mib", "score": None}]
    assert _compute_composite_score(scores) == 50.0
