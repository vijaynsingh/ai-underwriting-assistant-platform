"""
Unit tests for graph conditional edge routing functions.

Tests cover:
  - _route_after_intake: failure_node → error_handler; clean → document_retriever
  - _route_after_rule_validator: rule_validator failure → error_handler
  - _route_after_synthesizer: synthesizer failure → error_handler
  - _route_after_human_review_router: human_review_required → human_review_wait
"""

from __future__ import annotations

import pytest

from underwriting_agent.graph import (
    _route_after_human_review_router,
    _route_after_intake,
    _route_after_rule_validator,
    _route_after_synthesizer,
)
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


def test_intake_routes_to_retriever_on_clean_state():
    state = _make_state()
    assert _route_after_intake(state) == "document_retriever"


def test_intake_routes_to_error_on_failure():
    state = _make_state(failure_node="intake_validator", failure_reason="ofac_hit")
    assert _route_after_intake(state) == "error_handler"


def test_rule_validator_routes_to_synthesizer_on_success():
    state = _make_state()
    assert _route_after_rule_validator(state) == "synthesizer"


def test_rule_validator_routes_to_error_on_failure():
    state = _make_state(failure_node="rule_validator", failure_reason="database_unavailable")
    assert _route_after_rule_validator(state) == "error_handler"


def test_synthesizer_routes_to_human_review_router_on_success():
    state = _make_state(recommendation="approve", confidence_score=0.85)
    assert _route_after_synthesizer(state) == "human_review_router"


def test_synthesizer_routes_to_error_on_failure():
    state = _make_state(failure_node="synthesizer", failure_reason="llm_unavailable")
    assert _route_after_synthesizer(state) == "error_handler"


def test_human_review_router_routes_to_wait():
    state = _make_state(human_review_required=True)
    assert _route_after_human_review_router(state) == "human_review_wait"


def test_human_review_router_routes_to_formatter():
    state = _make_state(human_review_required=False)
    assert _route_after_human_review_router(state) == "output_formatter"
