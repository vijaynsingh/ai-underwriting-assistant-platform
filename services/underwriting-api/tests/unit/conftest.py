"""
Unit test fixtures for underwriting-api.

Unit tests test individual components (auth middleware, RBAC, error handlers)
in isolation — no real database or Redis connections required.
"""

from __future__ import annotations

import pytest

from underwriting_api.config import Settings


@pytest.fixture
def local_settings() -> Settings:
    """Settings configured for local dev: dev bypass active, no real Okta."""
    return Settings(
        environment="local",
        dev_bypass_auth=True,
        dev_user_role="underwriter",
        database_url="postgresql://underwriting:underwriting@localhost:5432/underwriting",
        redis_url="redis://localhost:6379/0",
        okta_domain="",
        okta_jwks_uri="",
    )


@pytest.fixture
def prod_settings() -> Settings:
    """Settings configured for production: JWT required, no dev bypass."""
    return Settings(
        environment="production",
        dev_bypass_auth=False,
        okta_domain="https://example.okta.com",
        okta_audience="api://underwriting",
        okta_jwks_uri="https://example.okta.com/oauth2/v1/keys",
        jwt_algorithm="RS256",
        database_url="postgresql://underwriting:underwriting@localhost:5432/underwriting",
        redis_url="redis://localhost:6379/0",
    )
