# DESIGN-AWS.md — AI Underwriting Assistant Platform — System Design (AWS Track)

---

## 1. Executive Summary

The AI Underwriting Assistant Platform automates life insurance underwriting decisions using a deterministic LangGraph agent workflow. It screens applicants against sanctions lists, retrieves relevant product guidelines via hybrid RAG, scores mortality risk using MIB reports, Rx Check, and health profile data, validates rules-engine decisions, and synthesizes a structured recommendation with grounded citations and an underwriting class assignment. Decision quality is continuously measured against a 50-case golden eval dataset that gates every code change.

**Business value:**
- Reduces median underwriting decision time from hours to under 60 seconds
- Enforces consistent application of underwriting guidelines (no human variability)
- Provides auditable, citation-backed reasoning for every decision (regulatory requirement)
- Flags borderline cases for human review rather than making low-confidence decisions autonomously
- Measurable and regression-tested: eight evaluators with hard CI thresholds prevent silent accuracy degradation

**Why agent-based architecture:** Insurance underwriting is a multi-step sequential process where each step has dependencies on prior results (OFAC screening must precede risk scoring; retrieval must precede synthesis). LangGraph models this as an explicit graph with typed state, deterministic transitions, and defined failure paths — not a free-form "chain" that can go off-script. The workflow is observable, testable against a golden dataset, and auditable in a way that autonomous agents are not.

---

## 2. End-to-End Architecture

### High-level diagram

```
┌─────────────────────────────────────────────────────────────────────────┐
│  External                                                               │
│  ┌────────┐    HTTPS      ┌─────────────┐                              │
│  │ Client │ ─────────────▶│     ALB     │  (AWS Application Load Balancer)
│  └────────┘               └──────┬──────┘                              │
│                                  │ /v1/*                               │
│                           ┌──────▼──────┐                              │
│                           │   Ingress   │  (K8s Ingress + ALB rules)  │
│                           └──────┬──────┘                              │
└──────────────────────────────────┼──────────────────────────────────────┘
                                   │
                    ┌──────────────▼──────────────┐
                    │      underwriting-api        │  port 8000
                    │   (FastAPI + JWT/RBAC)       │
                    └──────┬──────────────┬────────┘
                           │              │
                     DB write        Redis LPUSH
                     (pre-create     (async task)
                     rows)                │
                           │              │
                    ┌──────▼──────┐  ┌────▼────────────────┐
                    │  PostgreSQL │  │  Redis (task queue) │
                    │  +pgvector  │  └────┬────────────────┘
                    └──────▲──────┘       │ BRPOP
                           │         ┌────▼────────────────────────────┐
                           │         │     underwriting-agent           │  port 8001
                           │         │   (LangGraph worker)            │
                           │         │                                  │
                           │         │  intake_validator                │
                           │         │      ↓                           │
                           │         │  document_retriever ──▶ pgvector │
                           │         │      ↓                           │
                           │         │  risk_scorer ──▶ mock-services  │
                           │         │      ↓           (MIB, RxCheck, │
                           │         │  rule_validator    OFAC)        │
                           │         │      ↓                           │
                           │         │  synthesizer ──▶ GPT-4o         │
                           │         │      ↓                           │
                           │         │  human_review_router             │
                           │         │   ↙              ↘              │
                           │         │human_review_  output_formatter   │
                           │         │   wait        (auto-approve path)│
                           │         └─────────┬───────────────────────┘
                           │                   │ DB write (assessment)
                           └───────────────────┘
                                       ▲
                    ┌──────────────────┘
                    │      document-ingestion      │  port 8002
                    │   (S3 → chunk → embed → DB) │
                    └──────────────────────────────┘
```

### Request flow

1. **Client → ALB → Ingress → underwriting-api**: `POST /v1/applications` authenticated via Okta JWT (RS256). RBAC enforced per endpoint (`underwriter` or `senior_underwriter` to submit).
2. **underwriting-api → PostgreSQL**: Pre-creates `application` row (status=queued) so the application is immediately queryable before the agent starts.
3. **underwriting-api → Redis**: Pushes a task payload to the `underwriting:task_queue` list. Returns `202 Accepted` with `application_id`.
4. **Client polls**: `GET /v1/applications/{id}/assessment` returns the current status and, when complete, the full assessment.
5. **underwriting-agent**: Blocking pop (`BRPOP`) on the Redis queue. Runs the LangGraph workflow. Writes the final `assessment` row to PostgreSQL.

---

## 3. Core Components

### underwriting-api
FastAPI service (port 8000). Handles authentication, authorization, request validation, async task dispatch, and result retrieval. Stateless — all state lives in PostgreSQL + Redis. Scales independently from the agent worker.

Key design decisions: 202 + polling (not WebSocket) because insurance applications take 10–60 seconds and clients tolerate latency; pre-creating DB rows before queue push so the client can poll immediately; correlation IDs in every response for distributed tracing.

### underwriting-agent
LangGraph worker (port 8001 for health/metrics only; work is queue-driven). Consumes from Redis, runs the nine-node workflow, writes results to PostgreSQL. Long-running process — one worker can process ~10 applications/minute in full mode.

The agent is stateless between requests. All workflow state is held in an in-memory `UnderwritingState` TypedDict for the duration of one application. LangGraph's checkpointing is not used (Redis is the durable queue; PostgreSQL is the durable store).

### document-ingestion
FastAPI service (port 8002) that processes policy documents from S3. Triggered by S3 EventBridge → SQS. Downloads, parses (PDF/DOCX/TXT), chunks at 400 tokens, embeds via OpenAI, upserts to pgvector. Runs as a background job — decoupled from the underwriting workflow.

### shared layer
`underwriting-shared` Python package. Contains Pydantic models (`ApplicantProfile`, `CoverageRequest`, `AssessmentResult`) shared across all services. Defines the canonical data contract. Any change here affects all services simultaneously — update shared, then update consumers.

### PostgreSQL + pgvector
Single database instance with two logical concerns:
- **Application data**: `applications`, `assessments`, `runs`, `ingestion_events` tables
- **Vector store**: `policy_documents`, `policy_chunks` tables with HNSW index (cosine similarity) and GIN index (full-text search)

pgvector keeps retrieval and application data in the same transaction boundary — important for atomic operations during workflow execution.

### Redis queue
List-based task queue (LPUSH/BRPOP). Durable enough for single-consumer use: if the agent crashes, the message is not lost (Redis AOF persistence). Does not provide guaranteed exactly-once delivery — idempotent DB upserts handle duplicate processing.

### mock-services
Single FastAPI service (port 8003) providing deterministic stubs for:
- **MIB**: Medical Information Bureau report (coded health history)
- **Rx Check**: Prescription drug history lookup
- **Health Profile**: BMI, condition flags, nicotine confirmation
- **Financial Review**: STOLI risk score, income multiple check
- **Life History**: Prior life policy history, lapse flags
- **OFAC**: Sanctions screening

Routing is prefix-based on `applicant_id`: `OFAC-*` returns a sanctions hit, `OFAC-ERROR-*` returns a 503, `HIGH-*` returns elevated risk scores, `DECLINE-*` returns hard-decline flags, `TABLE-*` returns substandard table-rating data, `TOBACCO-*` returns nicotine-positive results. This enables the eval harness to run deterministically without calling real external APIs.

---

## 4. LangGraph Agent Design

### Why deterministic workflow (not autonomous agent)

Insurance underwriting follows a legally mandated decision process. The sequence of steps is not discretionary — you cannot skip OFAC screening, you cannot issue a recommendation before rule validation. An autonomous agent (ReAct loop) can choose its own tool order, which is incompatible with regulatory compliance.

LangGraph compiles the workflow into an explicit graph. The transition logic is code, not a prompt. This means:
- The sequence is auditable: every state transition is logged
- Failures are classified: each node has defined terminal conditions
- Human review routing is deterministic: specific conditions always trigger escalation

### State structure

