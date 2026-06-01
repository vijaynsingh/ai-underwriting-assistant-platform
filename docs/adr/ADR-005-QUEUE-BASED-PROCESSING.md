# ADR-005 — Queue-Based Processing: Redis RPUSH/BLPOP over Synchronous API

**Status:** Accepted  
**Date:** 2024-01  
**Deciders:** Platform Architecture

---

## Context

Underwriting assessments involve multiple LLM calls, five external API calls, and two database
queries. End-to-end latency ranges from 8 to 45 seconds. A synchronous HTTP request-response
model is not viable at these latencies under real concurrency.

---

## Decision

**Async task queue pattern:**

1. `underwriting-api` accepts application, validates schema, writes initial DB row, pushes
   `WorkflowTask` to Redis (`RPUSH underwriting:task_queue`)
2. API returns HTTP 202 with `application_id` and `run_id` immediately
3. `underwriting-agent` worker blocks on Redis (`BLPOP underwriting:task_queue`, 5s timeout),
   processes the workflow, writes result to PostgreSQL
4. Client polls `GET /v1/runs/{run_id}` or `GET /v1/applications/{id}/assessment` for completion

Queue: Redis DB 1, key `underwriting:task_queue`. Task payload: `WorkflowTask` dataclass
serialized to JSON.

---

## Alternatives Considered

| Option | Description | Why Rejected |
|---|---|---|
| Synchronous FastAPI endpoint | Process workflow inline, return result | Blocks under concurrency; LLM timeout blocks entire thread pool |
| SQS + Lambda | AWS-managed queue, serverless worker | Cold start latency unacceptable for 8–45s workflows; Lambda 15-min limit is sufficient but adds SQS DLQ complexity in local dev |
| Celery + Redis | Celery task queue with Redis broker | Celery adds significant operational overhead; BLPOP-based queue is sufficient and simpler |
| WebSocket streaming | Stream partial results as they arrive | Requires persistent connection; incompatible with standard HTTP load balancers |

---

## Consequences

**Positive:**
- API service and agent worker scale independently
- Agent pod restarts don't lose queued work (Redis persistence)
- Client UX is non-blocking — 202 response is immediate
- Task queue is visible for monitoring: queue depth as a Prometheus gauge

**Negative:**
- Client must poll or subscribe for results (no single-request-response flow)
- Redis must be highly available — single point of failure for task submission
- `WorkflowTask` payload is a coupling contract between api and agent services
