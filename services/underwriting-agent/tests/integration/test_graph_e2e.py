"""
Integration tests: end-to-end graph execution.

Tests run the full compiled LangGraph against a real PostgreSQL instance
with mock tool clients (no real external APIs needed).

Test scenarios:
  1. Standard approval path — all tools succeed, low risk, no blockers
  2. OFAC hit → terminal failure at intake_validator
  3. High risk → human review required
  4. Blocker rule → decline + human review
  5. OFAC service 503 → terminal failure
  6. Rules engine unavailable → terminal failure
  7. Retrieval degraded → proceeds to human review
"""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy import text

from underwriting_agent.graph import build_graph
from underwriting_agent.tools.base import ToolResult
from underwriting_agent.tools.fraud_detection import FinancialReviewClient
from underwriting_agent.tools.ofac import OFACClient
from underwriting_agent.tools.policy_history import LifePolicyHistoryClient
from underwriting_agent.tools.retrieval_client import RetrievalClient
from underwriting_agent.tools.risk_profile import HealthProfileClient, MIBClient, RxCheckClient
from underwriting_agent.tools.rules_validation import RulesValidationClient
from underwriting_shared.models import ApplicantProfile, CoverageRequest
from underwriting_shared.state import create_initial_state

pytestmark = pytest.mark.asyncio


# ── Mock tool client factory helpers ─────────────────────────────────────────

def _ofac_clear() -> OFACClient:
    c = AsyncMock(spec=OFACClient)
    c.screen.return_value = ToolResult(success=True, data={"match_found": False, "screened_at": "2024-01-01T00:00:00Z"})
    return c

def _ofac_match() -> OFACClient:
    c = AsyncMock(spec=OFACClient)
    c.screen.return_value = ToolResult(success=True, data={"match_found": True, "match_score": 0.99, "matched_list": "SDN"})
    return c

def _ofac_down() -> OFACClient:
    c = AsyncMock(spec=OFACClient)
    c.screen.return_value = ToolResult(success=False, error="HTTP 503", degraded=True)
    return c

def _retrieval_ok(chunks: list[dict] | None = None) -> RetrievalClient:
    c = AsyncMock(spec=RetrievalClient)
    c.search.return_value = ToolResult(success=True, data=chunks or [])
    return c

def _retrieval_down() -> RetrievalClient:
    c = AsyncMock(spec=RetrievalClient)
    c.search.return_value = ToolResult(success=False, error="connection refused", degraded=True)
    return c

def _risk_standard() -> tuple:
    mib = AsyncMock(spec=MIBClient)
    mib.get_mib_report.return_value = ToolResult(success=True, data={
        "underwriting_class_hint": "standard", "risk_score": 40.0, "mib_code_count": 0
    })
    rx = AsyncMock(spec=RxCheckClient)
    rx.get_rx_history.return_value = ToolResult(success=True, data={"risk_score": 30.0, "high_risk_medications": []})
    health = AsyncMock(spec=HealthProfileClient)
    health.get_health_profile.return_value = ToolResult(success=True, data={
        "underwriting_class_hint": "standard", "composite_score": 38.0,
        "nicotine_confirmed": False, "condition_flags": []
    })
    fr = AsyncMock(spec=FinancialReviewClient)
    fr.assess.return_value = ToolResult(success=True, data={
        "stoli_risk_score": 0.05, "stoli_risk_level": "low", "income_multiple_flag": False
    })
    lh = AsyncMock(spec=LifePolicyHistoryClient)
    lh.get_history.return_value = ToolResult(success=True, data={"lapse_count": 0, "replacement_flag": False})
    return mib, rx, health, fr, lh

def _risk_high() -> tuple:
    mib = AsyncMock(spec=MIBClient)
    mib.get_mib_report.return_value = ToolResult(success=True, data={
        "underwriting_class_hint": "substandard", "risk_score": 90.0, "mib_code_count": 3
    })
    rx = AsyncMock(spec=RxCheckClient)
    rx.get_rx_history.return_value = ToolResult(success=True, data={
        "risk_score": 85.0, "high_risk_medications": ["warfarin", "insulin"]
    })
    health = AsyncMock(spec=HealthProfileClient)
    health.get_health_profile.return_value = ToolResult(success=True, data={
        "underwriting_class_hint": "substandard", "composite_score": 88.0,
        "nicotine_confirmed": True, "condition_flags": ["diabetes", "hypertension"]
    })
    fr = AsyncMock(spec=FinancialReviewClient)
    fr.assess.return_value = ToolResult(success=True, data={
        "stoli_risk_score": 0.1, "stoli_risk_level": "low", "income_multiple_flag": False
    })
    lh = AsyncMock(spec=LifePolicyHistoryClient)
    lh.get_history.return_value = ToolResult(success=True, data={"lapse_count": 2, "replacement_flag": True})
    return mib, rx, health, fr, lh

