"""
Unit tests for intake_validator node.

Tests cover:
  - successful validation + OFAC clear
  - schema validation errors (missing fields, invalid role)
  - OFAC match → terminal failure
  - OFAC service 503 → terminal failure
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from underwriting_agent.nodes.intake_validator import intake_validator_node
from underwriting_agent.tools.base import ToolResult
from underwriting_agent.tools.ofac import OFACClient
from underwriting_shared.models import ApplicantProfile, CoverageRequest
from underwriting_shared.state import create_initial_state

pytestmark = pytest.mark.asyncio


def _make_ofac_client(match_found: bool = False, success: bool = True, error: str = "") -> OFACClient:
    client = AsyncMock(spec=OFACClient)
    if not success:
        client.screen.return_value = ToolResult(success=False, error=error, degraded=True)
    else:
        client.screen.return_value = ToolResult(
            success=True,
            data={"match_found": match_found, "match_score": 0.99 if match_found else 0.0, "matched_list": "SDN", "screened_at": "2024-01-01T00:00:00Z"},
        )
    return client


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


async def test_valid_application_ofac_clear():
    state = _make_state()
    ofac = _make_ofac_client(match_found=False)

    result = await intake_validator_node(state, ofac_client=ofac)

    assert "failure_node" not in result or result.get("failure_node") is None
    assert result["current_node"] == "intake_validator"
    assert len(result["audit_trail"]) == 1
    assert result["audit_trail"][0]["action"] == "intake_validation_passed"


async def test_missing_applicant_id():
    applicant = ApplicantProfile(applicant_id="", name="Jane Smith")
    coverage = CoverageRequest(line_of_business="term_life", face_amount=500_000.0, effective_date="2024-06-01")
    state = create_initial_state(
        application_id="aaaaaaaa-0000-0000-0000-000000000001",
        requesting_user_id="user-001",
        requesting_user_role="underwriter",
        applicant=applicant,
        coverage_request=coverage,
    )
    ofac = _make_ofac_client()

    result = await intake_validator_node(state, ofac_client=ofac)

    assert result["failure_node"] == "intake_validator"
    assert result["failure_reason"] == "validation_failed"
    assert any("applicant_id" in e for e in result["errors"])
    # OFAC should NOT be called when validation fails
    ofac.screen.assert_not_called()


async def test_invalid_line_of_business():
    applicant = ApplicantProfile(applicant_id="TEST-001", name="Jane Smith")
    # Bypass Pydantic validation by patching the dict directly
    coverage = CoverageRequest(line_of_business="term_life", face_amount=500_000.0, effective_date="2024-06-01")
    state = create_initial_state(
        application_id="aaaaaaaa-0000-0000-0000-000000000001",
        requesting_user_id="user-001",
        requesting_user_role="underwriter",
        applicant=applicant,
        coverage_request=coverage,
    )
    state["coverage_request"]["line_of_business"] = "pet_insurance"  # unsupported
    ofac = _make_ofac_client()

    result = await intake_validator_node(state, ofac_client=ofac)

    assert result["failure_reason"] == "validation_failed"
    assert any("pet_insurance" in e for e in result["errors"])


async def test_invalid_user_role():
    state = _make_state(requesting_user_role="intern")
    ofac = _make_ofac_client()

    result = await intake_validator_node(state, ofac_client=ofac)

    assert result["failure_reason"] == "validation_failed"
    assert any("intern" in e for e in result["errors"])


async def test_ofac_match_terminates_workflow():
    state = _make_state()
    ofac = _make_ofac_client(match_found=True)

    result = await intake_validator_node(state, ofac_client=ofac)

    assert result["failure_node"] == "intake_validator"
    assert result["failure_reason"] == "ofac_hit"
    assert any("sanctions" in e.lower() for e in result["errors"])


async def test_ofac_service_unavailable_terminates_workflow():
    state = _make_state()
    ofac = _make_ofac_client(success=False, error="HTTP 503")

    result = await intake_validator_node(state, ofac_client=ofac)

    assert result["failure_node"] == "intake_validator"
    assert result["failure_reason"] == "external_api_unavailable"
