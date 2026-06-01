"""
Unit test fixtures — no external services required.

All fixtures provide mock tool clients and deterministic state objects
for testing individual node logic in isolation.
"""

from __future__ import annotations

import pytest

from underwriting_agent.config import AgentSettings
from underwriting_shared.models import ApplicantProfile, CoverageRequest
from underwriting_shared.state import create_initial_state


@pytest.fixture
def settings() -> AgentSettings:
    return AgentSettings(
        environment="local",
        openai_api_key="",  # forces fallback synthesizer in all unit tests
        human_review_confidence_threshold=0.72,
        human_review_risk_score_threshold=85.0,
        max_workflow_iterations=3,
        rag_top_k_semantic=5,
        rag_top_k_keyword=5,
        rag_top_n_final=3,
        rag_rrf_k=60,
    )


@pytest.fixture
def standard_applicant() -> ApplicantProfile:
    return ApplicantProfile(
        applicant_id="TEST-001",
        name="Jane Smith",
        dob="1980-01-15",
    )


@pytest.fixture
def standard_coverage() -> CoverageRequest:
    return CoverageRequest(
        line_of_business="term_life",
        face_amount=500_000.0,
        effective_date="2024-06-01",
    )


@pytest.fixture
def standard_state(standard_applicant, standard_coverage):
    return create_initial_state(
        application_id="aaaaaaaa-0000-0000-0000-000000000001",
        requesting_user_id="user-001",
        requesting_user_role="underwriter",
        applicant=standard_applicant,
        coverage_request=standard_coverage,
    )
