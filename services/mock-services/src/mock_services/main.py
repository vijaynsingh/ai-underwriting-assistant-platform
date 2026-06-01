"""
Mock external API services for local development and integration testing — life insurance edition.

Implements deterministic responses seeded from the applicant_id so the same
input always produces the same output. This makes integration tests reliable.

Test trigger patterns (applicant_id prefix):
  OFAC-    → OFAC sanctions match (terminal failure path)
  DECLINE- → hard decline (uninsurable medical condition or issue age)
  TABLE-   → table rated / substandard (insurable with extra mortality charge)
  TOBACCO- → tobacco user; smoker rate class required
  HIGH-    → elevated risk; routes to human review

All endpoints return HTTP 200 with realistic-looking data.
The optional header X-Mock-Delay-Ms: <ms> adds artificial latency for testing
timeout handling in the agent's retry matrix.
"""

import os

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from mock_services.routers import fraud_detection, ofac, policy_history, risk_profile, rules_validation

ENVIRONMENT = os.getenv("ENVIRONMENT", "local")
VERSION = os.getenv("SERVICE_VERSION", "0.1.0")

app = FastAPI(
    title="Mock External Services — Life Insurance",
    description="Deterministic mocks for MIB, Rx Check, OFAC, and life insurance internal services",
    version=VERSION,
    docs_url="/docs" if ENVIRONMENT == "local" else None,
)


@app.middleware("http")
async def artificial_delay_middleware(request: Request, call_next):  # type: ignore[no-untyped-def]
    """Adds artificial latency when X-Mock-Delay-Ms header is set. For timeout testing."""
    import asyncio

    delay_ms = request.headers.get("X-Mock-Delay-Ms")
    if delay_ms:
        try:
            await asyncio.sleep(int(delay_ms) / 1000)
        except ValueError:
            pass
    return await call_next(request)


app.include_router(policy_history.router)
app.include_router(risk_profile.router)
app.include_router(fraud_detection.router)
app.include_router(rules_validation.router)
app.include_router(ofac.router)


@app.get("/health")
async def health() -> JSONResponse:
    return JSONResponse({
        "status": "ok",
        "service": "mock-services",
        "version": VERSION,
        "environment": ENVIRONMENT,
        "mocks_available": [
            "GET /life-history/{applicant_id}",
            "GET /mib/report/{applicant_id}",
            "GET /rx/history/{applicant_id}",
            "GET /health-profile/{applicant_id}",
            "POST /financial-review",
            "POST /rules/validate",
            "POST /ofac/screen",
        ],
    })
