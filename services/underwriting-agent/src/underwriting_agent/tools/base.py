"""
Base HTTP client for external tool calls.

All tool clients use httpx.AsyncClient with a shared timeout and retry policy.
These are NOT LangChain Tool objects — the LLM does not decide which tools to call.
The graph nodes call them directly; the workflow is fully deterministic.

Retry policy (matches CLAUDE.md retry matrix):
  - 2 retries for 5xx errors and connection errors
  - Exponential backoff: 2s, 4s
  - No retry on 4xx (client errors are not transient)
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
import structlog

from underwriting_shared.metrics_registry import external_api_duration, external_api_failures

log = structlog.get_logger(__name__)

_DEFAULT_TIMEOUT = httpx.Timeout(10.0, connect=5.0)
_MAX_RETRIES = 2
_RETRY_DELAYS = [2.0, 4.0]  # seconds; index = attempt number (0-based)
_RETRYABLE_STATUS_CODES = {500, 502, 503, 504}


@dataclass
class ToolResult:
    success: bool
    data: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    status_code: int = 0
    degraded: bool = False  # True when max retries exhausted; caller decides whether to degrade or fail


async def _request_with_retry(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    api_name: str = "unknown",
    **kwargs: Any,
) -> ToolResult:
    last_error = ""
    last_status = 0
    t0 = time.perf_counter()

    for attempt in range(_MAX_RETRIES + 1):
        try:
            response = await client.request(method, url, **kwargs)
            if response.status_code < 400:
                elapsed = time.perf_counter() - t0
                external_api_duration.labels(
                    api=api_name, status_code=str(response.status_code)
                ).observe(elapsed)
                return ToolResult(success=True, data=response.json(), status_code=response.status_code)

            last_status = response.status_code
            last_error = f"HTTP {response.status_code}"

            if response.status_code not in _RETRYABLE_STATUS_CODES:
                elapsed = time.perf_counter() - t0
                external_api_duration.labels(
                    api=api_name, status_code=str(response.status_code)
                ).observe(elapsed)
                return ToolResult(success=False, error=last_error, status_code=last_status)

        except (httpx.TimeoutException, httpx.ConnectError) as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            last_status = 0

        if attempt < _MAX_RETRIES:
            delay = _RETRY_DELAYS[attempt]
            log.warning("tool_call_retry", attempt=attempt + 1, delay=delay, error=last_error)
            await asyncio.sleep(delay)

    elapsed = time.perf_counter() - t0
    external_api_duration.labels(api=api_name, status_code="error").observe(elapsed)
    external_api_failures.labels(api=api_name).inc()
    log.error("tool_call_exhausted", url=url, error=last_error, status_code=last_status)
    return ToolResult(success=False, error=last_error, status_code=last_status, degraded=True)


class BaseToolClient:
    # Subclasses override this to label their Prometheus metrics correctly.
    _api_name: str = "unknown"

    def __init__(self, base_url: str, api_key: str = "", timeout: httpx.Timeout = _DEFAULT_TIMEOUT) -> None:
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["X-API-Key"] = api_key
        self._client = httpx.AsyncClient(base_url=base_url, headers=headers, timeout=timeout)

    async def _get(self, path: str, **params: Any) -> ToolResult:
        return await _request_with_retry(
            self._client, "GET", path, api_name=self._api_name, params=params or None
        )

    async def _post(self, path: str, body: dict[str, Any]) -> ToolResult:
        return await _request_with_retry(
            self._client, "POST", path, api_name=self._api_name, json=body
        )

    async def aclose(self) -> None:
        await self._client.aclose()