def _rules_pass() -> RulesValidationClient:
    c = AsyncMock(spec=RulesValidationClient)
    c.validate.return_value = ToolResult(success=True, data={
        "blocker_failed": False,
        "results": [{"rule_id": "RULE-LIFE-001", "passed": True, "severity": "blocker", "rule_name": "Issue age", "message": "OK"}],
    })
    return c

def _rules_block() -> RulesValidationClient:
    c = AsyncMock(spec=RulesValidationClient)
    c.validate.return_value = ToolResult(success=True, data={
        "blocker_failed": True,
        "results": [{"rule_id": "RULE-LIFE-001", "passed": False, "severity": "blocker", "rule_name": "Issue age", "message": "Outside age limits"}],
    })
    return c

def _rules_down() -> RulesValidationClient:
    c = AsyncMock(spec=RulesValidationClient)
    c.validate.return_value = ToolResult(success=False, error="DB unavailable", degraded=True)
    return c


def _compile_graph(settings, db_engine, **kwargs):
    graph = build_graph(settings=settings, db_engine=db_engine, **kwargs)
    return graph.compile(checkpointer=MemorySaver())


def _initial_state(applicant_id: str, app_uuid: str | None = None):
    applicant = ApplicantProfile(applicant_id=applicant_id, name="Test Applicant")
    coverage = CoverageRequest(line_of_business="term_life", face_amount=500_000.0, effective_date="2024-06-01")
    return create_initial_state(
        application_id=app_uuid or str(uuid.uuid4()),
        requesting_user_id="test-user",
        requesting_user_role="underwriter",
        applicant=applicant,
        coverage_request=coverage,
    )


# ── Tests ────────────────────────────────────────────────────────────────────

async def test_standard_approve_path(settings, db_engine, unique_applicant_id):
    """Happy path: all tools succeed, low risk → approve."""
    from underwriting_agent.runner import _create_application_row, RunRequest
    req = RunRequest(
        applicant=ApplicantProfile(applicant_id=unique_applicant_id, name="Test Applicant"),
        coverage_request=CoverageRequest(line_of_business="term_life", face_amount=500_000.0, effective_date="2024-06-01"),
        requesting_user_id="test-user",
        requesting_user_role="underwriter",
    )
    app_uuid = await _create_application_row(db_engine, req)

    mib, rx, health, fr, lh = _risk_standard()
    compiled = _compile_graph(
        settings, db_engine,
        ofac_client=_ofac_clear(),
        retrieval_client=_retrieval_ok(),
        mib_client=mib,
        rx_check_client=rx,
        health_profile_client=health,
        financial_review_client=fr,
        life_history_client=lh,
        rules_client=_rules_pass(),
    )

    state = _initial_state(unique_applicant_id, app_uuid)
    result = await compiled.ainvoke(state, config={"configurable": {"thread_id": str(uuid.uuid4())}})

    assert result["recommendation"] in ("approve", "refer")
    assert result.get("failure_node") is None
    assert result["current_node"] == "output_formatter"


async def test_ofac_match_terminates(settings, db_engine, unique_applicant_id):
    """OFAC match must terminate workflow at intake_validator."""
    from underwriting_agent.runner import _create_application_row, RunRequest
    req = RunRequest(
        applicant=ApplicantProfile(applicant_id=unique_applicant_id, name="Blocked Applicant"),
        coverage_request=CoverageRequest(line_of_business="term_life", face_amount=500_000.0, effective_date="2024-06-01"),
        requesting_user_id="test-user",
        requesting_user_role="underwriter",
    )
    app_uuid = await _create_application_row(db_engine, req)

    mib, rx, health, fr, lh = _risk_standard()
    compiled = _compile_graph(
        settings, db_engine,
        ofac_client=_ofac_match(),
        retrieval_client=_retrieval_ok(),
        mib_client=mib,
        rx_check_client=rx,
        health_profile_client=health,
        financial_review_client=fr,
        life_history_client=lh,
        rules_client=_rules_pass(),
    )

    state = _initial_state(unique_applicant_id, app_uuid)
    result = await compiled.ainvoke(state, config={"configurable": {"thread_id": str(uuid.uuid4())}})

    assert result["failure_node"] == "intake_validator"
    assert result["failure_reason"] == "ofac_hit"
    assert result["current_node"] == "error_handler"


