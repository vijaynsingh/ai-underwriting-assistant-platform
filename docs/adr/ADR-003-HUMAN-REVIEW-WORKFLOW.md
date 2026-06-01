# ADR-003 — Human Review Workflow: DB-Write Pattern over LangGraph Interrupt

**Status:** Accepted (Phase 3)  
**Date:** 2024-02  
**Deciders:** Platform Architecture

---

## Context

Some underwriting cases cannot be fully automated:
- High composite risk score (≥ 85.0)
- Low synthesizer confidence (< 0.72)
- Blocker rule failed
- Policy retrieval degraded
- Synthesizer recommended "refer"

These cases must be routed to a human underwriter for review. The question was how to implement
the wait state: LangGraph's native `interrupt()` mechanism, or a DB-write + out-of-band API.

---

## Decision

**Phase 3 (current):** The `human_review_wait` node writes `status = "pending_human_review"`
to PostgreSQL immediately, then the graph terminates. Human reviewer submits decision via
`POST /v1/applications/{id}/review`. The API layer updates the assessment row directly.
The LangGraph graph is never re-entered.

**Phase 4 (planned):** Replace `MemorySaver` with `AsyncRedisSaver`, add `interrupt()` in
`human_review_wait`, resume via `Command(resume=decision)` in the review endpoint.

---

## Alternatives Considered

| Option | Description | Why Not Chosen for Phase 3 |
|---|---|---|
| LangGraph `interrupt()` + resume | Pause graph execution; resume with reviewer decision | Requires `AsyncRedisSaver` for persistence across pod restarts; `MemorySaver` loses state on any pod restart or scale event |
| Polling a pending queue | Agent polls Redis/DB until decision arrives | Long-lived polling workers consume resources; hard to scale horizontally |
| Webhook callback | External reviewer service calls back into graph | Requires the workflow execution to remain reachable; same persistence problem as interrupt |

---

## Consequences

**Positive:**
- Graph terminates immediately — no long-lived pending executions in memory
- PostgreSQL is the source of truth — readable by any service without graph re-entry
- Horizontally scalable: reviewer API is stateless
- Pod restarts do not lose review state

**Negative:**
- Reviewer decision does not re-enter the LangGraph workflow — no post-review automation possible in Phase 3
- Phase 4 migration requires replacing checkpoint store (behavioral change, requires testing)

---

## Human Review Routing Conditions (in evaluation order)

1. `retrieval_degraded = True` → `policy_context_unavailable`
2. `composite_risk_score >= 85.0` → `composite_risk_score:{value}`
3. `confidence < 0.72` → `low_confidence:{value}`
4. `blocker_rules_failed = True` → `blocker_rule_failed` (any recommendation)
5. `recommendation == "refer"` → `synthesizer_referred`
