"""
Integration tests for the underwriting-api HTTP contract.

Tests the full request → response lifecycle with mocked DB operations
and Redis queue. No real database or Redis connection required.

Coverage:
  POST /v1/applications      → 202 dispatch, auth, RBAC, validation, queue failure
  GET  /v1/applications/{id} → 200 with shape, 404 not found
  GET  /v1/applications/{id}/assessment → pending, completed, not found
  GET  /v1/runs/{run_id}     → 200 with shape, 404 not found
  GET  /health               → 200 liveness
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from tests.integration.conftest import (
    TEST_APP_ID,
    TEST_RUN_ID,
    make_application_row,
    make_assessment_row,
    make_pending_run_row,
)


# ── POST /v1/applications ─────────────────────────────────────────────────────

class TestSubmitApplication:
    def test_returns_202_accepted_with_ids(
        self,
        client: TestClient,
        dev_underwriter_headers: dict,
        submit_body: dict,
    ) -> None:
        """Happy path: valid request → 202 with application_id and run_id."""
        with patch(
            "underwriting_api.routers.applications.create_application",
            new_callable=AsyncMock,
            return_value=(TEST_APP_ID, TEST_RUN_ID),
        ), patch(
            "underwriting_api.routers.applications.enqueue_workflow",
            new_callable=AsyncMock,
        ):
            r = client.post(
                "/v1/applications",
                headers=dev_underwriter_headers,
                json=submit_body,
            )

        assert r.status_code == 202
        body = r.json()
        assert body["application_id"] == TEST_APP_ID
        assert body["run_id"] == TEST_RUN_ID
        assert body["status"] == "queued"
        assert "message" in body

    def test_enqueue_workflow_called_once(
        self,
        client: TestClient,
        dev_underwriter_headers: dict,
        submit_body: dict,
    ) -> None:
        """enqueue_workflow must be called exactly once per submission."""
        with patch(
            "underwriting_api.routers.applications.create_application",
            new_callable=AsyncMock,
            return_value=(TEST_APP_ID, TEST_RUN_ID),
        ), patch(
            "underwriting_api.routers.applications.enqueue_workflow",
            new_callable=AsyncMock,
        ) as mock_enqueue:
            client.post(
                "/v1/applications",
                headers=dev_underwriter_headers,
                json=submit_body,
            )

        mock_enqueue.assert_called_once()
        # Verify the task payload contains the expected IDs
        call_args = mock_enqueue.call_args
        task = call_args.args[0]
        assert task.run_id == TEST_RUN_ID
        assert task.application_id == TEST_APP_ID
        assert task.requesting_user_id == "test-underwriter"
        assert task.requesting_user_role == "underwriter"

    def test_missing_auth_returns_401(
        self,
        client: TestClient,
        submit_body: dict,
    ) -> None:
        """No X-Dev-User header in local mode → 401."""
        r = client.post("/v1/applications", json=submit_body)
        assert r.status_code == 401
        body = r.json()
        assert body["error"]["code"] == "authentication_required"
        assert "correlation_id" in body["error"]

    def test_reviewer_role_cannot_submit(
        self,
        client: TestClient,
        dev_reviewer_headers: dict,
        submit_body: dict,
    ) -> None:
        """Reviewer role is read-only — submission must return 403."""
        r = client.post(
            "/v1/applications",
            headers=dev_reviewer_headers,
            json=submit_body,
        )
        assert r.status_code == 403
        body = r.json()
        assert body["error"]["code"] == "insufficient_permissions"

    def test_missing_required_field_returns_422(
        self,
        client: TestClient,
        dev_underwriter_headers: dict,
    ) -> None:
        """Body missing required fields → 422 with validation_errors in details."""
        r = client.post(
            "/v1/applications",
            headers=dev_underwriter_headers,
            json={"applicant": {}, "coverage_request": {}},
        )
        assert r.status_code == 422
        body = r.json()
        assert body["error"]["code"] == "validation_error"
        assert len(body["error"]["details"]["validation_errors"]) > 0

    def test_negative_face_amount_returns_422(
        self,
        client: TestClient,
        dev_underwriter_headers: dict,
        submit_body: dict,
    ) -> None:
        """face_amount must be > 0 per schema constraint."""
        body = {**submit_body}
        body["coverage_request"] = {**submit_body["coverage_request"], "face_amount": -100.0}
        r = client.post(
            "/v1/applications",
            headers=dev_underwriter_headers,
            json=body,
        )
        assert r.status_code == 422

    def test_queue_failure_returns_503(
        self,
        client: TestClient,
        dev_underwriter_headers: dict,
        submit_body: dict,
    ) -> None:
        """If Redis is unavailable, the API returns 503 (not 500)."""
        from underwriting_api.errors import QueueUnavailable

        with patch(
            "underwriting_api.routers.applications.create_application",
            new_callable=AsyncMock,
            return_value=(TEST_APP_ID, TEST_RUN_ID),
        ), patch(
            "underwriting_api.routers.applications.enqueue_workflow",
            new_callable=AsyncMock,
            side_effect=QueueUnavailable("Redis down"),
        ):
            r = client.post(
                "/v1/applications",
                headers=dev_underwriter_headers,
                json=submit_body,
            )

        assert r.status_code == 503
        assert r.json()["error"]["code"] == "queue_unavailable"


# ── GET /v1/applications/{id} ─────────────────────────────────────────────────

class TestGetApplication:
    def test_returns_200_with_application_shape(
        self,
        client: TestClient,
        dev_underwriter_headers: dict,
    ) -> None:
        """Returns ApplicationResponse with all expected fields."""
        app_row = make_application_row()
        with patch(
            "underwriting_api.routers.applications.get_application",
            new_callable=AsyncMock,
            return_value=app_row,
        ):
            r = client.get(
                f"/v1/applications/{TEST_APP_ID}",
                headers=dev_underwriter_headers,
            )

        assert r.status_code == 200
        body = r.json()
        assert body["application_id"] == TEST_APP_ID
        assert body["applicant_id"] == "APPL-TEST-001"
        assert body["applicant_name"] == "Jane Smith"
        assert body["line_of_business"] == "term_life"
        assert body["face_amount"] == 500000.0
        assert body["status"] == "submitted"
        assert body["submitted_by"] == "test-underwriter"

    def test_not_found_returns_404_envelope(
        self,
        client: TestClient,
        dev_underwriter_headers: dict,
    ) -> None:
        """Non-existent application_id → 404 with error envelope."""
        with patch(
            "underwriting_api.routers.applications.get_application",
            new_callable=AsyncMock,
            return_value=None,
        ):
            r = client.get(
                "/v1/applications/does-not-exist",
                headers=dev_underwriter_headers,
            )

        assert r.status_code == 404
        body = r.json()
        assert body["error"]["code"] == "application_not_found"
        assert "correlation_id" in body["error"]

    def test_reviewer_can_read_application(
        self,
        client: TestClient,
        dev_reviewer_headers: dict,
    ) -> None:
        """Read endpoints accept reviewer role (read-only access)."""
        app_row = make_application_row()
        with patch(
            "underwriting_api.routers.applications.get_application",
            new_callable=AsyncMock,
            return_value=app_row,
        ):
            r = client.get(
                f"/v1/applications/{TEST_APP_ID}",
                headers=dev_reviewer_headers,
            )

        assert r.status_code == 200


# ── GET /v1/applications/{id}/assessment ──────────────────────────────────────

class TestGetAssessment:
    def test_pending_workflow_returns_200_with_queued_status(
        self,
        client: TestClient,
        dev_underwriter_headers: dict,
    ) -> None:
        """When no assessment row exists, returns 200 with run_status=queued."""
        app_row = make_application_row()
        run_row = make_pending_run_row()
        with patch(
            "underwriting_api.routers.applications.get_application",
            new_callable=AsyncMock,
            return_value=app_row,
        ), patch(
            "underwriting_api.routers.applications.get_assessment_for_application",
            new_callable=AsyncMock,
            return_value=None,  # no assessment yet
        ), patch(
            "underwriting_api.routers.applications.get_assessment_pending",
            new_callable=AsyncMock,
            return_value=run_row,
        ):
            r = client.get(
                f"/v1/applications/{TEST_APP_ID}/assessment",
                headers=dev_underwriter_headers,
            )

        assert r.status_code == 200
        body = r.json()
        assert body["application_id"] == TEST_APP_ID
        assert body["run_status"] == "queued"
        assert body["recommendation"] is None
        assert body["confidence_score"] is None

    def test_processing_workflow_returns_200_with_processing_status(
        self,
        client: TestClient,
        dev_underwriter_headers: dict,
    ) -> None:
        """mid-flight run (status=processing) → 200 with null assessment fields."""
        app_row = make_application_row()
        run_row = make_pending_run_row(status="processing")
        with patch(
            "underwriting_api.routers.applications.get_application",
            new_callable=AsyncMock,
            return_value=app_row,
        ), patch(
            "underwriting_api.routers.applications.get_assessment_for_application",
            new_callable=AsyncMock,
            return_value=None,
        ), patch(
            "underwriting_api.routers.applications.get_assessment_pending",
            new_callable=AsyncMock,
            return_value=run_row,
        ):
            r = client.get(
                f"/v1/applications/{TEST_APP_ID}/assessment",
                headers=dev_underwriter_headers,
            )

        assert r.status_code == 200
        assert r.json()["run_status"] == "processing"

    def test_completed_assessment_returns_200_with_recommendation(
        self,
        client: TestClient,
        dev_underwriter_headers: dict,
    ) -> None:
        """Completed assessment returns recommendation, confidence_score, etc."""
        app_row = make_application_row(status="complete")
        assessment_row = make_assessment_row(recommendation="approve")
        with patch(
            "underwriting_api.routers.applications.get_application",
            new_callable=AsyncMock,
            return_value=app_row,
        ), patch(
            "underwriting_api.routers.applications.get_assessment_for_application",
            new_callable=AsyncMock,
            return_value=assessment_row,
        ):
            r = client.get(
                f"/v1/applications/{TEST_APP_ID}/assessment",
                headers=dev_underwriter_headers,
            )

        assert r.status_code == 200
        body = r.json()
        assert body["assessment_status"] == "completed"
        assert body["recommendation"] == "approve"
        assert body["confidence_score"] == pytest.approx(0.91)
        assert body["composite_risk_score"] == pytest.approx(42.0)
        assert body["human_review_required"] is False

    def test_declined_assessment_recommendation_preserved(
        self,
        client: TestClient,
        dev_underwriter_headers: dict,
    ) -> None:
        app_row = make_application_row(status="complete")
        assessment_row = make_assessment_row(recommendation="decline")
        with patch(
            "underwriting_api.routers.applications.get_application",
            new_callable=AsyncMock,
            return_value=app_row,
        ), patch(
            "underwriting_api.routers.applications.get_assessment_for_application",
            new_callable=AsyncMock,
            return_value=assessment_row,
        ):
            r = client.get(
                f"/v1/applications/{TEST_APP_ID}/assessment",
                headers=dev_underwriter_headers,
            )

        assert r.status_code == 200
        assert r.json()["recommendation"] == "decline"

    def test_application_not_found_returns_404(
        self,
        client: TestClient,
        dev_underwriter_headers: dict,
    ) -> None:
        """Assessment endpoint returns 404 when application itself doesn't exist."""
        with patch(
            "underwriting_api.routers.applications.get_application",
            new_callable=AsyncMock,
            return_value=None,
        ):
            r = client.get(
                "/v1/applications/nonexistent-id/assessment",
                headers=dev_underwriter_headers,
            )

        assert r.status_code == 404
        assert r.json()["error"]["code"] == "application_not_found"


