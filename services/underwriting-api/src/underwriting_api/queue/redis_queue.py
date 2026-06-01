"""
Redis task queue — API-side enqueue.

The API enqueues a task payload (JSON) to a Redis list via RPUSH.
The underwriting-agent's queue consumer dequeues via BLPOP and dispatches
the LangGraph workflow.

Queue key: underwriting:task_queue  (configurable via settings)
Redis DB:  REDIS_TASK_QUEUE_DB (default: 1) — separate from session cache (DB 0)

Why a Redis list (RPUSH/BLPOP) and not pub/sub:
  - BLPOP is reliable: messages persist until consumed; pub/sub drops messages
    when no consumer is listening (e.g., during a rolling deploy).
  - BLPOP supports exactly-once delivery semantics with RPOPLPUSH for at-least-once
    guarantees if needed in a future phase.
  - The list supports backpressure visibility: LLEN shows queue depth, alertable
    via Prometheus gauge.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Any

import redis.asyncio as aioredis
import structlog

from underwriting_api.config import Settings

log = structlog.get_logger(__name__)


@dataclass
class WorkflowTask:
    """Payload enqueued to Redis and consumed by the agent worker."""
    task_id: str            # == run_id
    run_id: str
    application_id: str     # internal DB UUID (pre-created by API)
    requesting_user_id: str
    requesting_user_role: str
    trace_id: str
    correlation_id: str
    applicant: dict[str, Any]
    coverage_request: dict[str, Any]
    submitted_documents: list[str]


_redis_client: aioredis.Redis | None = None


def _parse_redis_url_with_db(base_url: str, db: int) -> str:
    """Override the DB index in a Redis URL."""
    # redis://host:port/0 → redis://host:port/{db}
    parts = base_url.rstrip("/").rsplit("/", 1)
    if len(parts) == 2 and parts[1].isdigit():
        return f"{parts[0]}/{db}"
    return f"{base_url}/{db}"


async def get_redis(settings: Settings) -> aioredis.Redis:
    global _redis_client
    if _redis_client is None:
        url = _parse_redis_url_with_db(settings.redis_url, settings.redis_task_queue_db)
        _redis_client = aioredis.from_url(url, decode_responses=True)
    return _redis_client


async def close_redis() -> None:
    global _redis_client
    if _redis_client is not None:
        await _redis_client.aclose()
        _redis_client = None


async def enqueue_workflow(task: WorkflowTask, settings: Settings) -> None:
    """
    Push a workflow task to the Redis task queue.

    Raises QueueUnavailable if Redis is unreachable.
    """
    from underwriting_api.errors import QueueUnavailable

    try:
        redis = await get_redis(settings)
        payload = json.dumps(asdict(task))
        await redis.rpush(settings.redis_task_queue_key, payload)
        log.info(
            "task_enqueued",
            run_id=task.run_id,
            application_id=task.application_id,
            queue_key=settings.redis_task_queue_key,
        )
    except Exception as exc:
        log.error("task_enqueue_failed", error=type(exc).__name__, msg=str(exc)[:200])
        raise QueueUnavailable(str(exc)) from exc


async def get_queue_depth(settings: Settings) -> int:
    """Returns current queue depth (number of pending tasks). Returns -1 on error."""
    try:
        redis = await get_redis(settings)
        depth = await redis.llen(settings.redis_task_queue_key)
        return int(depth)
    except Exception:
        return -1