async def test_ofac_service_down_terminates(settings, db_engine, unique_applicant_id):
    """OFAC service 503 must also terminate the workflow."""
    from underwriting_agent.runner import _create_application_row, RunRequest
    req = RunRequest(
        applicant=ApplicantProfile(applicant_id=unique_applicant_id, name="Test Applicant"),
        coverage_request=CoverageRequest(line_of_business="term_life", face_amount=500_000.0, effective_date="2024-06-01"),
        requesting_user_id="test-user",
        requesting_user_role="underwriter",
    )
    app_uuid = await _create_application_row(db_engine, req)

    mib, rx, health, fr, lh = _risk_standard()
    compiled = _compile_graph(
        settings, db_engine,
        ofac_client=_ofac_down(),
        retrieval_client=_retrieval_ok(),
        mib_client=mib,
        rx_check_client=rx,
        health_profile_client=health,
        financial_review_client=fr,
        life_history_client=lh,
        rules_client=_rules_pass(),
    )

    state = _initial_state(unique_applicant_id, app_uuid)
    result = await compiled.ainvoke(state, config={"configurable": {"thread_id": str(uuid.uuid4())}})

    assert result["failure_reason"] == "external_api_unavailable"
    assert result["current_node"] == "error_handler"


async def test_high_risk_triggers_human_review(settings, db_engine, unique_applicant_id):
    """Composite score > 85 must route to human_review_wait."""
    from underwriting_agent.runner import _create_application_row, RunRequest
    req = RunRequest(
        applicant=ApplicantProfile(applicant_id=unique_applicant_id, name="High Risk Applicant"),
        coverage_request=CoverageRequest(line_of_business="term_life", face_amount=500_000.0, effective_date="2024-06-01"),
        requesting_user_id="test-user",
        requesting_user_role="underwriter",
    )
    app_uuid = await _create_application_row(db_engine, req)

    mib, rx, health, fr, lh = _risk_high()
    compiled = _compile_graph(
        settings, db_engine,
        ofac_client=_ofac_clear(),
        retrieval_client=_retrieval_ok(),
        mib_client=mib,
        rx_check_client=rx,
        health_profile_client=health,
        financial_review_client=fr,
        life_history_client=lh,
        rules_client=_rules_pass(),
    )

    state = _initial_state(unique_applicant_id, app_uuid)
    result = await compiled.ainvoke(state, config={"configurable": {"thread_id": str(uuid.uuid4())}})

    assert result["human_review_required"] is True
    assert result["current_node"] == "human_review_wait"


async def test_blocker_rule_triggers_human_review(settings, db_engine, unique_applicant_id):
    """Blocker rule failure routes to human review (not auto-decline in Phase 3)."""
    from underwriting_agent.runner import _create_application_row, RunRequest
    req = RunRequest(
        applicant=ApplicantProfile(applicant_id=unique_applicant_id, name="Block Applicant"),
        coverage_request=CoverageRequest(line_of_business="term_life", face_amount=500_000.0, effective_date="2024-06-01"),
        requesting_user_id="test-user",
        requesting_user_role="underwriter",
    )
    app_uuid = await _create_application_row(db_engine, req)

    mib, rx, health, fr, lh = _risk_standard()
    compiled = _compile_graph(
        settings, db_engine,
        ofac_client=_ofac_clear(),
        retrieval_client=_retrieval_ok(),
        mib_client=mib,
        rx_check_client=rx,
        health_profile_client=health,
        financial_review_client=fr,
        life_history_client=lh,
        rules_client=_rules_block(),
    )

    state = _initial_state(unique_applicant_id, app_uuid)
    result = await compiled.ainvoke(state, config={"configurable": {"thread_id": str(uuid.uuid4())}})

    assert result["human_review_required"] is True
    assert "blocker_rule_failed" in result["human_review_reason"]