```python
class UnderwritingState(TypedDict):
    # ── Immutable input context ────────────────────────────────────────────────
    run_id: str
    application_id: str
    requesting_user_id: str
    requesting_user_role: str
    applicant: dict            # ApplicantProfile.model_dump()
    coverage_request: dict     # CoverageRequest.model_dump()
    submitted_documents: list[str]

    # ── Workflow control ──────────────────────────────────────────────────────
    current_node: str
    iteration_count: int
    errors: Annotated[list[str], operator.add]   # append-only (LangGraph merge)
    retrieval_degraded: bool   # forces human review when True

    # ── RAG outputs ───────────────────────────────────────────────────────────
    retrieval_query: str
    retrieved_chunks: list[dict]      # list[RetrievedChunk.model_dump()]
    policy_context_summary: str

    # ── Risk scoring ──────────────────────────────────────────────────────────
    risk_scores: list[dict]           # list[RiskScore.model_dump()]
    composite_risk_score: float
    risk_flags: list[str]

    # ── Rule validation ───────────────────────────────────────────────────────
    rule_results: list[dict]          # list[RuleResult.model_dump()]
    blocker_rules_failed: bool
    warning_count: int

    # ── LLM synthesis ─────────────────────────────────────────────────────────
    synthesis_prompt_tokens: int
    recommendation: str               # "approve" | "decline" | "refer"
    confidence_score: float
    reasoning_narrative: str
    cited_chunk_ids: list[str]
    underwriting_class: Optional[str]        # preferred_plus | preferred | standard_plus | standard | substandard | decline
    table_rating: Optional[str]              # A–P (substandard cases only)
    flat_extra_per_thousand: Optional[float] # extra premium per $1,000 face amount
    suggested_conditions: list[str]

    # ── Human review gate ─────────────────────────────────────────────────────
    human_review_required: bool
    human_review_reason: str
    reviewer_id: Optional[str]
    reviewer_decision: Optional[str]
    reviewer_notes: Optional[str]
    review_completed_at: Optional[str]

    # ── Failure tracking ──────────────────────────────────────────────────────
    failure_node: Optional[str]
    failure_reason: Optional[str]

    # ── Audit trail (append-only) ─────────────────────────────────────────────
    audit_trail: Annotated[list[dict], operator.add]  # append-only (LangGraph merge)
```

### API response schemas

Key response schemas exposed by `underwriting-api`. All are Pydantic v2 models in `services/underwriting-api/src/underwriting_api/schemas.py`.

**`ApplicationAcceptedResponse`** — 202 response for `POST /v1/applications`:
```python
class ApplicationAcceptedResponse(BaseModel):
    application_id: str
    run_id: str
    status: str = "queued"
    message: str = "Application accepted. Workflow dispatched."
```

**`PolicyCitation`** — one resolved chunk, returned in `AssessmentResponse.cited_chunks`:
```python
class PolicyCitation(BaseModel):
    chunk_id: str
    document_name: str
    section_heading: Optional[str]
    effective_date: Optional[str]   # ISO date string YYYY-MM-DD
    page_number: Optional[int]
    content: Optional[str]          # chunk text (may be None when not fetched)
    score: Optional[float]          # RRF score from retrieval
```

**`AssessmentResponse`** — returned by `GET /v1/applications/{id}/assessment` and `POST /v1/applications/{id}/review`:
```python
class AssessmentResponse(BaseModel):
    # Identity
    assessment_id: Optional[str]
    application_id: str
    run_id: Optional[str]

    # Run lifecycle
    run_status: str                           # queued | processing | complete | failed | pending_human_review
    current_node: Optional[str]
    started_at: Optional[datetime]
    completed_at: Optional[datetime]

    # Assessment output
    assessment_status: Optional[str]          # pending_human_review | completed | failed
    recommendation: Optional[str]            # approve | decline | refer
    confidence_score: Optional[float]
    composite_risk_score: Optional[float]
    reasoning_narrative: Optional[str]
    suggested_conditions: list[str]
    underwriting_class: Optional[str]        # preferred_plus | preferred | standard_plus | standard | substandard | decline
    table_rating: Optional[str]              # A–P for substandard cases
    flat_extra_per_thousand: Optional[float]

    # Review gate
    human_review_required: bool = False
    human_review_reason: Optional[str]

    # Risk metadata
    risk_flags: list[str]                    # NOT rule_results — flags set by risk_scorer
    blocker_rules_failed: bool = False

    # Failure info (null on success)
    failure_node: Optional[str]
    failure_reason: Optional[str]

    # Provenance
    workflow_version: Optional[str]

    # Citations — chunk IDs from state, resolved to full objects by the API layer
    cited_chunk_ids: list[str]               # raw UUIDs stored in assessment row
    cited_chunks: list[PolicyCitation]       # full citation objects joined from policy_chunks

    # Reviewer decision (populated after POST /v1/applications/{id}/review)
    reviewer_decision: Optional[str]         # approve | decline | refer
    reviewer_notes: Optional[str]
    reviewed_at: Optional[datetime]
```

**`ReviewDecisionRequest`** — body for `POST /v1/applications/{id}/review`:
```python
class ReviewDecisionRequest(BaseModel):
    decision: str                # "approve" | "decline" | "refer"
    notes: Optional[str] = None
```

**`ApplicationListItem`** and **`ApplicationListResponse`** — returned by `GET /v1/applications`:
```python
class ApplicationListItem(BaseModel):
    application_id: str
    applicant_name: str                      # required — always populated at creation
    applicant_id: str
    line_of_business: str                    # required — always populated at creation
    face_amount: float                       # required — always populated at creation
    effective_date: str                      # ISO date string YYYY-MM-DD
    submitted_by: Optional[str]
    submitted_at: Optional[datetime]
    run_id: Optional[str]
    run_status: Optional[str]
    assessment_id: Optional[str]
    assessment_status: Optional[str]
    recommendation: Optional[str]
    reviewer_decision: Optional[str]
    confidence_score: Optional[float]
    composite_risk_score: Optional[float]
    human_review_required: bool = False
    blocker_rules_failed: bool = False

class ApplicationListResponse(BaseModel):
    items: list[ApplicationListItem]
    total: int
    page: int
    page_size: int
```

**`RunStatusResponse`** — returned by `GET /v1/runs/{run_id}` (alternate polling path when caller has run_id but not application_id):
```python
class RunStatusResponse(BaseModel):
    run_id: str
    application_id: str
    run_status: str
    current_node: Optional[str]
    started_at: Optional[datetime]
    completed_at: Optional[datetime]
    # Assessment summary (null while still processing)
    assessment_id: Optional[str]
    assessment_status: Optional[str]
    recommendation: Optional[str]
    confidence_score: Optional[float]
    composite_risk_score: Optional[float]
    human_review_required: Optional[bool]
    failure_node: Optional[str]
    failure_reason: Optional[str]
```

**`DashboardStats`** and **`LobStat`** — returned by `GET /v1/stats`:
```python
class LobStat(BaseModel):
    line_of_business: str
    count: int
    approved: int
    declined: int
    referred: int
    avg_risk_score: Optional[float]

class DashboardStats(BaseModel):
    total: int
    approved: int
    declined: int
    referred: int
    pending_review: int
    failed: int
    human_review_count: int
    avg_risk_score: Optional[float]
    avg_confidence: Optional[float]
    by_lob: list[LobStat]
```

**`WorkflowTask`** — Redis queue payload (produced by `underwriting-api`, consumed by `underwriting-agent`):
```python
@dataclass
class WorkflowTask:
    task_id: str             # == run_id (for idempotency checks)
    run_id: str
    application_id: str      # pre-created DB UUID
    requesting_user_id: str
    requesting_user_role: str
    trace_id: str            # propagated X-Trace-ID header
    correlation_id: str      # propagated X-Correlation-ID header
    applicant: dict          # ApplicantProfile.model_dump()
    coverage_request: dict   # CoverageRequest.model_dump()
    submitted_documents: list[str]
```
Pushed via `RPUSH underwriting:task_queue` (Redis DB 1). The agent consumer uses `BLPOP` with a 5-second timeout to yield the event loop between polls.

### Node-by-node explanation

Nine nodes. The graph compiles to this topology:

```
START → intake_validator
           │
           ├─ (OFAC hit / schema error) ─────────────────────────────────┐
           ▼                                                              │
    document_retriever                                                    │
           │                                                              │
           ▼                                                              │
      risk_scorer                                                         │
           │                                                              │
           ▼                                                              │
     rule_validator ─── (DB error) ──────────────────────────────────────┤
           │                                                              │
           ▼                                                              │
       synthesizer ──── (LLM error / 429) ──────────────────────────────┤
           │                                                              │
           ▼                                                              ▼
  human_review_router                                            error_handler → END
     │           │
     │ (review   │ (no review
     │  required)│  required)
     ▼           ▼
human_review_ output_formatter
    wait            │
     │              │
     └──────┬───────┘
            ▼
           END
```

