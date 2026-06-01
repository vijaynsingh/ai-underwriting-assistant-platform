"""
Redis task queue consumer — agent worker side.

Runs as a long-lived asyncio task started in the agent's lifespan.
Dequeues WorkflowTask payloads via BLPOP (blocking pop with timeout)
and dispatches them to run_workflow().

Queue key: underwriting:task_queue (must match underwriting-api's config)
Redis DB:  REDIS_TASK_QUEUE_DB (default: 1)

Failure handling:
  - JSON parse error → log and skip (malformed messages go to DLQ in production)
  - Workflow exception → already handled inside run_workflow; consumer continues
  - Redis connection lost → exponential backoff reconnect (2s → 4s → 8s → max 60s)
  - Graceful shutdown: the asyncio.CancelledError is caught and the consumer exits cleanly

Why BLPOP not polling:
  BLPOP blocks at the Redis server level until a message arrives (or timeout=5s).
  This avoids busy-waiting and lets the asyncio event loop handle other coroutines
  (e.g., health check requests) without CPU spin.
"""

from __future__ import annotations

import asyncio
import json
import os

import redis.asyncio as aioredis
import structlog
from structlog.contextvars import bind_contextvars, clear_contextvars

from underwriting_agent.config import AgentSettings
from underwriting_agent.runner import RunRequest, run_workflow
from underwriting_shared.models import ApplicantProfile, CoverageRequest

log = structlog.get_logger(__name__)

_QUEUE_KEY = "underwriting:task_queue"
_BLPOP_TIMEOUT = 5      # seconds; yields control back to event loop every 5s
_MAX_RECONNECT_DELAY = 60


def _parse_redis_url(base_url: str, db: int) -> str:
    parts = base_url.rstrip("/").rsplit("/", 1)
    if len(parts) == 2 and parts[1].isdigit():
        return f"{parts[0]}/{db}"
    return f"{base_url}/{db}"


async def _process_task(payload: str, settings: AgentSettings, db_engine) -> None:  # type: ignore[no-untyped-def]
    """Parse and dispatch a single task payload."""
    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        log.error("task_payload_invalid", error=str(exc), payload=payload[:200])
        return

    run_id = data.get("run_id", "")
    application_id = data.get("application_id", "")
    bind_contextvars(
        run_id=run_id,
        application_id=application_id,
        trace_id=data.get("trace_id"),
    )

    try:
        applicant = ApplicantProfile(**data["applicant"])
        coverage = CoverageRequest(**data["coverage_request"])
    except Exception as exc:
        log.error("task_model_parse_failed", run_id=run_id, error=str(exc)[:200])
        return

    req = RunRequest(
        applicant=applicant,
        coverage_request=coverage,
        submitted_documents=data.get("submitted_documents", []),
        requesting_user_id=data.get("requesting_user_id", "system"),
        requesting_user_role=data.get("requesting_user_role", "underwriter"),
        trace_id=data.get("trace_id", ""),
    )

    log.info("task_dispatching", run_id=run_id, applicant_id=applicant.applicant_id)

    await run_workflow(
        req=req,
        settings=settings,
        db_engine=db_engine,
        application_id=application_id,  # pre-created by API — skip creation
        run_id=run_id,                   # pre-assigned — skip creation
    )


async def consume_queue(settings: AgentSettings, db_engine) -> None:  # type: ignore[no-untyped-def]
    """
    Long-running queue consumer loop.

    Designed to run as an asyncio background task inside the agent's lifespan.
    Exits cleanly on asyncio.CancelledError (triggered by lifespan shutdown).
    """
    queue_url = _parse_redis_url(settings.redis_url, settings.redis_task_queue_db)
    queue_key = os.getenv("REDIS_TASK_QUEUE_KEY", _QUEUE_KEY)
    reconnect_delay = 2.0
    redis: aioredis.Redis | None = None

    log.info("queue_consumer_starting", queue_key=queue_key)

    while True:
        try:
            if redis is None:
                redis = aioredis.from_url(queue_url, decode_responses=True)
                reconnect_delay = 2.0  # reset on successful connect

            # BLPOP blocks for up to _BLPOP_TIMEOUT seconds then returns None
            result = await redis.blpop(queue_key, timeout=_BLPOP_TIMEOUT)

            if result is None:
                # Timeout — no messages; loop back to check for shutdown
                continue

            _, payload = result
            clear_contextvars()
            await _process_task(payload, settings, db_engine)
            clear_contextvars()

        except asyncio.CancelledError:
            log.info("queue_consumer_stopping")
            if redis:
                await redis.aclose()
            return

        except (aioredis.ConnectionError, aioredis.TimeoutError) as exc:
            log.warning(
                "queue_redis_reconnecting",
                error=str(exc)[:200],
                delay=reconnect_delay,
            )
            if redis:
                try:
                    await redis.aclose()
                except Exception:
                    pass
            redis = None
            await asyncio.sleep(reconnect_delay)
            reconnect_delay = min(reconnect_delay * 2, _MAX_RECONNECT_DELAY)

        except Exception as exc:
            log.error("queue_consumer_error", error=type(exc).__name__, msg=str(exc)[:200])
            await asyncio.sleep(1)
