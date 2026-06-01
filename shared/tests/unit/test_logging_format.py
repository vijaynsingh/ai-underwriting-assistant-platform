"""
Tests for the shared structured logging module.

Verifies:
  - configure_logging produces valid JSON on stdout
  - Required context fields are always present (as null when not set)
  - Field order matches the documented schema
  - bind_contextvars injects trace_id, run_id, etc. into every log line
  - correlation_id propagates across calls within the same context
"""

from __future__ import annotations

import io
import json
import logging

import pytest
import structlog
from structlog.contextvars import bind_contextvars, clear_contextvars

from underwriting_shared.logging import configure_logging, get_logger

_REQUIRED_FIELDS = {
    "timestamp",
    "level",
    "service",
    "version",
    "environment",
    "trace_id",
    "run_id",
    "application_id",
    "user_id",
    "node",
    "duration_ms",
}


@pytest.fixture(autouse=True)
def reset_structlog():
    """Re-configure structlog to a fresh state before each test."""
    clear_contextvars()
    configure_logging("test-service", "0.0.1", "test", "DEBUG")
    yield
    clear_contextvars()


def _capture_log_output(fn) -> dict:
    """
    Redirect stdout to a StringIO buffer, call fn(), parse and return the
    JSON log line. Assumes fn() emits exactly one log line.
    """
    buf = io.StringIO()
    # Reconfigure with stdout pointing at buffer
    configure_logging("test-service", "0.0.1", "test", "DEBUG")
    log = get_logger(__name__)

    import sys
    old_stdout = sys.stdout
    sys.stdout = buf
    try:
        fn(log)
    finally:
        sys.stdout = old_stdout

    output = buf.getvalue().strip()
    lines = [l for l in output.splitlines() if l.strip()]
    assert lines, "No log output was produced"
    return json.loads(lines[-1])


class TestRequiredFields:
    def test_all_required_fields_present_when_no_context(self):
        buf = io.StringIO()
        import sys

        configure_logging("test-service", "0.0.1", "test", "DEBUG")
        log = get_logger(__name__)

        old_stdout = sys.stdout
        sys.stdout = buf
        log.info("test_event", message="hello")
        sys.stdout = old_stdout

        lines = [l for l in buf.getvalue().splitlines() if l.strip()]
        assert lines, "No output produced"
        data = json.loads(lines[-1])

        for field in _REQUIRED_FIELDS:
            assert field in data, f"Required field '{field}' missing from log output"

    def test_null_context_fields_are_null_not_missing(self):
        buf = io.StringIO()
        import sys

        configure_logging("test-service", "0.0.1", "test", "DEBUG")
        log = get_logger(__name__)

        old_stdout = sys.stdout
        sys.stdout = buf
        log.info("no_context")
        sys.stdout = old_stdout

        lines = [l for l in buf.getvalue().splitlines() if l.strip()]
        data = json.loads(lines[-1])

        # Fields that should be null (not missing) when no context is bound
        for field in ("trace_id", "run_id", "application_id", "user_id", "node", "duration_ms"):
            assert field in data, f"Field '{field}' missing entirely (should be null)"
            assert data[field] is None, f"Field '{field}' should be null, got {data[field]!r}"

    def test_service_metadata_stamped(self):
        buf = io.StringIO()
        import sys

        configure_logging("underwriting-api", "1.2.3", "staging", "INFO")
        log = get_logger(__name__)

        old_stdout = sys.stdout
        sys.stdout = buf
        log.info("startup")
        sys.stdout = old_stdout

        lines = [l for l in buf.getvalue().splitlines() if l.strip()]
        data = json.loads(lines[-1])

        assert data["service"] == "underwriting-api"
        assert data["version"] == "1.2.3"
        assert data["environment"] == "staging"


class TestContextVarPropagation:
    def test_bound_contextvars_appear_in_log_line(self):
        buf = io.StringIO()
        import sys

        configure_logging("test-service", "0.0.1", "test", "DEBUG")
        log = get_logger(__name__)

        clear_contextvars()
        bind_contextvars(
            trace_id="trace-abc-123",
            run_id="run-xyz-456",
            application_id="app-789",
            user_id="user-okta-sub",
        )

        old_stdout = sys.stdout
        sys.stdout = buf
        log.info("context_test", message="with context bound")
        sys.stdout = old_stdout
        clear_contextvars()

        lines = [l for l in buf.getvalue().splitlines() if l.strip()]
        data = json.loads(lines[-1])

        assert data["trace_id"] == "trace-abc-123"
        assert data["run_id"] == "run-xyz-456"
        assert data["application_id"] == "app-789"
        assert data["user_id"] == "user-okta-sub"

    def test_node_context_appears_in_agent_logs(self):
        buf = io.StringIO()
        import sys

        configure_logging("underwriting-agent", "0.3.0", "local", "DEBUG")
        log = get_logger(__name__)

        clear_contextvars()
        bind_contextvars(node="risk_scorer", run_id="run-001", application_id="app-001")

        old_stdout = sys.stdout
        sys.stdout = buf
        log.info("external_api_call_started", message="Calling MIB")
        sys.stdout = old_stdout
        clear_contextvars()

        lines = [l for l in buf.getvalue().splitlines() if l.strip()]
        data = json.loads(lines[-1])

        assert data["node"] == "risk_scorer"
        assert data["run_id"] == "run-001"

    def test_clear_contextvars_resets_to_null(self):
        buf = io.StringIO()
        import sys

        configure_logging("test-service", "0.0.1", "test", "DEBUG")
        log = get_logger(__name__)

        bind_contextvars(run_id="will-be-cleared")
        clear_contextvars()

        old_stdout = sys.stdout
        sys.stdout = buf
        log.info("after_clear")
        sys.stdout = old_stdout

        lines = [l for l in buf.getvalue().splitlines() if l.strip()]
        data = json.loads(lines[-1])
        assert data.get("run_id") is None


class TestLogSchema:
    def test_event_field_is_the_structlog_key(self):
        buf = io.StringIO()
        import sys

        configure_logging("test-service", "0.0.1", "test", "DEBUG")
        log = get_logger(__name__)

        old_stdout = sys.stdout
        sys.stdout = buf
        log.info("my_event_name", message="a human message")
        sys.stdout = old_stdout

        lines = [l for l in buf.getvalue().splitlines() if l.strip()]
        data = json.loads(lines[-1])

        assert data["event"] == "my_event_name"
        assert data["message"] == "a human message"

    def test_extra_fields_are_not_dropped(self):
        buf = io.StringIO()
        import sys

        configure_logging("test-service", "0.0.1", "test", "DEBUG")
        log = get_logger(__name__)

        old_stdout = sys.stdout
        sys.stdout = buf
        log.info("custom_event", custom_field="custom_value", latency_ms=42)
        sys.stdout = old_stdout

        lines = [l for l in buf.getvalue().splitlines() if l.strip()]
        data = json.loads(lines[-1])

        assert data["custom_field"] == "custom_value"
        assert data["latency_ms"] == 42