**intake_validator**: Validates Pydantic schema, checks LOB is supported, runs OFAC screening. If OFAC returns a hit, the workflow terminates immediately (`failure_reason = "ofac_hit"`). No retries — OFAC failures are terminal in a regulated environment.

**document_retriever**: Runs hybrid search (semantic + keyword) against `policy_chunks` filtered by LOB. Returns top-8 chunks via RRF fusion. If pgvector is unavailable after 2 retries, sets `retrieval_degraded = True` and proceeds with empty chunks. Any workflow with `retrieval_degraded = True` is forced to human review, regardless of confidence score.

**risk_scorer**: Calls MIB (coded medical history), Rx Check (prescription drugs), health profile (BMI, conditions, nicotine), financial review (STOLI risk, income multiple), and life history (prior policies, lapses) in parallel. Each tool has 2 retries with exponential backoff. OFAC tool failure is terminal; other tool failures set the score as `unavailable` and proceed with partial data. Computes `composite_risk_score` (0–100) from available inputs.

**rule_validator**: Evaluates the applicant against the rules engine (eligibility rules, exclusion triggers, mandatory endorsements). Produces `rule_results` (list of `RuleResult` dicts with `passed`, `severity`, `rule_id`). If any rule with blocker severity fails, sets `blocker_rules_failed = True`.

**synthesizer**: Calls GPT-4o with retrieved policy chunks + risk scores + rules output. Produces `recommendation`, `confidence_score`, `reasoning_narrative`, and `cited_chunk_ids`. The fallback synthesizer (no API key or quota exceeded) applies conservative rule-based logic. One retry on 5xx; rate limit (429) is terminal for this run.

**human_review_router**: Evaluates the synthesis output and sets `human_review_required = True` if any of these conditions are met: `retrieval_degraded = True`, `composite_risk_score >= 85.0`, `confidence_score < 0.72`, `blocker_rules_failed = True`, or `recommendation = "refer"`. This node only sets the flag — the conditional graph edge routes to either `human_review_wait` or `output_formatter`.

**human_review_wait**: Activated when `human_review_required = True`. Resolves citations from `policy_chunks` and **writes a partial assessment record to PostgreSQL immediately** with `status = "pending_human_review"`. This makes the case visible to reviewers via `GET /v1/applications/{id}/assessment` without waiting for a reviewer decision. The graph then terminates — resumption is handled out-of-band by `POST /v1/applications/{id}/review`, which updates the assessment row with the reviewer's decision. The LangGraph graph is not re-entered (Phase 4 interrupt/resume with `AsyncRedisSaver` is a planned enhancement).

**output_formatter**: Activated when `human_review_required = False`. Resolves `cited_chunk_ids` to full citation strings (document name, section, effective date, page). Writes the final `assessment` record to PostgreSQL with status `complete`.

**error_handler**: Classifies raw exceptions into named categories: `database_unavailable`, `external_api_unavailable`, `llm_unavailable`, `validation_failed`, `ofac_hit`, `max_iterations_exceeded`, `unknown`. Persists a partial result with `status = "failed"` and the `failure_node` field identifies which node triggered the failure. Always routes to END — error_handler is unconditionally terminal in Phase 3.

### Human review routing

`human_review_required = True` is set when any of:
- `retrieval_degraded == True` (policy context unavailable — cannot assess without it)
- `composite_risk_score >= 85.0` (high-risk threshold; configurable via `HUMAN_REVIEW_RISK_SCORE_THRESHOLD`)
- `confidence_score < 0.72` (synthesis uncertainty threshold; configurable via `HUMAN_REVIEW_CONFIDENCE_THRESHOLD`)
- `blocker_rules_failed == True` (any recommendation — compliance requires sign-off on blocker failures)
- `recommendation == "refer"` (synthesizer explicitly referred; always escalated regardless of score)

These conditions are evaluated by `human_review_router` in code order; any one is sufficient.

Human review decisions are never overridden by the AI. The workflow produces a recommendation and supporting rationale; a human underwriter makes the final binding decision on referred cases.

---

## 5. RAG System Design

### Ingestion pipeline

```
S3 upload → EventBridge → SQS → document-ingestion service
    → download (streaming, up to 100MB)
    → parse (pdfplumber / python-docx / TXT)
    → section heading extraction (regex + font size heuristic)
    → chunk (RecursiveCharacterTextSplitter, 400 tokens, 50 overlap)
    → embed (OpenAI text-embedding-3-small, batch=100, retry on RateLimitError)
    → upsert to pgvector (ON CONFLICT DO UPDATE — supports re-ingestion)
    → deactivate old chunks (atomic transaction with upsert)
    → update policy_documents.status = 'active'
```

### Chunking strategy

**RecursiveCharacterTextSplitter** with insurance-document-aware separators:
```
["\n## ", "\n### ", "\n\n", "\n", ". ", " "]
```
Chunk size: 400 tokens (tiktoken `cl100k_base`). Overlap: 50 tokens. Minimum chunk: 50 tokens.

**Why 400 tokens:** Insurance policy clauses reference each other densely. At 512+ tokens a single chunk embeds too much context, reducing retrieval precision. At 256 tokens individual clauses fragment. 400 preserves section structure while staying within prompt budget constraints.

### Embedding choice

**OpenAI `text-embedding-3-small`** (1536 dimensions). Cost: $0.02/1M tokens. A 200K-chunk corpus costs ~$1.60 to embed. Supports Matryoshka dimension reduction. OpenAI is used for both embeddings and LLM synthesis (GPT-4o), keeping a single vendor in the AI provider layer and reducing the number of data processing agreements required in a regulated environment.

### Hybrid search (RRF fusion)

Two legs run in parallel:
1. **Semantic:** pgvector cosine similarity ANN — finds conceptually related content even when exact terms differ
2. **Keyword:** PostgreSQL `tsvector` / `ts_rank_cd` — finds exact policy terms, section codes, coverage names

**Fusion:** Reciprocal Rank Fusion with `k=60`:
```
RRF_score = Σ 1 / (k + rank_i)
```
Both legs return top-20. RRF merges them. Final top-8 chunks go to the LLM (~3,200 tokens of context).

**Pre-filter always applied:** `line_of_business = :lob AND is_active = TRUE`. This prevents a `ul` query from retrieving `term_life` policy clauses.

**Why RRF over score normalization:** Cosine distance and `ts_rank_cd` are on incompatible scales. Normalizing requires score distribution knowledge at query time. RRF only needs rank position — robust to scale differences and empirically outperforms score fusion on retrieval benchmarks.

### Citation strategy

The LLM outputs chunk IDs, not citation strings. The `output_formatter` node resolves IDs to full citations:
```
[Term Life Product Guidelines 2024, §2.4 – Table Rating Schedule, effective 2024-01-01, p.12]
```
This prevents hallucinated citations. The LLM cannot invent a citation that doesn't exist in the retrieved chunks.

---

## 6. API Design

### Endpoints

| Method | Path                             | Auth                                          | Description                              |
|--------|----------------------------------|-----------------------------------------------|------------------------------------------|
| POST   | /v1/applications                 | underwriter+                                  | Submit application, returns 202          |
| GET    | /v1/applications                 | all roles                                     | List applications (paginated)            |
| GET    | /v1/applications/{id}            | all roles                                     | Get application metadata                 |
| GET    | /v1/applications/{id}/assessment | all roles                                     | Poll for assessment result               |
| POST   | /v1/applications/{id}/review     | reviewer, senior_underwriter, manager, admin  | Submit human reviewer decision           |
| GET    | /v1/runs/{run_id}                | all roles                                     | Get workflow run details                 |
| GET    | /v1/stats                        | all roles                                     | Dashboard KPI aggregates + per-LOB stats |
| GET    | /health                          | none                                          | Liveness check                           |
| GET    | /metrics                         | none                                          | Prometheus scrape endpoint               |

### Async pattern (202 + polling)

`POST /v1/applications` returns `202 Accepted` immediately after:
1. Validating the request (Pydantic, RBAC)
2. Writing the `application` row to PostgreSQL (status=queued)
3. Pushing the task to Redis

The client then polls `GET /v1/applications/{id}/assessment`. This returns 200 with the current status at every poll — `queued`, `processing`, `complete`, or `failed`. No 202 on GET.

