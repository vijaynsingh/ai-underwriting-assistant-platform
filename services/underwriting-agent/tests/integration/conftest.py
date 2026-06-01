"""
Integration test fixtures.

Requires a running PostgreSQL instance with the schema applied.
Uses the TEST_DATABASE_URL env var (postgresql+asyncpg://...).

Run:
  docker compose up -d postgres migrate
  TEST_DATABASE_URL=postgresql+asyncpg://underwriting:underwriting@localhost:5432/underwriting \
    pytest tests/integration/ -v
"""

from __future__ import annotations

import os
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from underwriting_agent.config import AgentSettings


def _test_db_url() -> str:
    url = os.getenv("TEST_DATABASE_URL", "")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set — skipping integration tests")
    return url


@pytest.fixture(scope="session")
def db_engine() -> AsyncEngine:
    return create_async_engine(_test_db_url(), echo=False, pool_pre_ping=True)


@pytest.fixture
def settings() -> AgentSettings:
    return AgentSettings(
        environment="test",
        openai_api_key="",  # fallback synthesizer
        human_review_confidence_threshold=0.72,
        human_review_risk_score_threshold=85.0,
        max_workflow_iterations=3,
        database_url=_test_db_url().replace("postgresql+asyncpg://", "postgresql://"),
        retrieval_base_url="http://localhost:8002",
    )


@pytest.fixture
def unique_applicant_id() -> str:
    return f"TEST-{uuid.uuid4().hex[:8].upper()}"