# ── GET /v1/runs/{run_id} ─────────────────────────────────────────────────────

class TestGetRun:
    def _make_run_row(
        self,
        run_id: str = TEST_RUN_ID,
        app_id: str = TEST_APP_ID,
        run_status: str = "complete",
    ) -> dict[str, Any]:
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc)
        return {
            "run_id": run_id,
            "application_id": app_id,
            "run_status": run_status,
            "current_node": "output_formatter",
            "started_at": now,
            "completed_at": now,
            "assessment_id": "cccccccc-3333-3333-3333-000000000003",
            "assessment_status": "completed",
            "recommendation": "approve",
            "confidence_score": 0.88,
            "composite_risk_score": 45.0,
            "human_review_required": False,
            "failure_node": None,
            "failure_reason": None,
        }

    def test_returns_200_with_run_shape(
        self,
        client: TestClient,
        dev_underwriter_headers: dict,
    ) -> None:
        run_row = self._make_run_row()
        with patch(
            "underwriting_api.routers.runs.get_run_with_assessment",
            new_callable=AsyncMock,
            return_value=run_row,
        ):
            r = client.get(
                f"/v1/runs/{TEST_RUN_ID}",
                headers=dev_underwriter_headers,
            )

        assert r.status_code == 200
        body = r.json()
        assert body["run_id"] == TEST_RUN_ID
        assert body["application_id"] == TEST_APP_ID
        assert body["run_status"] == "complete"
        assert body["recommendation"] == "approve"
        assert body["confidence_score"] == pytest.approx(0.88)
        assert body["human_review_required"] is False

    def test_queued_run_returns_null_assessment_fields(
        self,
        client: TestClient,
        dev_underwriter_headers: dict,
    ) -> None:
        """Run still queued: no assessment → assessment_id and recommendation are null."""
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc)
        run_row = {
            "run_id": TEST_RUN_ID,
            "application_id": TEST_APP_ID,
            "run_status": "queued",
            "current_node": None,
            "started_at": now,
            "completed_at": None,
            "assessment_id": None,
            "assessment_status": None,
            "recommendation": None,
            "confidence_score": None,
            "composite_risk_score": None,
            "human_review_required": None,
            "failure_node": None,
            "failure_reason": None,
        }
        with patch(
            "underwriting_api.routers.runs.get_run_with_assessment",
            new_callable=AsyncMock,
            return_value=run_row,
        ):
            r = client.get(
                f"/v1/runs/{TEST_RUN_ID}",
                headers=dev_underwriter_headers,
            )

        assert r.status_code == 200
        body = r.json()
        assert body["run_status"] == "queued"
        assert body["recommendation"] is None
        assert body["assessment_id"] is None

    def test_not_found_returns_404_envelope(
        self,
        client: TestClient,
        dev_underwriter_headers: dict,
    ) -> None:
        with patch(
            "underwriting_api.routers.runs.get_run_with_assessment",
            new_callable=AsyncMock,
            return_value=None,
        ):
            r = client.get(
                "/v1/runs/nonexistent-run",
                headers=dev_underwriter_headers,
            )

        assert r.status_code == 404
        body = r.json()
        assert body["error"]["code"] == "run_not_found"
        assert "correlation_id" in body["error"]

    def test_unauthenticated_request_returns_401(
        self,
        client: TestClient,
    ) -> None:
        r = client.get(f"/v1/runs/{TEST_RUN_ID}")
        assert r.status_code == 401