**Why not WebSocket:** Insurance clients (broker portals, underwriting systems) are not web UIs that maintain persistent connections. HTTP polling is simpler to implement, debug, and proxy through enterprise firewalls.

### RBAC

Four roles: `admin`, `senior_underwriter`, `underwriter`, `reviewer`.

Implemented as FastAPI `Depends` (`require_roles(["underwriter", "senior_underwriter"])`), not Starlette middleware. Per-route granularity enforces this permission matrix:

| Role              | POST /v1/applications | POST /v1/applications/{id}/review | GET (all read endpoints) |
|-------------------|-----------------------|-----------------------------------|--------------------------|
| `reviewer`        | ✗                     | ✓                                 | ✓                        |
| `underwriter`     | ✓                     | ✓                                 | ✓                        |
| `senior_underwriter` | ✓                  | ✓                                 | ✓                        |
| `admin`           | ✓                     | ✓                                 | ✓                        |

Reviewers cannot *create* applications but can *approve, decline, or refer* flagged cases via the review endpoint. Roles are extracted from the JWT `roles` claim after signature verification against Okta JWKS.

### Correlation ID strategy

Every request generates (or echoes client-supplied) a `X-Correlation-ID` UUID. Injected into:
- Every log line via structlog context
- Every error response body (`{"error": {..., "correlation_id": "..."}}`  )
- The Redis task payload (propagated to the agent worker)
- The PostgreSQL `runs` row

This creates a traceable chain from the initial API call through the async workflow to the final database record, queryable via Loki or CloudWatch Logs.

---

## 7. Reliability Design

### Retry matrix

| Node                 | Retryable Errors              | Max Retries | Delay       | Terminal Condition                    |
|----------------------|-------------------------------|-------------|-------------|---------------------------------------|
| intake_validator     | None                          | 0           | —           | OFAC hit; schema error                |
| document_retriever   | DB timeout, connection error  | 2           | 1s, 2s      | Unavailable → degrade (empty chunks)  |
| risk_scorer          | 5xx / timeout per tool        | 2 per tool  | 2s, 4s      | OFAC tool failure = terminal          |
| rule_validator       | DB connection error           | 2           | 1s, 2s      | Rules DB unavailable                  |
| synthesizer          | LLM 5xx / timeout             | 1           | 2s          | 429 rate limit; context > token limit |
| output_formatter     | DB write error                | 2           | 1s, 2s      | DB unavailable after retries          |

### Fallback strategies

- **Retrieval degraded:** Proceed with empty policy context, set `retrieval_degraded = True`, force human review. Never block the workflow — a human can still make the decision.
- **Risk tool unavailable (non-OFAC):** Proceed with partial risk scores, flag in narrative. Composite score is computed from available data only.
- **LLM unavailable:** After one retry, route to `error_handler`. The application is marked `failed` with `failure_reason = "llm_unavailable"`. The client can resubmit.

### Error classification

Raw exceptions are never stored. The `error_handler` maps them to human-readable categories:
`database_unavailable`, `external_api_unavailable`, `llm_unavailable`, `validation_failed`, `ofac_hit`, `unknown`.

This is a compliance requirement: audit logs must be understandable by an underwriter or compliance officer, not an engineer.

### Human-in-the-loop

The platform is designed as a **decision support system**, not an autonomous decision maker:
- `recommendation = "refer"` always requires human review before any coverage is bound
- `recommendation = "decline"` with a blocker rule requires senior underwriter sign-off
- Human overrides are tracked (override rate > 20%/day triggers an ML team alert)

---

## 8. Evaluation Strategy

### Why evals are required for agents

Unit tests verify that code paths execute without error. They cannot tell you whether the agent makes the correct underwriting decision. An agent test that passes is not evidence of correctness — it is evidence that nothing crashed.

The problem with AI agents is that correctness is *distributional*, not boolean:
- A prompt change can silently degrade accuracy on ul cases while improving term_life accuracy
- A retrieval system change can reduce faithfulness in ways no unit test detects
- Threshold changes in the synthesizer node can shift borderline cases between approve and refer without any test failure

A golden dataset eval harness solves this by measuring decision quality across the actual distribution of case types on every code change, with numeric baselines that make regressions immediately visible.

In a regulated environment this is also a compliance argument: you need reproducible, documented evidence that the AI makes correct decisions on known cases before deploying changes that affect binding coverage recommendations.

### Harness architecture

```
evals/
├── run_evals.py           # CLI entry point — argparse, fake/full dispatch, exit codes
├── config.py              # EvalConfig dataclass + Threshold definitions (min/max/blocking)
├── dataset_loader.py      # Load + validate golden_cases.json, apply subset/LOB/tag filters
├── mock_runner.py         # Deterministic workflow mock — no LLM, no DB, no external APIs
├── langsmith_client.py    # Optional LangSmith integration — no-op when API key absent
├── report.py              # Table + JSON formatters, threshold checker, exit code logic
├── evaluators/
│   ├── recommendation.py  # Exact match on recommendation field or failure_reason
│   ├── human_review.py    # Exact match on human_review_required
│   ├── structured_output.py # Enum membership, range checks, required field presence
│   ├── risk_band.py       # composite_score → band matches expected band
│   ├── faithfulness.py    # Keyword heuristic (fake mode) or LLM-as-judge via GPT-4o-mini (full)
│   ├── citation.py        # §N.N citation coverage — full mode only, skip in fake
│   ├── rule_coverage.py   # rules_that_must_pass in output — full mode only, skip in fake
│   └── latency.py         # Per-case latency recording + p95 aggregate computation
└── datasets/
    └── golden_cases.json  # 50 pre-labeled cases with expected outputs
```

### Two evaluation modes

**`--mode fake` (default):** The mock runner produces deterministic `MockRunResult` objects based on `applicant_id` prefix routing — the same prefix scheme used by mock-services. No real services required: no PostgreSQL, no Redis, no OpenAI API. The full 50-case suite runs in under 1 second. This mode tests the *evaluator logic* — are the thresholds correctly configured, are pass/fail rules right?

**`--mode full`:** Calls the real `run_workflow()` function from `underwriting-agent` against a test PostgreSQL database with seeded policy chunks. Tests *agent quality* — does the real LangGraph workflow produce correct decisions? Requires `TEST_DATABASE_URL` and `OPENAI_API_KEY`. Runs in CI against the real workflow before merging agent changes.

The two modes are complementary: fake runs on every PR to catch evaluator or dataset regressions; full runs in CI and nightly to catch agent regressions.

### Mock runner design

The mock runner routes each case to a pre-determined `MockRunResult` based on `applicant_id` prefix:

| Prefix pattern  | Status                | Recommendation | Failure reason              |
|-----------------|----------------------|----------------|-----------------------------|
| `OFAC-ERROR-*`  | `failed`             | `""`           | `external_api_unavailable`  |
| `OFAC-*`        | `failed`             | `""`           | `ofac_hit`                  |
| `DECLINE-*`     | `complete`           | `decline`      | —                           |
| `TABLE-*`       | `pending_human_review` | `refer`      | —                           |
| `TOBACCO-*`     | `complete`           | `approve`      | —  (smoker rate class)      |
| `HIGH-*`        | `pending_human_review` | `refer`      | —                           |
| `*-RD-*` / `*-MD-*` | `pending_human_review` | `refer` | —                          |
| `*-LC-*`        | `pending_human_review` | `refer`      | —                           |
| All others      | `complete`           | `approve`      | —                           |

Composite risk score varies by `nicotine_status` and underwriting class on standard paths: `preferred_plus` → 35, `preferred` → 42, `standard_plus` → 52, `standard` → 58, `substandard` → 72. This replicates what the real risk scorer would produce via mock-services.

This design means golden dataset expected outputs can be verified mechanically in fake mode, confirming that the evaluator logic is correct before testing the real agent in full mode.

### Golden dataset

`evals/datasets/golden_cases.json` — 50 pre-labeled cases:
- **40% approve** (20 cases): standard approvals across preferred_plus/preferred/standard tiers, all 6 life insurance LOBs
- **30% decline** (15 cases): 5 terminal failures (OFAC hits + OFAC API error) + 10 blocker rule triggers (STOLI risk, income multiple exceeded, uninsurable health)
- **30% refer** (15 cases): high composite risk, table ratings, retrieval degraded, missing MIB/Rx Check data, low-confidence synthesis

