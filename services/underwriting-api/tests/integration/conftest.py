"""
Integration test fixtures for underwriting-api.

Builds a full test app with all middleware and exception handlers,
but with dependency overrides for DB and Redis so no real infrastructure
is required. Individual tests patch the DB operation functions to control
return values.

Architecture:
  - get_db overridden → yields an AsyncMock session (no real PG connection)
  - get_settings overridden → returns test_settings (local env, dev bypass)
  - Operations functions patched per-test via unittest.mock.patch
  - enqueue_workflow patched per-test to suppress Redis calls
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from underwriting_api.config import Settings, get_settings
from underwriting_api.db.session import get_db
from underwriting_api.errors import register_exception_handlers
from underwriting_api.middleware.correlation import CorrelationMiddleware
from underwriting_api.middleware.logging import RequestLoggingMiddleware
from underwriting_api.routers import applications, runs


# ── Stable test IDs ───────────────────────────────────────────────────────────

TEST_APP_ID = "aaaaaaaa-1111-1111-1111-000000000001"
TEST_RUN_ID = "bbbbbbbb-2222-2222-2222-000000000002"
TEST_ASSESSMENT_ID = "cccccccc-3333-3333-3333-000000000003"


# ── Settings ──────────────────────────────────────────────────────────────────

@pytest.fixture(scope="session")
def test_settings() -> Settings:
    return Settings(
        environment="local",
        dev_bypass_auth=True,
        dev_user_role="underwriter",
        database_url="postgresql://underwriting:underwriting@localhost:5432/underwriting",
        redis_url="redis://localhost:6379/0",
        redis_task_queue_key="underwriting:task_queue",
        okta_domain="",
        okta_jwks_uri="",
    )


# ── App factory ───────────────────────────────────────────────────────────────

def _make_test_app(settings: Settings) -> FastAPI:
    """Full test app: all middleware, exception handlers, and routers."""
    app = FastAPI()
    app.add_middleware(RequestLoggingMiddleware)
    app.add_middleware(CorrelationMiddleware)
    register_exception_handlers(app)
    app.include_router(applications.router)
    app.include_router(runs.router)

    # Override settings DI so no real Okta / env vars needed
    app.dependency_overrides[get_settings] = lambda: settings

    # Override get_db so no real PostgreSQL connection is attempted.
    # The yielded session is an AsyncMock; operations functions are patched
    # per-test before the session is used.
    async def _mock_db():  # type: ignore[no-untyped-def]
        mock_session = AsyncMock(spec=AsyncSession)
        yield mock_session

    app.dependency_overrides[get_db] = _mock_db

    return app


@pytest.fixture(scope="session")
def app(test_settings: Settings) -> FastAPI:
    return _make_test_app(test_settings)


@pytest.fixture(scope="session")
def client(app: FastAPI) -> TestClient:
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c  # type: ignore[misc]


# ── Common request headers ────────────────────────────────────────────────────

@pytest.fixture
def dev_underwriter_headers() -> dict[str, str]:
    return {"X-Dev-User": "test-underwriter", "X-Dev-Role": "underwriter"}


@pytest.fixture
def dev_admin_headers() -> dict[str, str]:
    return {"X-Dev-User": "test-admin", "X-Dev-Role": "admin"}


@pytest.fixture
def dev_reviewer_headers() -> dict[str, str]:
    return {"X-Dev-User": "test-reviewer", "X-Dev-Role": "reviewer"}


# ── Canonical request body ────────────────────────────────────────────────────

@pytest.fixture
def submit_body() -> dict[str, Any]:
    return {
        "applicant": {
            "applicant_id": "APPL-TEST-001",
            "name": "Jane Smith",
            "dob": "1980-06-15",
            "address": "123 Main Street, Springfield, IL",
            "gender": "female",
            "height_inches": 65,
            "weight_lbs": 140,
            "nicotine_status": "never",
            "medical_conditions": [],
            "current_medications": [],
            "family_history": [],
            "occupation": "teacher",
            "hazardous_activities": [],
            "annual_income": 85000.0,
        },
        "coverage_request": {
            "line_of_business": "term_life",
            "face_amount": 500000.0,
            "benefit_period_years": 20,
            "requested_premium": None,
            "premium_mode": "monthly",
            "effective_date": "2024-07-01",
            "riders": [],
        },
        "submitted_documents": [],
    }


# ── Row factories ─────────────────────────────────────────────────────────────

def make_application_row(
    app_id: str = TEST_APP_ID,
    status: str = "submitted",
) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    return {
        "application_id": app_id,
        "applicant_id": "APPL-TEST-001",
        "applicant_name": "Jane Smith",
        "applicant_dob": "1980-06-15",
        "line_of_business": "term_life",
        "requested_limit": 500000.0,  # DB column name; maps to face_amount in API response
        "effective_date": "2024-07-01",
        "status": status,
        "submitted_by": "test-underwriter",
        "submitted_at": now,
        "created_at": now,
        "updated_at": now,
    }


def make_pending_run_row(
    run_id: str = TEST_RUN_ID,
    app_id: str = TEST_APP_ID,
    status: str = "queued",
) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    return {
        "run_id": run_id,
        "application_id": app_id,
        "status": status,
        "current_node": None,
        "started_at": now,
        "completed_at": None,
        "updated_at": now,
    }


def make_assessment_row(
    run_id: str = TEST_RUN_ID,
    app_id: str = TEST_APP_ID,
    recommendation: str = "approve",
) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    return {
        "assessment_id": TEST_ASSESSMENT_ID,
        "application_id": app_id,
        "run_id": run_id,
        "status": "completed",
        "recommendation": recommendation,
        "confidence_score": 0.91,
        "composite_risk_score": 42.0,
        "reasoning_narrative": "Applicant meets all underwriting criteria.",
        "suggested_conditions": [],
        "underwriting_class": "preferred",
        "table_rating": None,
        "flat_extra_per_thousand": None,
        "human_review_required": False,
        "human_review_reason": None,
        "risk_flags": [],
        "blocker_rules_failed": False,
        "failure_node": None,
        "failure_reason": None,
        "workflow_version": "3.0.0",
        "run_status": "complete",
        "current_node": "output_formatter",
        "started_at": now,
        "completed_at": now,
    }
