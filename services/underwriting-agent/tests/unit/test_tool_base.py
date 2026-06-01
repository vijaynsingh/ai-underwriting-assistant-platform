"""
Unit tests for BaseToolClient retry logic.

Uses respx to mock httpx responses without making real HTTP calls.
"""

from __future__ import annotations

import pytest
import respx
from httpx import Response

from underwriting_agent.tools.base import BaseToolClient, ToolResult

pytestmark = pytest.mark.asyncio


class _TestClient(BaseToolClient):
    """Minimal concrete subclass for testing."""
    async def fetch(self, path: str) -> ToolResult:
        return await self._get(path)

    async def post(self, path: str, body: dict) -> ToolResult:
        return await self._post(path, body)


@respx.mock
async def test_successful_get_returns_data():
    respx.get("http://test.local/ping").mock(return_value=Response(200, json={"pong": True}))
    client = _TestClient(base_url="http://test.local")
    result = await client.fetch("/ping")
    assert result.success is True
    assert result.data == {"pong": True}
    await client.aclose()


@respx.mock
async def test_4xx_not_retried():
    route = respx.get("http://test.local/notfound").mock(return_value=Response(404, json={"error": "not found"}))
    client = _TestClient(base_url="http://test.local")
    result = await client.fetch("/notfound")
    assert result.success is False
    assert result.status_code == 404
    assert route.call_count == 1  # no retries on 4xx
    await client.aclose()


@respx.mock
async def test_5xx_retried_up_to_max():
    # Fail twice, then succeed
    route = respx.get("http://test.local/flaky").mock(side_effect=[
        Response(503, json={}),
        Response(503, json={}),
        Response(200, json={"ok": True}),
    ])
    client = _TestClient(base_url="http://test.local")
    # Patch sleep to avoid actual delays in tests
    import underwriting_agent.tools.base as base_module
    original_sleep = base_module.asyncio.sleep
    base_module.asyncio.sleep = lambda _: __import__("asyncio").sleep(0)

    result = await client.fetch("/flaky")

    base_module.asyncio.sleep = original_sleep
    assert result.success is True
    assert route.call_count == 3
    await client.aclose()


@respx.mock
async def test_exhausted_retries_returns_degraded():
    route = respx.get("http://test.local/down").mock(return_value=Response(503, json={}))
    client = _TestClient(base_url="http://test.local")

    import underwriting_agent.tools.base as base_module
    original_sleep = base_module.asyncio.sleep
    base_module.asyncio.sleep = lambda _: __import__("asyncio").sleep(0)

    result = await client.fetch("/down")

    base_module.asyncio.sleep = original_sleep
    assert result.success is False
    assert result.degraded is True
    assert route.call_count == 3  # initial + 2 retries
    await client.aclose()