**Subset tiers** control how many cases run per context:

| Subset  | Cases | LOB coverage         | Typical use                              |
|---------|-------|----------------------|------------------------------------------|
| `smoke` | 10    | 1–2 per LOB          | Pre-commit sanity check, runs < 1s       |
| `ci`    | 25    | ~4–5 per LOB (all 6) | Pre-merge CI gate, representative sample |
| `all`   | 50    | all 50               | Nightly or pre-release full run          |

Smoke ⊂ CI ⊂ all: the `eval_tier:smoke` and `eval_tier:ci` tags on each case drive inclusion.

### Eight evaluators and CI thresholds

Each evaluator targets a specific failure mode. The blocking/warning distinction reflects the severity of the failure in a regulated context.

| Evaluator                  | What it catches                                       | Threshold | On failure   |
|----------------------------|-------------------------------------------------------|-----------|--------------|
| `recommendation_accuracy`  | Wrong decision (approve/decline/refer mismatch)       | ≥ 90%     | Block merge  |
| `human_review_routing`     | Missed escalation — AI decides when human must review | ≥ 90%     | Block merge  |
| `structured_output_validity` | Invalid schema — downstream systems receive bad data | 100%      | Block merge  |
| `faithfulness`             | Hallucinated reasoning — narrative not in policy text | ≥ 80%     | Block merge  |
| `rule_coverage`            | Rules engine output not surfaced in recommendation    | 100%      | Block merge  |
| `citation_precision`       | Irrelevant chunks cited — retrieval quality degraded  | ≥ 75%     | Warning only |
| `risk_band_accuracy`       | Risk score calibration drift                          | ≥ 80%     | Warning only |
| `p95_latency`              | Performance regression — workflow too slow for SLA    | ≤ 45s     | Warning only |

`human_review_routing` blocks merges because a missed escalation in a regulated environment is a compliance violation, not just a quality issue. `p95_latency` is a warning because a 5% slowdown does not break anything immediately.

**Mode-dependent skip:** `citation_precision` and `rule_coverage` are always `⊘ SKIP` in fake mode. The mock runner uses a fallback narrative template with no chunk IDs or rule references. Returning 0% would produce false threshold failures; returning 100% would mask real failures when switching to full mode. Explicit skip is the correct behavior.

### LangSmith integration

`LangSmithEvalClient` wraps the LangSmith SDK with a no-op mode: when `LANGSMITH_API_KEY` is absent or the `langsmith` package is not installed, all methods succeed silently. The eval harness is fully functional without LangSmith access.

When enabled, each eval run:
1. Creates or reuses a dataset named `EVAL_DATASET_NAME` (default: `underwriting-golden-v1`) — one dataset per schema version
2. Logs each case result as a LangSmith run under `EVAL_PROJECT` (default: `local-underwriting-evals`)
3. Logs evaluator scores as feedback on each run (enables cross-experiment score comparison)
4. Creates a summary run for the experiment grouping all case runs

This enables root-cause analysis on failing cases: navigate to the failing run in LangSmith and inspect the full workflow trace — what chunks were retrieved, what the LLM was given, what it produced.

### Offline vs online monitoring

These are two separate concerns that use separate tooling:

| Concern           | Tooling                        | Question answered                        |
|-------------------|--------------------------------|------------------------------------------|
| Offline eval      | Golden dataset + LangSmith     | Does the agent make correct decisions?   |
| Online monitoring | Prometheus + Grafana + LangSmith production traces | Is the system healthy right now? |

Prometheus/Grafana handles live production health: latency, throughput, error rates, queue depth. LangSmith handles the evaluation story where trace inspection is critical: "why did this specific case fail, and did my last change help?"

The human override rate (tracked as `underwriting_human_review_queue_depth` gauge) serves as an online proxy for recommendation quality: if underwriters override > 20% of AI recommendations in a day, the ML team is alerted.

---

## 9. Security Design

### Authentication (OIDC/JWT)

Okta is the identity provider. Tokens are RS256-signed JWTs. The API validates:
1. Signature against Okta JWKS (cached 5 minutes; `jti` blacklist not implemented — rely on short expiry)
2. `aud` claim matches `api://underwriting`
3. `iss` claim matches Okta domain

**Local dev bypass:** When `ENVIRONMENT=local` and `SETTINGS.dev_bypass_auth=True`, the `X-Dev-User` header is accepted in lieu of a JWT. Both guards must be true — environment variable alone is insufficient.

### RBAC

Roles extracted from JWT `roles` claim. Four roles with escalating privilege:
- `reviewer`: read all endpoints + submit review decisions (`POST /v1/applications/{id}/review`)
- `underwriter`: submit applications + read + review decisions
- `senior_underwriter`: same as underwriter (no additional API permissions; business distinction used for audit)
- `admin`: full access + admin endpoints

Enforced as FastAPI `Depends` on each route. Failed authorization returns 403 with the correlation ID.

### Secrets handling

No secrets in code or environment variable files committed to git. In production:
- AWS Secrets Manager stores DB credentials, API keys
- External Secrets Operator syncs secrets to Kubernetes Secret objects
- stakater/Reloader triggers rolling restarts when secrets rotate
- IRSA (IAM Roles for Service Accounts) scopes each pod's AWS permissions to only what it needs

Local development uses `.env` (gitignored) based on `.env.example` with placeholder values.

### Audit logging

Every underwriting decision is persisted with a full `audit_trail` JSONB array recording every node execution, inputs, outputs, and timestamps. This satisfies insurance regulatory requirements for decision audit trails (typically 7-year retention).

Sensitive fields (`ssn`, `dob`, `address`) are masked before sending to LangSmith via a custom callback.

---

## 10. Observability

### Structured logs (JSON)

Every service emits JSON logs conforming to a shared schema enforced by `underwriting_shared.logging`.
`configure_logging()` is called once at service startup; `bind_contextvars()` injects
`run_id`, `application_id`, `trace_id`, and `node` into every log line for the duration of a
request or workflow execution.

```json
{
  "timestamp": "2026-04-26T10:30:00.123Z",
  "level": "INFO",
  "service": "underwriting-agent",
  "version": "0.3.0",
  "environment": "local",
  "trace_id": "4bf92f35...",
  "run_id": "uuid",
  "application_id": "uuid",
  "user_id": null,
  "node": "risk_scorer",
  "event": "external_api_call_completed",
  "duration_ms": 234,
  "message": "MIB coded history retrieved"
}
```

Key design decisions:
- **Null fields are present, never omitted** — Loki field cardinality requires consistent keys
- **Error taxonomy, not exception names** — `failure_reason` uses a 6-value vocabulary (`ofac_hit`, `llm_unavailable`, `database_unavailable`, `external_api_unavailable`, `validation_failed`, `unknown`)
- **Probe paths excluded** — `/health`, `/ready`, `/metrics` are skipped by the logging middleware to prevent scrape noise

### Prometheus metrics

All metric instances live in `shared/src/underwriting_shared/metrics_registry.py` — a singleton
module. Centralizing creation prevents `ValueError: Duplicated timeseries` from the
`prometheus_client` module registry when multiple services import the same package.

Each service mounts `make_asgi_app()` at `/metrics` as a sub-ASGI app that bypasses the full
FastAPI middleware stack (bypassing auth and logging is intentional — see Decision 68).

Full metric catalog:

| Metric | Type | Labels | Purpose |
|--------|------|--------|---------|
| `underwriting_assessments_total` | Counter | `status`, `recommendation`, `lob` | Assessment volume and outcome distribution |
| `underwriting_assessment_latency_seconds` | Histogram | `lob`, `recommendation` | End-to-end workflow latency |
| `underwriting_human_review_total` | Counter | `lob`, `reason` | Human review routing volume |
| `underwriting_workflow_failures_total` | Counter | `failure_reason`, `failure_node`, `lob` | Failure taxonomy |
| `underwriting_workflow_node_duration_seconds` | Histogram | `node`, `status` | Per-node latency — isolates slow nodes |
| `underwriting_llm_requests_total` | Counter | `provider`, `model`, `status` | LLM call volume and error rate |
| `underwriting_llm_latency_seconds` | Histogram | `provider`, `model` | LLM response time |
| `underwriting_llm_token_usage_total` | Counter | `model`, `token_type` | Cost proxy (prompt + completion tokens) |
| `underwriting_external_api_call_duration_seconds` | Histogram | `api`, `status_code` | Per-API latency |
| `underwriting_external_api_failures_total` | Counter | `api` | Retries-exhausted failures |
| `underwriting_human_review_queue_depth` | Gauge | `lob` | Queue backlog monitoring |
| `underwriting_rag_retrieval_duration_seconds` | Histogram | `search_type` | Semantic / keyword / hybrid legs |
| `underwriting_rag_chunks_retrieved` | Histogram | `lob` | Retrieval quality signal |
| `underwriting_document_ingestion_total` | Counter | `status`, `lob` | Ingestion health |

