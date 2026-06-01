# ADR-001 — Agent Orchestration: LangGraph over AgentExecutor

**Status:** Accepted  
**Date:** 2024-01  
**Deciders:** Platform Architecture

---

## Context

The underwriting workflow requires executing a fixed sequence of steps with conditional branching,
retry paths, and hard failure states (OFAC screening). The question was whether to implement this
as a free-form ReAct agent or a structured graph workflow.

The workflow has these requirements:
- OFAC screening must always terminate before any risk scoring
- Each step must be independently testable
- Failure paths must be explicit and auditable
- The workflow must not loop indefinitely

---

## Decision

Use **LangGraph** with a typed `UnderwritingState` TypedDict. Each step is a named node.
Transitions between nodes are explicit conditional edges. The graph terminates at a known
`END` or `error_handler` node.

---

## Alternatives Considered

| Option | Description | Why Rejected |
|---|---|---|
| `AgentExecutor` (ReAct) | LLM decides tool call sequence at runtime | Non-deterministic ordering; hard to enforce OFAC-first rule; difficult to test individual steps |
| Custom state machine (Python) | Hand-rolled transitions without LangGraph | Duplicates checkpoint, retry, and tracing infrastructure already in LangGraph |
| LangChain LCEL chains | Sequential chain composition | No support for conditional branching or cycle detection |

---

## Consequences

**Positive:**
- Each node is independently unit-testable with a synthetic state dict
- The full 9-node workflow topology is inspectable as a graph
- LangSmith traces map to named nodes — debug a failure by looking at the node that failed
- Iteration guard (`MAX_WORKFLOW_ITERATIONS = 3`) prevents runaway loops

**Negative:**
- LangGraph requires learning its state/edge model
- Adding a new node requires understanding the full graph topology to avoid unintended routing
