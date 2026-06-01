"""
Unit tests for RBAC: require_roles() dependency factory.

require_roles() returns an async dependency function. We call it directly
(bypassing FastAPI DI) by passing a UserContext directly, which works because
the Depends() decorator is a FastAPI marker, not a Python default override.
"""

from __future__ import annotations

import pytest

from underwriting_api.errors import AuthorizationError
from underwriting_api.middleware.auth import UserContext, require_roles


def _user(role: str) -> UserContext:
    return UserContext(user_id="test-user", role=role, is_dev_user=True)


# ── Role passes ───────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_exact_role_match_passes() -> None:
    check = require_roles("underwriter")
    result = await check(_user("underwriter"))
    assert result.user_id == "test-user"
    assert result.role == "underwriter"


@pytest.mark.asyncio
async def test_any_of_multiple_roles_passes() -> None:
    check = require_roles("underwriter", "manager", "admin")
    for role in ("underwriter", "manager", "admin"):
        result = await check(_user(role))
        assert result.role == role


@pytest.mark.asyncio
async def test_admin_role_passes_all_checks() -> None:
    """Admin should be allowed by every role check combination."""
    checks = [
        require_roles("underwriter"),
        require_roles("underwriter", "manager"),
        require_roles("admin"),
        require_roles("reviewer", "admin"),
        require_roles("underwriter", "senior_underwriter", "manager", "admin"),
    ]
    for check in checks:
        result = await check(_user("admin"))
        assert result.role == "admin"


@pytest.mark.asyncio
async def test_senior_underwriter_passes_underwriter_role_check() -> None:
    """senior_underwriter should be accepted wherever underwriter is listed."""
    check = require_roles("underwriter", "senior_underwriter", "manager", "admin")
    result = await check(_user("senior_underwriter"))
    assert result.role == "senior_underwriter"


# ── Role blocked ──────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_insufficient_role_raises_authorization_error() -> None:
    check = require_roles("admin", "manager")
    with pytest.raises(AuthorizationError):
        await check(_user("underwriter"))


@pytest.mark.asyncio
async def test_authorization_error_contains_required_roles() -> None:
    check = require_roles("admin")
    with pytest.raises(AuthorizationError) as exc_info:
        await check(_user("reviewer"))
    assert exc_info.value.required_role == "admin"


@pytest.mark.asyncio
async def test_reviewer_blocked_from_submit_endpoint() -> None:
    """Reviewer role is read-only — POST /v1/applications requires underwriter+."""
    submit_check = require_roles("underwriter", "senior_underwriter", "manager", "admin")
    with pytest.raises(AuthorizationError):
        await submit_check(_user("reviewer"))


@pytest.mark.asyncio
async def test_single_role_check_blocks_other_valid_roles() -> None:
    """require_roles("admin") should block even senior_underwriter."""
    check = require_roles("admin")
    for blocked_role in ("underwriter", "senior_underwriter", "reviewer", "manager"):
        with pytest.raises(AuthorizationError):
            await check(_user(blocked_role))
