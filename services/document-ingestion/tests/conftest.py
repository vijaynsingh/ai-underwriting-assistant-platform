"""
Shared pytest fixtures.

Integration test fixtures (db_engine, db_conn) require a running PostgreSQL
instance. They are skipped automatically when TEST_DATABASE_URL is not set.

Run integration tests:
    docker compose up -d postgres migrate
    TEST_DATABASE_URL=postgresql+asyncpg://underwriting:underwriting@localhost:5432/underwriting \
      pytest tests/integration/ -v
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import pytest_asyncio

FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.fixture
def sample_policy_path() -> str:
    return str(FIXTURES_DIR / "sample_life_policy.txt")


@pytest.fixture
def sample_policy_text() -> str:
    return (FIXTURES_DIR / "sample_life_policy.txt").read_text()


# ── Integration fixtures (require running PostgreSQL) ─────────────────────────

def _integration_db_url() -> str | None:
    return os.environ.get("TEST_DATABASE_URL")


@pytest_asyncio.fixture
async def db_engine():
    url = _integration_db_url()
    if not url:
        pytest.skip("TEST_DATABASE_URL not set — skipping integration test")

    from sqlalchemy.ext.asyncio import create_async_engine

    engine = create_async_engine(url, pool_pre_ping=True)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def db_conn(db_engine):
    async with db_engine.connect() as conn:
        yield conn