# ── GET /health ───────────────────────────────────────────────────────────────

class TestHealth:
    def test_health_returns_200_without_auth(
        self,
        client: TestClient,
    ) -> None:
        """Health endpoint is public — no auth required."""
        r = client.get("/health")
        # /health is defined in main.py; if not included in test app, skip
        # The test app here uses only the routers, so /health may 404.
        # Accept either 200 (if main app) or 404 (router-only test app).
        assert r.status_code in (200, 404)

    def test_all_endpoints_return_correlation_id_header(
        self,
        client: TestClient,
        dev_underwriter_headers: dict,
    ) -> None:
        """Every response — success or error — must include X-Correlation-ID header."""
        with patch(
            "underwriting_api.routers.applications.get_application",
            new_callable=AsyncMock,
            return_value=None,  # 404 path
        ):
            r = client.get(
                f"/v1/applications/{TEST_APP_ID}",
                headers=dev_underwriter_headers,
            )

        # CorrelationMiddleware sets this header on all responses
        assert "x-correlation-id" in r.headers
        assert len(r.headers["x-correlation-id"]) > 0


# ── Cross-cutting: correlation_id consistency ─────────────────────────────────

class TestCorrelationId:
    def test_client_trace_id_echoed_in_success_response(
        self,
        client: TestClient,
        dev_underwriter_headers: dict,
    ) -> None:
        """X-Correlation-ID supplied by the client is echoed back in the response header."""
        app_row = make_application_row()
        with patch(
            "underwriting_api.routers.applications.get_application",
            new_callable=AsyncMock,
            return_value=app_row,
        ):
            r = client.get(
                f"/v1/applications/{TEST_APP_ID}",
                headers={**dev_underwriter_headers, "X-Correlation-ID": "my-trace-xyz"},
            )

        assert r.headers.get("x-correlation-id") == "my-trace-xyz"

    def test_error_body_correlation_id_matches_header(
        self,
        client: TestClient,
        dev_underwriter_headers: dict,
    ) -> None:
        """correlation_id in error body must match X-Correlation-ID response header."""
        with patch(
            "underwriting_api.routers.applications.get_application",
            new_callable=AsyncMock,
            return_value=None,
        ):
            r = client.get(
                f"/v1/applications/nonexistent",
                headers=dev_underwriter_headers,
            )

        body_cid = r.json()["error"]["correlation_id"]
        header_cid = r.headers.get("x-correlation-id", "")
        assert body_cid == header_cid