Histogram buckets for all duration metrics: `[0.1, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0, 60.0]`

### Alerting (Prometheus rules)

Eight alert rules in `observability/prometheus/alert_rules.yml`:

| Alert | Condition | Severity | Team |
|-------|-----------|----------|------|
| `UnderwritingHighFailureRate` | Failure rate > 10% for 5m | critical | ml-platform |
| `UnderwritingLLMFailureRate` | LLM error rate > 5% for 5m | critical | ml-platform |
| `UnderwritingHighP95Latency` | P95 latency > 45s for 10m | warning | ml-platform |
| `UnderwritingNodeLatencySpike` | Node P95 > 15s for 5m | warning | ml-platform |
| `UnderwritingRulesEngineDown` | Rules engine failures > 0 for 3m | critical | platform |
| `UnderwritingOFACApiDown` | OFAC failures > 0 for 3m | critical | compliance |
| `UnderwritingExternalApiElevatedErrors` | Any API failure rate > 0.5/s for 5m | warning | ml-platform |
| `UnderwritingHumanReviewRateAnomaly` | Review rate > 30% for 15m | warning | ml-platform |

Key design decision: `UnderwritingHumanReviewRateAnomaly` is the primary AI quality signal in
production. Human override rate is a zero-delay proxy for recommendation accuracy — no labeled
data needed, no evaluation pipeline latency.

### Grafana dashboard

Pre-built dashboard at `observability/grafana/dashboards/underwriting_dashboard.json`,
auto-provisioned via `observability/grafana/provisioning/`. 18 panels across 6 sections:
- Request throughput, latency (p50/p95/p99), failure rate stat
- Decision distribution pie + per-LOB breakdown + human review queue depth
- LangGraph node P95 duration + success/failure breakdown
- LLM latency, token usage, request status
- External API P95 latency + failure rate
- RAG retrieval duration + chunks retrieved + ingestion status

### LangSmith traces

Every workflow run is traced to LangSmith project `{env}-underwriting-agent`. The
`RunnableConfig` metadata passed to the compiled graph includes:
- `application_id`, `run_id`, `lob`, `environment`, `workflow_version`
- Tags: `lob:{value}`, `env:{value}`, `recommendation:{value}`

Sensitive fields (`applicant.ssn`, `applicant.dob`, `applicant.address`) are masked via the
LangSmith custom callback before being sent. Eval results from the offline harness are stored
under `ci-underwriting-evals`, enabling side-by-side quality comparison across code changes.

### Two-tier observability: operational vs quality

| Concern | Tool | Alert channel | Why |
|---------|------|---------------|-----|
| Latency, error rate, throughput | Prometheus/Grafana | PagerDuty → SRE | Infrastructure response — metrics are sufficient |
| Human review rate anomaly | Prometheus | PagerDuty → ML team | Model quality signal — no trace needed to triage |
| Recommendation accuracy drop | LangSmith online monitor | Slack → ML team | Requires trace inspection to diagnose root cause |
| Individual run root cause | Structured logs + LangSmith | N/A — manual | Requires full input/output context per run |

---

## 11. Local Development Setup

### docker-compose services

```yaml
postgres:           # PostgreSQL 16 + pgvector extension (port 5432)
redis:              # Redis 7, AOF persistence (port 6379)
mock-services:      # MIB, Rx Check, OFAC, Financial Review stubs (port 8003)
underwriting-api:   # FastAPI gateway, hot-reload (port 8000)
underwriting-agent: # LangGraph worker, hot-reload (port 8001)
document-ingestion: # Ingestion pipeline (port 8002)
prometheus:         # Scrapes all /metrics endpoints (port 9090)
grafana:            # Pre-loaded underwriting dashboard (container port 3000, host port 3001)
```

### How services interact locally

```
1. docker-compose up
2. POST http://localhost:8000/v1/applications  (X-Dev-User: underwriter)
   → underwriting-api creates DB row, pushes to Redis
3. underwriting-agent polls Redis, runs workflow
   → calls mock-services for OFAC/MIB/RxCheck/FinancialReview
   → queries postgres for policy chunks (must seed data first)
   → calls OpenAI GPT-4o for synthesis (requires OPENAI_API_KEY)
4. GET http://localhost:8000/v1/applications/{id}/assessment
   → returns completed assessment
5. Grafana http://localhost:3001 shows live metrics
```

**Seeding policy documents:**
```bash
# Place a PDF in data/sample_policies/
# Add matching .meta.json with LOB + effective_date
# Trigger ingestion:
curl -X POST http://localhost:8002/v1/ingest \
  -H "Content-Type: application/json" \
  -d '{"s3_key": "sample_policies/term_life_guidelines_2024.txt"}'
```

---

## 12. Tradeoffs & Design Decisions

### LangGraph vs simple LangChain chains

**LangGraph chosen:** Explicit graph with typed state, named nodes, and declared transitions. Each node is independently testable. Failure paths are compile-time declarations, not runtime exceptions. The workflow graph is visualizable and auditable — critical for regulated industries.

**Simple chains rejected:** A sequential chain (`LCEL` pipeline) does not model conditional transitions (e.g., "if OFAC hit, terminate; else continue"). Adding branching logic to a chain produces unmaintainable imperative code inside callbacks.

**Autonomous agents rejected:** ReAct-style agents decide their own tool order. Insurance underwriting requires a mandated sequence (OFAC screening always before risk scoring). Autonomous ordering is a compliance violation.

### pgvector vs external vector DB (Pinecone, Weaviate)

**pgvector chosen:** Policy chunks and application data share the same transactional boundary. An assessment that cites policy chunk IDs and the chunk records themselves must be consistent — a JOIN across two databases requires distributed transactions. pgvector keeps everything in one ACID-compliant store.

**External vector DB rejected:** Adds a second vendor (DPA, security review, availability dependency). HNSW at our corpus size (200K chunks) has acceptable ANN performance. If the corpus grows to tens of millions of chunks, revisit.

### Redis list queue vs SQS

**Redis list chosen for local dev:** Runs in docker-compose with zero infrastructure. LPUSH/BRPOP semantics are simple. Good enough for a single-worker, single-consumer pattern.

**SQS for production:** Standard production queue with visibility timeout, dead-letter queue, and CloudWatch alarms. The task payload format is identical — switching from Redis to SQS requires only changing the queue backend, not the worker logic.

**Pub/Sub (Redis) rejected:** Pub/sub drops messages if no subscriber is connected. A task queue with persistence is required — if the agent worker restarts mid-queue, messages must survive.

### Tool clients vs LangChain Tool abstraction

**Raw async httpx clients chosen:** Direct control over retry logic, timeout configuration, error classification, and metric instrumentation. Each external API call is independently observable (separate Prometheus histograms per API).

**LangChain Tool abstraction rejected:** The `Tool` interface adds a layer of indirection that complicates error classification (LangChain catches and re-raises exceptions in ways that lose the original status code). For a regulated system where "OFAC timeout" must be classified differently from "OFAC hit", the raw client is clearer.

### Mock runner (workflow mock) vs individual tool mocks

**Workflow mock chosen for evals:** The mock runner replaces the entire `run_workflow()` call with a deterministic function that routes based on `applicant_id` prefix. This tests the evaluator logic independently of the agent. Evaluators run against `MockRunResult` objects that match the real `RunResult` schema exactly — the same code paths that score production runs score eval runs.

**Individual tool mocks rejected:** Mocking individual components (LLM, pgvector, external APIs) in the eval harness creates circular validation — the mock agrees with itself by construction. It also means tests pass even when the evaluator thresholds or pass/fail logic is wrong, because there is nothing forcing the mock outputs to match what the real workflow would produce.

The separation is deliberate: fake mode validates the *harness*, full mode validates the *agent*.

### Pre-labeled golden dataset vs live human labeling