async def test_retrieval_degraded_forces_human_review(settings, db_engine, unique_applicant_id):
    """Retrieval service failure degrades gracefully and forces human review."""
    from underwriting_agent.runner import _create_application_row, RunRequest
    req = RunRequest(
        applicant=ApplicantProfile(applicant_id=unique_applicant_id, name="Test Applicant"),
        coverage_request=CoverageRequest(line_of_business="term_life", face_amount=500_000.0, effective_date="2024-06-01"),
        requesting_user_id="test-user",
        requesting_user_role="underwriter",
    )
    app_uuid = await _create_application_row(db_engine, req)

    mib, rx, health, fr, lh = _risk_standard()
    compiled = _compile_graph(
        settings, db_engine,
        ofac_client=_ofac_clear(),
        retrieval_client=_retrieval_down(),
        mib_client=mib,
        rx_check_client=rx,
        health_profile_client=health,
        financial_review_client=fr,
        life_history_client=lh,
        rules_client=_rules_pass(),
    )

    state = _initial_state(unique_applicant_id, app_uuid)
    result = await compiled.ainvoke(state, config={"configurable": {"thread_id": str(uuid.uuid4())}})

    assert result["retrieval_degraded"] is True
    assert result["human_review_required"] is True
    # Workflow must NOT terminate — retrieval degradation is not a fatal error
    assert result.get("failure_node") is None


async def test_rules_engine_down_terminates(settings, db_engine, unique_applicant_id):
    """Rules engine unavailable after retries must terminate workflow."""
    from underwriting_agent.runner import _create_application_row, RunRequest
    req = RunRequest(
        applicant=ApplicantProfile(applicant_id=unique_applicant_id, name="Test Applicant"),
        coverage_request=CoverageRequest(line_of_business="term_life", face_amount=500_000.0, effective_date="2024-06-01"),
        requesting_user_id="test-user",
        requesting_user_role="underwriter",
    )
    app_uuid = await _create_application_row(db_engine, req)

    mib, rx, health, fr, lh = _risk_standard()
    compiled = _compile_graph(
        settings, db_engine,
        ofac_client=_ofac_clear(),
        retrieval_client=_retrieval_ok(),
        mib_client=mib,
        rx_check_client=rx,
        health_profile_client=health,
        financial_review_client=fr,
        life_history_client=lh,
        rules_client=_rules_down(),
    )

    state = _initial_state(unique_applicant_id, app_uuid)
    result = await compiled.ainvoke(state, config={"configurable": {"thread_id": str(uuid.uuid4())}})

    assert result["failure_node"] == "rule_validator"
    assert result["failure_reason"] == "database_unavailable"
    assert result["current_node"] == "error_handler"


async def test_failed_assessment_persisted_to_db(settings, db_engine, unique_applicant_id):
    """Terminal failures must be persisted to underwriting_assessments."""
    from underwriting_agent.runner import _create_application_row, RunRequest
    req = RunRequest(
        applicant=ApplicantProfile(applicant_id=unique_applicant_id, name="Blocked Applicant"),
        coverage_request=CoverageRequest(line_of_business="term_life", face_amount=500_000.0, effective_date="2024-06-01"),
        requesting_user_id="test-user",
        requesting_user_role="underwriter",
    )
    app_uuid = await _create_application_row(db_engine, req)

    mib, rx, health, fr, lh = _risk_standard()
    run_id = str(uuid.uuid4())
    compiled = _compile_graph(
        settings, db_engine,
        ofac_client=_ofac_match(),
        retrieval_client=_retrieval_ok(),
        mib_client=mib,
        rx_check_client=rx,
        health_profile_client=health,
        financial_review_client=fr,
        life_history_client=lh,
        rules_client=_rules_pass(),
    )

    state = _initial_state(unique_applicant_id, app_uuid)
    state["run_id"] = run_id
    await compiled.ainvoke(state, config={"configurable": {"thread_id": run_id}})

    # Verify DB record exists
    async with db_engine.begin() as conn:
        row = await conn.execute(
            text("SELECT status, failure_reason FROM underwriting_assessments WHERE run_id = CAST(:run_id AS uuid)"),
            {"run_id": run_id},
        )
        data = row.fetchone()

    assert data is not None
    assert data.status == "failed"
    assert data.failure_reason == "ofac_hit"
