"""
JWT authentication and RBAC middleware.

Auth flow:
  1. Local dev (ENVIRONMENT=local, DEV_BYPASS_AUTH=true):
     - X-Dev-User header → UserContext(user_id=header_value, role=X-Dev-Role or dev_user_role)
     - No JWT required; X-Dev-User missing → 401
     - The dev bypass is REJECTED in all non-local environments regardless of header presence.

  2. Production (all other environments):
     - Requires: Authorization: Bearer <jwt>
     - Fetches JWKS from okta_jwks_uri (cached with 5-minute TTL)
     - Validates: signature, algorithm, audience, expiry
     - Extracts: sub → user_id, custom "role" claim → role
     - Raises 401 on invalid/expired token, 403 on insufficient role

RBAC:
  - Roles: underwriter, senior_underwriter, reviewer, manager, admin
  - require_roles(*roles) is a FastAPI dependency factory
  - Endpoints declare their role requirements via Depends(require_roles(...))
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

import httpx
from fastapi import Depends, Header, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from underwriting_api.config import Settings, get_settings
from underwriting_api.errors import AuthenticationError, AuthorizationError

_VALID_ROLES = {"underwriter", "senior_underwriter", "reviewer", "manager", "admin"}

# Simple in-process JWKS cache: {url: (fetched_at, jwks_payload)}
_jwks_cache: dict[str, tuple[float, Any]] = {}
_JWKS_TTL = 300.0  # seconds


@dataclass
class UserContext:
    user_id: str
    role: str
    email: str = ""
    is_dev_user: bool = False
    raw_claims: dict = field(default_factory=dict)


async def _fetch_jwks(jwks_uri: str) -> Any:
    now = time.monotonic()
    if jwks_uri in _jwks_cache:
        fetched_at, cached = _jwks_cache[jwks_uri]
        if now - fetched_at < _JWKS_TTL:
            return cached

    async with httpx.AsyncClient(timeout=5.0) as client:
        resp = await client.get(jwks_uri)
        resp.raise_for_status()
        jwks = resp.json()

    _jwks_cache[jwks_uri] = (now, jwks)
    return jwks


async def _validate_jwt(token: str, settings: Settings) -> UserContext:
    """Validate JWT against Okta JWKS and extract claims."""
    try:
        from jose import JWTError, jwk, jwt as jose_jwt
        from jose.utils import base64url_decode
    except ImportError as exc:
        raise AuthenticationError("JWT library not available") from exc

    try:
        jwks = await _fetch_jwks(settings.okta_jwks_uri)
        payload = jose_jwt.decode(
            token,
            jwks,
            algorithms=[settings.jwt_algorithm],
            audience=settings.okta_audience,
        )
    except Exception as exc:
        raise AuthenticationError(f"Invalid or expired token: {type(exc).__name__}") from exc

    user_id = payload.get("sub", "")
    role = payload.get("role") or payload.get("underwriting_role") or "underwriter"
    email = payload.get("email", "")

    if not user_id:
        raise AuthenticationError("Token missing sub claim")
    if role not in _VALID_ROLES:
        role = "underwriter"  # safe default for unknown roles

    return UserContext(user_id=user_id, role=role, email=email, raw_claims=payload)


_bearer_scheme = HTTPBearer(auto_error=False)


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    x_dev_user: str | None = Header(default=None),
    x_dev_role: str | None = Header(default=None),
    settings: Settings = Depends(get_settings),
) -> UserContext:
    """
    FastAPI dependency that returns a UserContext for the current request.

    Dev bypass is only active when ENVIRONMENT=local AND DEV_BYPASS_AUTH=true.
    All other configurations require a valid JWT in the Authorization header.
    """
    # Dev bypass — local environment only
    if settings.environment == "local" and settings.dev_bypass_auth:
        if not x_dev_user:
            raise AuthenticationError(
                "Local dev mode: supply X-Dev-User header (e.g., X-Dev-User: underwriter)"
            )
        role = x_dev_role or settings.dev_user_role
        if role not in _VALID_ROLES:
            role = settings.dev_user_role
        return UserContext(user_id=x_dev_user, role=role, is_dev_user=True)

    # Production JWT path
    if not credentials:
        raise AuthenticationError("Authorization header with Bearer token required")

    return await _validate_jwt(credentials.credentials, settings)


def require_roles(*allowed_roles: str):
    """
    FastAPI dependency factory for RBAC.

    Usage:
        @router.post("/endpoint")
        async def handler(user: UserContext = Depends(require_roles("underwriter", "admin"))):
            ...
    """
    async def _check(user: UserContext = Depends(get_current_user)) -> UserContext:
        if user.role not in allowed_roles:
            raise AuthorizationError(required_role=", ".join(allowed_roles))
        return user
    return _check