**Pre-labeled dataset chosen:** Fixed expected outputs on a frozen set of cases produce deterministic, comparable scores across every code change. The same 50 cases run the same way on every PR — `recommendation_accuracy = 94%` means the same thing today as it will in six months.

**Live human labeling rejected:** Real-time labeling against production traffic has hours of latency (incompatible with a CI gate), introduces label drift as annotators change, and won't reliably surface rare scenarios (OFAC hits, OFAC API failures, specific blocker combinations) that occur infrequently in production but must be covered in evals.

**The staleness tradeoff:** A frozen dataset can become misaligned with the product over time. The mitigation is `schema_version` on each case and a documented review cadence when the agent's decision logic changes. Online monitoring (human override rate) provides the continuous signal that catches staleness before it becomes a problem.

---

## 13. Completed Phases and Roadmap

### Phases 1–7 — Complete

| Phase | Deliverable                                                      |
|-------|------------------------------------------------------------------|
| 1     | Foundation: docker-compose, shared models, DB schema, mock-services |
| 2     | Document ingestion pipeline + pgvector hybrid search             |
| 3     | LangGraph agent workflow (all 9 nodes: 6 main + human_review_router + human_review_wait + error_handler) |
| 4     | FastAPI API layer: JWT/RBAC auth, async dispatch, correlation IDs |
| 5     | LangSmith eval harness: 50-case golden dataset, 8 evaluators, CI gate |
| 6     | Prometheus metrics registry, Grafana dashboard (18 panels), 8 alert rules, debugging playbook |
| 7     | Terraform (network/eks/security/data), Helm charts (all services), GitHub Actions CI/CD |

### Phase 7 — Infrastructure (EKS, ALB, Terraform) ✅ Complete

| Deliverable | Location | Key design choice |
|-------------|----------|-------------------|
| Terraform modules | `infra/terraform-aws/modules/` | Separate state file per env (not workspaces); modules: network, eks, security, data |
| VPC design | `modules/network/` | 3-tier subnets (public/private/isolated); one NAT per AZ in prod, shared in dev |
| EKS cluster | `modules/eks/` | Two node groups (system, application); managed node groups; OIDC provider for IRSA |
| IRSA roles | `modules/security/` | Pod-level IAM (not instance profile); principle of least privilege per service |
| Data layer | `modules/data/` | RDS PostgreSQL 16 with pgvector; ElastiCache Redis; S3 with versioning + KMS |
| Helm charts | `helm/charts/` | All 3 app services + observability; ExternalSecret, HPA, topology spread |
| Secrets rotation | ESO + Reloader | Zero-touch rotation: Secrets Manager → ESO → K8s Secret → Reloader restart |
| ALB Ingress | `underwriting-api` chart | ALB Controller (not NGINX); target-type: ip; ACM TLS termination |
| CI pipeline | `.github/workflows/app-ci.yml` | lint → mypy → unit → integration → build; OIDC, no static keys |
| CD pipeline | `.github/workflows/app-deploy-aws.yml` | ECR push → helm upgrade → LangSmith eval gate → rollback on failure |
| Infra pipeline | `.github/workflows/infra-plan-aws.yml` + `infra-apply-aws.yml` | Plan as PR comment; apply on merge; manual approval for prod |

---

## 14. Infrastructure Architecture

### Traffic flow

```
Internet
    │
    ▼
AWS Route 53 → ALB (internet-facing, port 443, ACM TLS)
    │
    ▼
Kubernetes Ingress (ingressClassName: alb, target-type: ip)
    │
    ├─ path /v1     ──→  underwriting-api Service :8000  → Pod × 2–10 (HPA)
    │                    (routes /v1/applications, /v1/runs/*)
    │
    ├─ path /health ──→  underwriting-api Service :8000  (ALB health check target)
    │
    └─ path /ready  ──→  underwriting-api Service :8000  (readiness probe)

Internal (ClusterIP — not reachable from internet):
  underwriting-api  → Redis queue → underwriting-agent :8001
  underwriting-agent → document-ingestion :8002  (hybrid search)
  underwriting-agent → mock-services :8003        (external API calls)
  All pods           → RDS :5432                  (isolated subnet, SG-gated)
  All pods           → ElastiCache :6379           (isolated subnet, SG-gated)
```

### VPC subnet design

```
VPC 10.0.0.0/16
├─ Public  (10.0.0.0/20, 10.0.16.0/20, 10.0.32.0/20)   ← ALB managed by AWS
├─ Private (10.0.48.0/20, 10.0.64.0/20, 10.0.80.0/20)  ← EKS nodes + pods
└─ Isolated (10.0.96.0/20, ...)                          ← RDS + Redis (no default route)
```

The isolated tier is the key security control: RDS and Redis cannot initiate outbound connections
and cannot be reached from the internet even if a security group is misconfigured. There is no
internet gateway route in the isolated route table — the route table has no default route entry at all.

### IRSA role binding

| Service Account | Namespace | IAM Permissions |
|----------------|-----------|-----------------|
| `underwriting-api` | underwriting | `secretsmanager:GetSecretValue` (own prefix + DB), `kms:Decrypt` |
| `underwriting-agent` | underwriting | `secretsmanager:GetSecretValue`, `s3:GetObject` (documents), `kms:Decrypt` |
| `document-ingestion` | underwriting | `secretsmanager:GetSecretValue`, `s3:GetObject+PutObject`, `kms:Decrypt` |
| `external-secrets` | external-secrets | `secretsmanager:GetSecretValue+DescribeSecret+ListSecrets` (env prefix) |
| `aws-load-balancer-controller` | kube-system | ELB + EC2 managed policy |

Trust policy on every IRSA role requires **exact match** on both `sub` (SA name + namespace)
and `aud` (`sts.amazonaws.com`). A pod in a different namespace cannot assume another service's role
even if it runs under the same service account name.

### Secrets rotation chain (zero-touch)

```
1. Secrets Manager Lambda rotation function fires (30-day schedule)
   └─ Rotates DB password, stores new version in Secrets Manager

2. External Secrets Operator polls (every 1 hour)
   └─ Detects new SecretVersionId → updates K8s Secret object

3. stakater/Reloader watches K8s Secrets
   └─ Detects Secret change → triggers rolling restart of annotated Deployments
      Annotation: secret.reloader.stakater.com/reload: "<release>-secrets"

4. New pods start, read new credential from updated K8s Secret
   └─ SQLAlchemy pool_pre_ping=True validates connections before use
      pool_recycle=3600 recycles stale connections within 1 hour
```

### Helm chart structure

All charts share the same template pattern:

```
Chart.yaml          ← metadata, appVersion
values.yaml         ← environment-agnostic defaults (override with --set in CI)
templates/
  serviceaccount.yaml    ← IRSA annotation: eks.amazonaws.com/role-arn
  configmap.yaml         ← non-sensitive env vars
  externalsecret.yaml    ← ExternalSecret CRD (sensitive vars from Secrets Manager)
  deployment.yaml        ← RollingUpdate, topology spread, readOnlyRootFilesystem
  service.yaml           ← ClusterIP
  hpa.yaml               ← CPU-based autoscaling with asymmetric scale-up/down
  ingress.yaml           ← (underwriting-api only) ALB annotations
```

### CI/CD environment promotion strategy

```
Developer push
    │
    ├─ PR opened → app-ci.yml (lint + test + build verify)
    │            → infra-plan-aws.yml (terraform plan as PR comment)
    │
    └─ Merge to main
         ├─ app-deploy-aws.yml → staging (auto)
         │   └─ post-deploy LangSmith evals (blocks promotion if accuracy < 90%)
         └─ infra-apply-aws.yml → dev + staging (auto)

Tag v1.2.3
    └─ app-deploy-aws.yml → prod (requires GitHub Environment approval)
       infra-apply-aws.yml → prod (requires GitHub Environment approval)
```

**Why OIDC over static credentials:**
GitHub OIDC federation eliminates the credential rotation problem entirely. The IAM role's
trust policy is scoped to `repo:org/repo:ref:refs/heads/main` — a PR from a fork or a
feature branch cannot assume the deploy role. Each token is valid for the duration of one
workflow run and cannot be reused.

---

## How to explain this system in a 5-minute technical interview

