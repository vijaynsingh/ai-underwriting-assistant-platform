"""
Structured JSON logging configuration for all services.

Produces log lines matching the schema defined in CLAUDE.md §Observability:
  {timestamp, level, service, version, environment,
   trace_id, run_id, application_id, user_id, node,
   event, duration_ms, message}

Usage:
    from underwriting_shared.logging import configure_logging, get_logger
    from structlog.contextvars import bind_contextvars, clear_contextvars

    # At service startup (once):
    configure_logging("underwriting-api", "1.0.0", "production", "INFO")

    # At request entry (FastAPI middleware):
    bind_contextvars(trace_id=trace_id, user_id=user_id)

    # In any module:
    log = get_logger(__name__)
    log.info("request_received", message="POST /v1/applications", duration_ms=42)

    # In a LangGraph node:
    bind_contextvars(run_id=run_id, node="risk_scorer", application_id=app_id)
    log.info("external_api_call_started", message="Calling MIB")
"""

import logging
import sys
from collections.abc import Callable
from typing import Any

import structlog
from structlog.types import EventDict, WrappedLogger

# Context fields that must appear in every log line (null when not set).
# Enforcing presence (even as null) keeps Loki schema cardinality stable.
_REQUIRED_CONTEXT_FIELDS = [
    "trace_id",
    "run_id",
    "application_id",
    "user_id",
    "node",
    "duration_ms",
]


def _add_service_info(
    service: str, version: str, environment: str
) -> Callable[[WrappedLogger, str, EventDict], EventDict]:
    """Processor factory: stamps every log line with service metadata."""

    def processor(
        logger: WrappedLogger, method: str, event_dict: EventDict
    ) -> EventDict:
        event_dict.setdefault("service", service)
        event_dict.setdefault("version", version)
        event_dict.setdefault("environment", environment)
        return event_dict

    return processor


def _ensure_context_fields(
    logger: WrappedLogger, method: str, event_dict: EventDict
) -> EventDict:
    """Ensures all required context fields appear as null when absent."""
    for field in _REQUIRED_CONTEXT_FIELDS:
        event_dict.setdefault(field, None)
    return event_dict


def _order_fields(
    logger: WrappedLogger, method: str, event_dict: EventDict
) -> EventDict:
    """
    Re-orders fields so the JSON output matches the documented schema order.
    Not strictly required for correctness, but aids readability in Loki.
    """
    ordered_keys = [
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
        "event",
        "duration_ms",
        "message",
    ]
    ordered: dict[str, Any] = {}
    for key in ordered_keys:
        if key in event_dict:
            ordered[key] = event_dict[key]
    # Append any extra fields the caller added (don't silently drop them)
    for key, value in event_dict.items():
        if key not in ordered:
            ordered[key] = value
    return ordered


def configure_logging(
    service_name: str,
    version: str,
    environment: str,
    log_level: str = "INFO",
) -> None:
    """
    Configure structlog for JSON output. Call once at service startup.

    In production (non-local environments), also silences noisy third-party
    loggers (sqlalchemy, httpx, asyncio) to reduce log volume.
    """
    level = getattr(logging, log_level.upper(), logging.INFO)

    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=level,
    )

    if environment != "local":
        for noisy in ("sqlalchemy.engine", "httpx", "asyncio", "uvicorn.access"):
            logging.getLogger(noisy).setLevel(logging.WARNING)

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True, key="timestamp"),
            _add_service_info(service_name, version, environment),
            _ensure_context_fields,
            structlog.processors.StackInfoRenderer(),
            structlog.processors.ExceptionRenderer(),
            _order_fields,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    """Returns a bound structlog logger. Use in module scope: log = get_logger(__name__)"""
    return structlog.get_logger(name)  # type: ignore[return-value]
