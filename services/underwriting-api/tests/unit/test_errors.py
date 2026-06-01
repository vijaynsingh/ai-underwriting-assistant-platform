"""
Unit tests for error response shapes.

Every error response must conform to the envelope:
  {
    "error": {
      "code":           "snake_case",
      "message":        "Human-readable",
      "correlation_id": "uuid-or-client-supplied",
      "details":        {}
    }
  }

Tests use a minimal FastAPI app that triggers each exception handler,
verifying status code, envelope shape, and correlation_id propagation.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from underwriting_api.errors import (
    ApplicationNotFound,
    AssessmentNotFound,
    AuthenticationError,
    AuthorizationError,
    DuplicateApplication,
    QueueUnavailable,
    RunNotFound,
    register_exception_handlers,
)
from underwriting_api.middleware.correlation import CorrelationMiddleware


# ── Test app setup ────────────────────────────────────────────────────────────

def _make_error_test_app() -> FastAPI:
    """Minimal app with only middleware + exception handlers and trigger routes."""
    app = FastAPI()
    app.add_middleware(CorrelationMiddleware)
    register_exception_handlers(app)

    @app.get("/raise/app-not-found")
    async def _app_not_found():  # type: ignore[no-untyped-def]
        raise ApplicationNotFound("app-uuid-123")

    @app.get("/raise/assessment-not-found")
    async def _assessment_not_found():  # type: ignore[no-untyped-def]
        raise AssessmentNotFound("app-uuid-456")

    @app.get("/raise/run-not-found")
    async def _run_not_found():  # type: ignore[no-untyped-def]
        raise RunNotFound("run-uuid-789")

    @app.get("/raise/duplicate")
    async def _duplicate():  # type: ignore[no-untyped-def]
        raise DuplicateApplication("APPL-001", "term_life")

    @app.get("/raise/auth")
    async def _auth():  # type: ignore[no-untyped-def]
        raise AuthenticationError("Token missing or expired")

    @app.get("/raise/authz")
    async def _authz():  # type: ignore[no-untyped-def]
        raise AuthorizationError(required_role="admin")

    @app.get("/raise/queue")
    async def _queue():  # type: ignore[no-untyped-def]
        raise QueueUnavailable("Redis connection refused")

    @app.get("/raise/unexpected")
    async def _unexpected():  # type: ignore[no-untyped-def]
        raise RuntimeError("something broke unexpectedly")

    @app.post("/raise/validation")
    async def _validation(body: dict):  # type: ignore[no-untyped-def]
        pass

    return app


@pytest.fixture(scope="module")
def client() -> TestClient:
    app = _make_error_test_app()
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c  # type: ignore[misc]


# ── Helpers ───────────────────────────────────────────────────────────────────

def _assert_error_envelope(response, expected_status: int, expected_code: str) -> dict:  # type: ignore[no-untyped-def]
    assert response.status_code == expected_status, (
        f"Expected {expected_status}, got {response.status_code}: {response.text}"
    )
    body = response.json()
    assert "error" in body, f"Response missing 'error' key: {body}"
    err = body["error"]
    assert err["code"] == expected_code, f"code mismatch: {err['code']!r} != {expected_code!r}"
    assert isinstance(err["message"], str) and err["message"], "message must be a non-empty string"
    assert isinstance(err["correlation_id"], str) and err["correlation_id"], (
        "correlation_id must be a non-empty string"
    )
    return err


# ── 404 cases ─────────────────────────────────────────────────────────────────

def test_application_not_found_returns_404_envelope(client: TestClient) -> None:
    r = client.get("/raise/app-not-found")
    err = _assert_error_envelope(r, 404, "application_not_found")
    assert "app-uuid-123" in err["message"]


def test_assessment_not_found_returns_404_envelope(client: TestClient) -> None:
    r = client.get("/raise/assessment-not-found")
    _assert_error_envelope(r, 404, "assessment_not_found")


def test_run_not_found_returns_404_envelope(client: TestClient) -> None:
    r = client.get("/raise/run-not-found")
    err = _assert_error_envelope(r, 404, "run_not_found")
    assert "run-uuid-789" in err["message"]


# ── 409 conflict ──────────────────────────────────────────────────────────────

def test_duplicate_application_returns_409_envelope(client: TestClient) -> None:
    r = client.get("/raise/duplicate")
    err = _assert_error_envelope(r, 409, "duplicate_application")
    # Message must identify the applicant and LOB
    assert "APPL-001" in err["message"]
    assert "term_life" in err["message"]


# ── 401 / 403 ─────────────────────────────────────────────────────────────────

def test_authentication_error_returns_401_envelope(client: TestClient) -> None:
    r = client.get("/raise/auth")
    err = _assert_error_envelope(r, 401, "authentication_required")
    assert "Token" in err["message"]


def test_authorization_error_returns_403_envelope(client: TestClient) -> None:
    r = client.get("/raise/authz")
    err = _assert_error_envelope(r, 403, "insufficient_permissions")
    # required_role must be in details
    assert err["details"].get("required_role") == "admin"


# ── 503 service unavailable ───────────────────────────────────────────────────

def test_queue_unavailable_returns_503_envelope(client: TestClient) -> None:
    r = client.get("/raise/queue")
    _assert_error_envelope(r, 503, "queue_unavailable")


# ── 500 internal error ────────────────────────────────────────────────────────

def test_unexpected_exception_returns_500_envelope(client: TestClient) -> None:
    """Unhandled exceptions must not leak stack traces — return 500 with envelope."""
    r = client.get("/raise/unexpected")
    err = _assert_error_envelope(r, 500, "internal_error")
    # Raw exception message must NOT be in the response
    assert "something broke" not in err["message"]


# ── 422 validation error ──────────────────────────────────────────────────────

def test_validation_error_returns_422_envelope(client: TestClient) -> None:
    """Invalid request body triggers RequestValidationError → wrapped in envelope."""
    r = client.post(
        "/raise/validation",
        content="this is not json at all",
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 422
    body = r.json()
    assert "error" in body
    err = body["error"]
    assert err["code"] == "validation_error"
    assert "validation_errors" in err["details"]
    assert isinstance(err["details"]["validation_errors"], list)
    assert len(err["details"]["validation_errors"]) > 0


# ── Correlation ID propagation ────────────────────────────────────────────────

def test_error_body_contains_correlation_id(client: TestClient) -> None:
    """Every error response body must include a non-empty correlation_id."""
    r = client.get("/raise/app-not-found")
    assert len(r.json()["error"]["correlation_id"]) > 0


def test_client_supplied_correlation_id_echoed_in_error(client: TestClient) -> None:
    """If X-Correlation-ID is supplied by the client, it must appear in the error body."""
    r = client.get(
        "/raise/app-not-found",
        headers={"X-Correlation-ID": "client-trace-abc-123"},
    )
    assert r.json()["error"]["correlation_id"] == "client-trace-abc-123"


def test_correlation_id_generated_when_absent(client: TestClient) -> None:
    """When no X-Correlation-ID header is supplied, middleware generates a UUID."""
    r = client.get("/raise/run-not-found")
    cid = r.json()["error"]["correlation_id"]
    # Should look like a UUID4 (length 36, contains hyphens)
    assert len(cid) == 36
    assert cid.count("-") == 4