**First 60 seconds — what it does and why it matters:**
> "It's a production-grade AI system that automates life insurance underwriting. An underwriter submits an application through a FastAPI gateway. A LangGraph agent retrieves relevant policy guidelines from a pgvector store, scores composite risk using five external data sources — MIB coded history, Rx Check prescription data, health profile, financial review for STOLI risk, and OFAC sanctions screening — validates rules-engine eligibility, and uses GPT-4o to synthesize a structured recommendation with citation-backed reasoning including underwriting class assignment, table rating, and flat extra. The API is async — 202 on submit, the client polls for results. The whole thing is measurable: there's a 50-case golden eval dataset with a CI gate that blocks merges if decision accuracy drops below 90%."

**Next 90 seconds — why LangGraph, not an autonomous agent:**
> "Insurance underwriting has a legally mandated decision sequence — you cannot skip OFAC sanctions screening, you cannot issue a recommendation before rule validation. An autonomous ReAct agent that decides its own tool order would be a compliance violation, not just a design smell. LangGraph compiles the workflow into an explicit directed graph: typed state, named nodes, declared failure transitions. The sequence is enforced in code, not in a prompt. Every state transition is logged, every failure is classified into a named category like 'external_api_unavailable' or 'ofac_hit', and the full audit trail is persisted to PostgreSQL. That's what regulators need to see."

**Next 60 seconds — RAG and the citation problem:**
> "Policy guidelines are chunked at 400 tokens, embedded with OpenAI text-embedding-3-small, and stored in pgvector alongside the application data — same database, same transaction boundary, which matters for citation consistency. At query time we run hybrid search: semantic ANN and PostgreSQL full-text search in parallel, fused with Reciprocal Rank Fusion. The key architectural decision is that the LLM outputs chunk IDs, not citation strings. The output_formatter node resolves those IDs to full citations — document name, section heading, effective date, page number. The LLM physically cannot hallucinate a citation that isn't in the retrieved chunks."

**Next 60 seconds — how we know it works:**
> "Unit tests verify code paths. They can't tell you whether the agent makes correct underwriting decisions. We have a 50-case golden dataset — 40% approve, 30% decline, 30% refer — spanning all six life insurance lines (term_life, whole_life, ul, iul, gul, vul), three nicotine tiers, and edge-case scenarios including OFAC terminal failures, STOLI risk declines, table rating referrals, blocker rule combinations, and retrieval degradation. Eight evaluators score each run independently. The CI gate blocks merges on five of them. There's also a fake mode: a deterministic mock runner that routes cases by applicant_id prefix, so the entire eval suite runs in under a second with zero real infrastructure — no database, no LLM, no external APIs."

**Final 60 seconds — production observability:**
> "In production, every workflow run emits structured JSON logs with run_id, application_id, and node bound in the structlog context — so filtering all logs for a specific run is a single Loki query. Every service exposes a /metrics endpoint scraped by Prometheus. The key design decision was keeping operational metrics in Prometheus and AI quality metrics in LangSmith — different problems, different tools. Prometheus fires a PagerDuty alert when failure rate exceeds 10% or P95 latency exceeds 45 seconds — those are infrastructure problems an SRE can fix. LangSmith fires a Slack alert when the human override rate exceeds 20% per day — that's a model quality problem the ML team needs to investigate with trace inspection. Separating the alert channels prevents SREs from being paged for model drift they can't fix, and prevents ML engineers from being paged for OFAC API outages they don't own."

**Final 90 seconds — production readiness:**
> "The services are stateless, containerized, and designed for EKS deployment. Authentication is OIDC/JWT via Okta with RS256 signature verification; RBAC is enforced as FastAPI Depends per route, not middleware, so each endpoint has independent role requirements. Secrets live in AWS Secrets Manager with automated rotation via External Secrets Operator and stakater/Reloader — pods restart automatically when credentials rotate. Every service emits structured JSON logs with a shared schema — trace_id, run_id, application_id propagated end-to-end — so a single Loki query can trace one application from API ingress through the async workflow to the final assessment. Prometheus metrics use consistent underwriting_ prefixes and label values that match the service names in Kubernetes. LangSmith gets the full workflow trace for every production run. The reliability model is: retry where retryable, degrade where degradation is safe, halt where the failure is a compliance issue — OFAC screening failure is always terminal, retrieval failure forces human review but never blocks the workflow."

**Infrastructure — 60 seconds:**
> "The Terraform state uses a separate S3 key per environment — dev, staging, prod each have their own IAM permissions and their own DynamoDB lock. We explicitly avoid Terraform workspaces because they share a backend config, which means the CI role that can plan dev can also plan prod. With separate keys, the prod-apply role only has access to the prod/ prefix — structural enforcement, not just policy. Every pod authenticates to AWS via IRSA, not an EC2 instance profile. The IRSA trust policy requires an exact match on the service account name and namespace, so a compromised pod cannot impersonate a higher-privileged service. Secret rotation is fully automated: Secrets Manager rotates the credential, External Secrets Operator syncs it to a K8s Secret within one hour, and stakater/Reloader triggers a rolling restart. Zero human steps in the rotation chain. CI uses OIDC federation — no static AWS keys anywhere in GitHub Secrets, no rotation ceremony, no credential leak surface."

---

## 15. Architecture Risks and Production Hardening

### Hardening Pass — Bugs Fixed

| File | Bug | Fix Applied |
|------|-----|-------------|
| `helm/charts/underwriting-api/values.yaml` | Ingress path was `/api` (Prefix); all `/v1/*` requests returned 404 — no FastAPI routes match `/api/` | Changed to `/v1` |
| `DESIGN.md` § State Structure | `WorkflowState` diagram showed legacy field names (`credit_score`, `claims_history`, `blocker_triggered`) not present in the real `UnderwritingState` TypedDict | Updated to match `shared/src/underwriting_shared/state.py` |
| `services/underwriting-api/src/underwriting_api/db/operations.py` | asyncpg requires `datetime.date` objects for DATE columns; passing ISO strings (`'1990-03-15'`) raised `'str' object has no attribute 'toordinal'` | Added `_date.fromisoformat()` conversion for `applicant_dob` and `effective_date` parameters |
| `services/underwriting-api/migrations/versions/0003_user_id_columns_to_text.py` | `submitted_by`, `reviewer_id`, and `audit_events.user_id` were `UUID REFERENCES users(id)`; local dev passes plain strings (`"test-underwriter"`), Okta sub claims are not UUIDs in production | Migration 0003 (`down_revision = "0002"`, after `0002_ingestion_events.py`) converts all three columns to `TEXT`, dropping the FK constraint |

### Known Operational Gaps (Require Bootstrap Before Go-Live)

| Gap | Required Action |
|-----|----------------|
| `ClusterSecretStore` not in Helm charts | Install ESO operator chart with IRSA annotation before running `helm upgrade` on app charts |
| No Kubernetes NetworkPolicy | Add NetworkPolicy: allow `agent → postgres/redis`, `api → redis`, `ingestion → postgres`; deny all other intra-namespace traffic |
| No WAF rules on ALB | Attach `AWSManagedRulesCommonRuleSet` + rate-limit rule to the ALB's WAF WebACL |
| Agent HPA uses CPU not queue depth | Deploy KEDA `ScaledObject` targeting Redis `underwriting:task_queue` depth; remove CPU HPA |
| `image_tag: "latest"` in prod.tfvars | Replace with commit SHA; the deploy pipeline already passes `--set image.tag=${{ github.sha }}` |
| No database migration init container | Add init container to `underwriting-api` Deployment that runs `alembic upgrade head` before app starts |

### Top 5 Production Risks

| Risk | Mitigation |
|------|-----------|
| **Redis task queue is single-point of failure** — crash loses in-flight work | Migrate to SQS (at-least-once delivery, DLQ, multi-AZ managed service) |
| **Human-review checkpoint lost if Redis down** — application stuck in `pending_human_review` | Reconciliation job: scan for stale `pending_human_review` status > 24h, re-create checkpoint from PostgreSQL `assessments` JSONB |
| **OpenAI rate limit cascades into queue buildup** — HPA adds workers that hit the same rate limit wall | Circuit breaker in synthesizer node: pause new submissions for 60s after 3 consecutive 429s |
| **HNSW index rebuild required at 5M+ chunks** — requires downtime or replica swap | Practice `CREATE INDEX CONCURRENTLY` on a read replica at 2M chunks as a rehearsal |
| **No NetworkPolicy** — compromised pod can reach RDS directly | Add Kubernetes NetworkPolicy (see above); treat as day-1 go-live requirement |
