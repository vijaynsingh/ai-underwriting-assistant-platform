"""
Unit tests for JWT auth middleware.

Tests get_current_user() directly (bypassing HTTP) to verify:
  - Dev bypass logic (environment=local, DEV_BYPASS_AUTH=true)
  - Production JWT validation path
  - Role extraction and fallback behavior
  - Error cases: missing header, invalid token, non-local dev bypass attempt
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from underwriting_api.config import Settings
from underwriting_api.errors import AuthenticationError
from underwriting_api.middleware.auth import UserContext, get_current_user


# ── Dev bypass path ───────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_dev_bypass_returns_user_context(local_settings: Settings) -> None:
    """X-Dev-User header in local mode → UserContext with is_dev_user=True."""
    user = await get_current_user(
        request=MagicMock(),
        credentials=None,
        x_dev_user="alice",
        x_dev_role="underwriter",
        settings=local_settings,
    )
    assert user.user_id == "alice"
    assert user.role == "underwriter"
    assert user.is_dev_user is True


@pytest.mark.asyncio
async def test_dev_bypass_uses_default_role_when_x_dev_role_absent(local_settings: Settings) -> None:
    """When X-Dev-Role header is absent, falls back to dev_user_role from settings."""
    user = await get_current_user(
        request=MagicMock(),
        credentials=None,
        x_dev_user="bob",
        x_dev_role=None,
        settings=local_settings,
    )
    assert user.role == local_settings.dev_user_role
    assert user.is_dev_user is True


@pytest.mark.asyncio
async def test_dev_bypass_unknown_role_falls_back_to_default(local_settings: Settings) -> None:
    """Unknown X-Dev-Role value falls back to dev_user_role (not rejected) in local mode."""
    user = await get_current_user(
        request=MagicMock(),
        credentials=None,
        x_dev_user="charlie",
        x_dev_role="super_admin",  # not in _VALID_ROLES
        settings=local_settings,
    )
    assert user.role == local_settings.dev_user_role


@pytest.mark.asyncio
async def test_dev_bypass_senior_underwriter_role_accepted(local_settings: Settings) -> None:
    user = await get_current_user(
        request=MagicMock(),
        credentials=None,
        x_dev_user="diana",
        x_dev_role="senior_underwriter",
        settings=local_settings,
    )
    assert user.role == "senior_underwriter"


@pytest.mark.asyncio
async def test_dev_bypass_missing_x_dev_user_raises_authentication_error(local_settings: Settings) -> None:
    """Dev bypass active but X-Dev-User header absent → 401."""
    with pytest.raises(AuthenticationError):
        await get_current_user(
            request=MagicMock(),
            credentials=None,
            x_dev_user=None,
            x_dev_role=None,
            settings=local_settings,
        )


# ── Dev bypass rejection in non-local environments ────────────────────────────

@pytest.mark.asyncio
async def test_dev_bypass_ignored_in_production(prod_settings: Settings) -> None:
    """X-Dev-User header must be completely ignored outside local environment.
    No credentials → AuthenticationError (not a dev bypass UserContext).
    """
    with pytest.raises(AuthenticationError, match="Authorization header"):
        await get_current_user(
            request=MagicMock(),
            credentials=None,
            x_dev_user="attacker",  # this should be ignored
            x_dev_role="admin",
            settings=prod_settings,
        )


@pytest.mark.asyncio
async def test_local_env_with_dev_bypass_disabled_requires_jwt() -> None:
    """Even in local env, if DEV_BYPASS_AUTH=false, JWT is required."""
    settings = Settings(
        environment="local",
        dev_bypass_auth=False,  # explicitly disabled
        database_url="postgresql://u:p@localhost/db",
        redis_url="redis://localhost:6379/0",
    )
    with pytest.raises(AuthenticationError, match="Authorization header"):
        await get_current_user(
            request=MagicMock(),
            credentials=None,
            x_dev_user="someone",
            x_dev_role="underwriter",
            settings=settings,
        )


# ── Production JWT path ───────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_production_no_credentials_raises_401(prod_settings: Settings) -> None:
    """No Authorization header in production → AuthenticationError."""
    with pytest.raises(AuthenticationError, match="Authorization header"):
        await get_current_user(
            request=MagicMock(),
            credentials=None,
            x_dev_user=None,
            x_dev_role=None,
            settings=prod_settings,
        )


@pytest.mark.asyncio
async def test_production_invalid_jwt_raises_401(prod_settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """Malformed JWT in production → AuthenticationError (wraps jose decode error)."""
    from fastapi.security import HTTPAuthorizationCredentials
    from underwriting_api.middleware import auth as auth_module

    # Patch JWKS fetch to avoid network call
    async def mock_fetch_jwks(jwks_uri: str):  # type: ignore[no-untyped-def]
        return {"keys": []}

    monkeypatch.setattr(auth_module, "_fetch_jwks", mock_fetch_jwks)

    creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials="not.a.valid.jwt")
    with pytest.raises(AuthenticationError):
        await get_current_user(
            request=MagicMock(),
            credentials=creds,
            x_dev_user=None,
            x_dev_role=None,
            settings=prod_settings,
        )
