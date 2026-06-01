# ADR-007 — Dashboard and Reviewer UI: Static HTML over SPA Framework

**Status:** Accepted  
**Date:** 2024-03  
**Deciders:** Platform Architecture

---

## Context

Two UIs are needed:
1. **Reviewer UI** (`index.html`) — allows underwriters to view queued applications and submit review decisions on cases routed to human review
2. **Dashboard** (`dashboard.html`) — operational overview: assessment counts by status and line of business, human review queue depth, approval/decline/refer distributions

The question was whether to build these as a React/Vue SPA or as static HTML pages.

---

## Decision

**Static HTML with vanilla JavaScript.** Both UIs live in `frontend/` and are served directly
from the FastAPI application or a static file server. No build step, no bundler, no framework.

UI calls the existing REST API (`underwriting-api`) directly:
- `GET /v1/applications` — fetch application list for reviewer queue
- `GET /v1/applications/{id}/assessment` — fetch assessment detail for review
- `POST /v1/applications/{id}/review` — submit reviewer decision
- `GET /v1/stats` — fetch dashboard stats (`DashboardStats`)

---

## Alternatives Considered

| Option | Description | Why Rejected |
|---|---|---|
| React SPA | Component-based frontend with build toolchain | Build pipeline overhead; npm dependency surface; unnecessary for the number of screens involved |
| Vue SPA | Same tradeoffs as React | Same rejection reason |
| Server-side rendering (Jinja2) | FastAPI renders HTML templates | Makes the API layer stateful with UI concerns; loses clean API separation |
| Separate frontend service | Dedicated container for UI | Operational overhead for what is essentially two read-heavy pages |

---

## Consequences

**Positive:**
- Zero frontend build step — `docker-compose up` serves the UI immediately
- No npm, no bundler, no transpilation — reduces attack surface and operational complexity
- The same REST API used by the UI is used by external integrations — no special UI API
- Easy to inspect, extend, or replace without framework knowledge

**Negative:**
- No component reuse across pages — copy-paste duplication of common UI elements
- No type safety in frontend JavaScript
- A real production deployment would eventually benefit from a proper frontend framework as features grow

---

## Dashboard Metrics (from `GET /v1/stats`)

```
DashboardStats:
  total_today:        int      — assessments submitted today
  pending_review:     int      — currently in pending_human_review status
  completed_today:    int      — terminal status (approved/declined/referred) today
  avg_confidence:     float    — mean confidence score across completed today
  by_lob:             list[LobStat]

LobStat:
  lob:                str      — line of business
  total:              int      — assessments for this LOB today
  approved:           int
  declined:           int
  referred:           int
  pending:            int
```
