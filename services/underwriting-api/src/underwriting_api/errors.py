"""
Consistent API error schema and FastAPI exception handlers.

All error responses follow this envelope:
  {
    "error": {
      "code":           "snake_case_error_code",
      "message":        "Human-readable message",
      "correlation_id": "uuid-per-request",
      "details":        {}   // optional structured detail
    }
  }

correlation_id comes from the request-scoped context variable set by
CorrelationMiddleware. Including it in every error response lets callers
cross-reference the error with server logs and LangSmith traces.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from underwriting_api.middleware.correlation import get_correlation_id


# ── Error envelope ────────────────────────────────────────────────────────────

class ErrorDetail(BaseModel):
    code: str
    message: str
    correlation_id: str
    details: dict[str, Any] = {}


class ErrorResponse(BaseModel):
    error: ErrorDetail


def _error_response(
    status_code: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    body = {
        "error": {
            "code": code,
            "message": message,
            "correlation_id": get_correlation_id(),
            "details": details or {},
        }
    }
    return JSONResponse(content=body, status_code=status_code)


# ── Domain exceptions ─────────────────────────────────────────────────────────

class ApplicationNotFound(Exception):
    def __init__(self, application_id: str) -> None:
        self.application_id = application_id
        super().__init__(application_id)


class AssessmentNotFound(Exception):
    def __init__(self, application_id: str) -> None:
        self.application_id = application_id
        super().__init__(application_id)


class RunNotFound(Exception):
    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        super().__init__(run_id)


class DuplicateApplication(Exception):
    def __init__(self, applicant_id: str, lob: str) -> None:
        self.applicant_id = applicant_id
        self.lob = lob
        super().__init__(f"{applicant_id}/{lob}")


class AuthenticationError(Exception):
    def __init__(self, message: str = "Authentication required") -> None:
        super().__init__(message)
        self.message = message


class AuthorizationError(Exception):
    def __init__(self, required_role: str = "") -> None:
        self.required_role = required_role
        super().__init__(required_role)


class QueueUnavailable(Exception):
    """Raised when the Redis task queue cannot accept work."""


# ── Exception handlers ────────────────────────────────────────────────────────

def register_exception_handlers(app: FastAPI) -> None:
    """Attach all exception handlers to the FastAPI app."""

    @app.exception_handler(ApplicationNotFound)
    async def handle_app_not_found(request: Request, exc: ApplicationNotFound) -> JSONResponse:
        return _error_response(
            status.HTTP_404_NOT_FOUND,
            "application_not_found",
            f"Application {exc.application_id} not found",
        )

    @app.exception_handler(AssessmentNotFound)
    async def handle_assessment_not_found(request: Request, exc: AssessmentNotFound) -> JSONResponse:
        return _error_response(
            status.HTTP_404_NOT_FOUND,
            "assessment_not_found",
            f"No assessment found for application {exc.application_id}",
        )

    @app.exception_handler(RunNotFound)
    async def handle_run_not_found(request: Request, exc: RunNotFound) -> JSONResponse:
        return _error_response(
            status.HTTP_404_NOT_FOUND,
            "run_not_found",
            f"Run {exc.run_id} not found",
        )

    @app.exception_handler(DuplicateApplication)
    async def handle_duplicate(request: Request, exc: DuplicateApplication) -> JSONResponse:
        return _error_response(
            status.HTTP_409_CONFLICT,
            "duplicate_application",
            f"An active application already exists for applicant {exc.applicant_id} / {exc.lob}",
        )

    @app.exception_handler(AuthenticationError)
    async def handle_auth(request: Request, exc: AuthenticationError) -> JSONResponse:
        return _error_response(
            status.HTTP_401_UNAUTHORIZED,
            "authentication_required",
            exc.message,
        )

    @app.exception_handler(AuthorizationError)
    async def handle_authz(request: Request, exc: AuthorizationError) -> JSONResponse:
        return _error_response(
            status.HTTP_403_FORBIDDEN,
            "insufficient_permissions",
            "You do not have permission to perform this action",
            {"required_role": exc.required_role} if exc.required_role else {},
        )

    @app.exception_handler(QueueUnavailable)
    async def handle_queue_unavailable(request: Request, exc: QueueUnavailable) -> JSONResponse:
        return _error_response(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "queue_unavailable",
            "The workflow dispatch queue is temporarily unavailable. Retry after a few seconds.",
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        return _error_response(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "validation_error",
            "Request body failed validation",
            {"validation_errors": exc.errors()},
        )

    @app.exception_handler(Exception)
    async def handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        import structlog
        log = structlog.get_logger(__name__)
        log.error("unhandled_exception", error_type=type(exc).__name__, error=str(exc)[:200])
        return _error_response(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "internal_error",
            "An unexpected error occurred",
        )
