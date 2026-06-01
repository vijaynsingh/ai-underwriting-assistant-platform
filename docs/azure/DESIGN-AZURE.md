# DESIGN-AZURE.md — AI Underwriting Assistant Platform — System Design (Azure Track)

> This document covers the Azure deployment track. Sections 1–13 (application design, LangGraph
> workflow, RAG, API, reliability, evaluation, security, observability, local dev, tradeoffs)
> are cloud-agnostic and identical to DESIGN-AWS.md. Section 14 (infrastructure) and Section 15
> (risks) are Azure-specific. See INFRASTRUCTURE-AZURE.md for the detailed Azure architecture.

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

### High-level diagram (Azure)

```
┌─────────────────────────────────────────────────────────────────────────┐
│  External                                                               │
│  ┌────────┐    HTTPS      ┌─────────────────┐                          │
│  │ Client │ ─────────────▶│ App Gateway     │  (Azure Application Gateway)
│  └────────┘               └──────┬──────────┘  (WAF, TLS, public IP)  │
│                                  │ /v1/*                               │
│                           ┌──────▼──────┐                              │
│                           │   Ingress   │  (K8s Ingress + AGIC)       │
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
                           │         │  output_formatter                │
                           │         └─────────┬───────────────────────┘
                           │                   │ DB write (assessment)
                           └───────────────────┘
                                       ▲
                    ┌──────────────────┘
                    │      document-ingestion      │  port 8002
                    │  (Blob → chunk → embed → DB) │
                    └──────────────────────────────┘
```

### Request flow

1. **Client → App Gateway → Ingress → underwriting-api**: `POST /v1/applications` authenticated via Okta JWT (RS256). RBAC enforced per endpoint (`underwriter` or `senior_underwriter` to submit). TLS terminates at the Application Gateway; WAF (Web Application Firewall) is in Prevention mode.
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
FastAPI service (port 8002) that processes policy documents from Azure Blob Storage. Triggered by Azure Event Grid → Service Bus. Downloads, parses (PDF/DOCX/TXT), chunks at 400 tokens, embeds via OpenAI, upserts to pgvector. Runs as a background job — decoupled from the underwriting workflow.

### shared layer
`underwriting-shared` Python package. Contains Pydantic models (`ApplicantProfile`, `CoverageRequest`, `AssessmentResult`) shared across all services. Defines the canonical data contract. Any change here affects all services simultaneously — update shared, then update consumers.

### PostgreSQL + pgvector
Single database instance with two logical concerns:
- **Application data**: `applications`, `assessments`, `runs`, `ingestion_events` tables
- **Vector store**: `policy_documents`, `policy_chunks` tables with HNSW index (cosine similarity) and GIN index (full-text search)

pgvector keeps retrieval and application data in the same transaction boundary — important for atomic operations during workflow execution. Azure Database for PostgreSQL Flexible Server supports the `pgvector` extension natively from PostgreSQL 15+.

### Redis queue
List-based task queue (LPUSH/BRPOP). Azure Cache for Redis Standard tier provides 99.9% SLA and replication. Does not provide guaranteed exactly-once delivery — idempotent DB upserts handle duplicate processing.

### mock-services
Single FastAPI service (port 8003) providing deterministic stubs for MIB, Rx Check, Health Profile, Financial Review, Life History, and OFAC. Routing is prefix-based on `applicant_id` — identical behavior to the AWS track.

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
    retrieved_chunks: list[dict]
    policy_context_summary: str

    # ── Risk scoring ──────────────────────────────────────────────────────────
    risk_scores: list[dict]
    composite_risk_score: float
    risk_flags: list[str]

    # ── Rule validation ───────────────────────────────────────────────────────
    rule_results: list[dict]
    blocker_rules_failed: bool
    warning_count: int

    # ── LLM synthesis ─────────────────────────────────────────────────────────
    synthesis_prompt_tokens: int
    recommendation: str               # "approve" | "decline" | "refer"
    confidence_score: float
    reasoning_narrative: str
    cited_chunk_ids: list[str]
    underwriting_class: Optional[str]       # preferred_plus | preferred | standard_plus | standard | substandard | decline
    table_rating: Optional[str]             # A–P for substandard cases
    flat_extra_per_thousand: Optional[float]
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
    audit_trail: Annotated[list[dict], operator.add]
```

### Node-by-node explanation

Nine nodes. Topology (identical to AWS track):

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
           │                                                              ▼
           ▼                                                     error_handler → END
  human_review_router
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

**intake_validator**: Validates Pydantic schema, checks LOB is supported, runs OFAC screening. OFAC hit = terminal.

**document_retriever**: Hybrid search against `policy_chunks` filtered by LOB. Returns top-8 chunks via RRF. Degradation on DB unavailability forces human review.

**risk_scorer**: Calls MIB, Rx Check, health profile, financial review, and life history in parallel. OFAC tool failure is terminal; others proceed with partial data.

**rule_validator**: Evaluates eligibility rules, exclusion triggers, mandatory endorsements. Sets `blocker_rules_failed = True` on blocker severity failures.

**synthesizer**: Calls GPT-4o. Produces `recommendation`, `confidence_score`, `reasoning_narrative`, and `cited_chunk_ids`. Fallback to rule-based logic when API key absent or quota exceeded.

**human_review_router**: Pure routing node — evaluates five conditions and sets `human_review_required`. Routes to `human_review_wait` if any condition is true, otherwise to `output_formatter`. Conditions: `retrieval_degraded`, `composite_risk_score ≥ threshold`, `confidence_score < threshold`, `blocker_rules_failed`, `recommendation = "refer"`.

**human_review_wait**: Writes a partial assessment row to PostgreSQL with `status = "pending_human_review"` so the case is immediately visible via `GET /v1/applications/{id}/assessment`. Graph then terminates. Reviewer decisions arrive out-of-band via `POST /v1/applications/{id}/review` — the graph is not re-entered.

**output_formatter**: Runs only when `human_review_required = False`. Resolves `cited_chunk_ids` to full citation strings from `policy_chunks`. Writes the final completed assessment row to PostgreSQL.

**error_handler**: Classifies exceptions into named categories. Persists partial state for audit. Maximum iteration guard (`MAX_WORKFLOW_ITERATIONS = 3`) prevents runaway retries.

---

## 5. RAG System Design

### Chunking
`RecursiveCharacterTextSplitter` with insurance-document-aware separators: `["\n## ", "\n### ", "\n\n", "\n", ". ", " "]`. Chunk size: 400 tokens (tiktoken cl100k_base). Overlap: 50 tokens. Minimum: 50 tokens (fragments discarded).

### Embedding
OpenAI `text-embedding-3-small`, 1536 dimensions. Same vendor as LLM synthesis (GPT-4o) — single DPA, single API key. Stored in pgvector HNSW index (`m=16, ef_construction=64`, cosine ops).

### Hybrid search (identical to AWS track)

Two parallel legs:
1. **Semantic**: pgvector cosine ANN — top-20 candidates
2. **Keyword**: PostgreSQL `tsvector` full-text search — top-20 candidates

Fused with RRF (k=60). Final top-8 chunks passed to the LLM.

Pre-filter always applied: `line_of_business = :lob AND is_active = TRUE` before ANN. Non-negotiable — prevents cross-LOB chunk contamination.

### Citation format
```
[{document_name}, §{section_heading}, effective {effective_date}, p.{page_number}]
```
LLM outputs chunk IDs. `output_formatter` resolves them. The LLM cannot hallucinate a citation that isn't in the retrieved set.

---

## 6. API Design

Identical to the AWS track. See DESIGN-AWS.md Section 6 for the full endpoint table, async 202+polling pattern, RBAC model, and correlation ID strategy.

One Azure-specific note: the `X-Trace-ID` header is populated at the Application Gateway and propagated through the request. On AWS, this originates at the ALB.

---

## 7. Reliability Design

Retry matrix, fallback strategies, error classification, and human-in-the-loop design are identical to the AWS track. See DESIGN-AWS.md Section 7.

---

## 8. Evaluation Strategy

Identical to the AWS track. The eval harness, golden dataset, mock runner, eight evaluators, and CI thresholds are cloud-agnostic. See DESIGN-AWS.md Section 8 for the full detail.

The `app-ci.yml` pipeline (shared) runs fake-mode evals. The `app-deploy-azure.yml` pipeline runs full-mode evals post-deploy to staging against a test Azure PostgreSQL Flexible Server instance.

---

## 9. Security Design

### Authentication (OIDC/JWT)
Identical to the AWS track — Okta RS256, JWKS validation, `X-Dev-User` local bypass. See DESIGN-AWS.md Section 9.

### RBAC
Identical to the AWS track — four roles, FastAPI `Depends` per route.

### Secrets handling
In Azure production:
- **Azure Key Vault** stores DB credentials, API keys (combines Secrets Manager + KMS into one service)
- **External Secrets Operator** syncs secrets to Kubernetes Secret objects (same operator, `azure` provider instead of `aws`)
- **stakater/Reloader** triggers rolling restarts when secrets rotate (identical to AWS track)
- **AKS Workload Identity** scopes each pod's Azure permissions to only what it needs (replaces IRSA)

Local development uses `.env` (gitignored) — identical to AWS track.

### Audit logging
Identical to the AWS track — full `audit_trail` JSONB array, 7-year retention, sensitive field masking before LangSmith.

---

## 10. Observability

Identical to the AWS track — same Prometheus metrics, same Grafana dashboard, same JSON log schema, same LangSmith tracing. See DESIGN-AWS.md Section 10.

Azure-specific additions:
- **Azure Monitor Container Insights**: AKS node-level metrics shipped to Log Analytics Workspace
- **Log Analytics**: Receives structured JSON logs via Fluent Bit DaemonSet (equivalent to CloudWatch Logs Insights)
- **Azure Monitor Alert Rules**: Service Bus DLQ depth > 0, AKS node CPU > 80%, PostgreSQL storage > 80% (complements Prometheus alerts)

---

## 11. Local Development Setup

Identical to the AWS track. `docker compose up` uses PostgreSQL + Redis containers locally — no Azure credentials required for local development. See DESIGN-AWS.md Section 11.

---

## 12. Tradeoffs & Design Decisions

Application-layer decisions (LangGraph vs chains, pgvector vs external vector DB, Redis queue vs message broker, tool clients vs LangChain Tool abstraction) are identical to the AWS track. See DESIGN-AWS.md Section 12.

**Azure-specific tradeoffs:**

| Decision | Choice | Alternative | Why |
|---|---|---|---|
| AKS Workload Identity vs System-Assigned MI | Workload Identity (per-pod) | System-Assigned (per-node) | Pod-level least privilege — a compromised pod cannot access permissions of co-located pods |
| AGIC vs NGINX Ingress | AGIC | NGINX Ingress | AGIC provides native WAF integration via Application Gateway; NGINX requires a separate WAF |
| Azure Key Vault vs separate secrets + KMS | Key Vault (single service) | Secrets Manager + KMS | One service, one DPA, one rotation chain — simplification for regulated environments |
| Azure Service Bus vs Azure Queue Storage | Service Bus (Standard) | Queue Storage | Service Bus has dead-letter queue and message lock semantics; Queue Storage has neither |
| PostgreSQL Flexible Server vs Cosmos DB for PostgreSQL | Flexible Server (single node) | Citus (distributed) | Citus adds query routing complexity for HNSW index; single node sufficient at 200K chunks |

---

## 13. Completed Phases and Roadmap

### Phases 1–7 — Complete (application layer)

| Phase | Deliverable |
|---|---|
| 1 | Foundation: docker-compose, shared models, DB schema, mock-services |
| 2 | Document ingestion pipeline + pgvector hybrid search |
| 3 | LangGraph agent workflow (all 9 nodes: 6 main + human_review_router + human_review_wait + error_handler) |
| 4 | FastAPI API layer: JWT/RBAC auth, async dispatch, correlation IDs |
| 5 | LangSmith eval harness: 50-case golden dataset, 8 evaluators, CI gate |
| 6 | Prometheus metrics registry, Grafana dashboard (18 panels), 8 alert rules |
| 7-AWS | Terraform AWS (network/eks/security/data), Helm charts, GitHub Actions AWS pipelines |

### Phase 7-Azure — Infrastructure (AKS, App Gateway, Terraform Azure)

| Deliverable | Location | Key design choice |
|---|---|---|
| Terraform modules | `infra/terraform-azure/modules/` | Separate state file per env; modules: network, aks, security, data |
| VNet design | `modules/network/` | 3-tier subnets (public/aks-nodes/data); NAT Gateway for outbound internet |
| AKS cluster | `modules/aks/` | Two node pools (system, application); OIDC issuer for Workload Identity |
| Managed Identities | `modules/security/` | Pod-level identity (not node); Federated Identity Credentials per ServiceAccount |
| Data layer | `modules/data/` | PostgreSQL Flexible Server 16 + pgvector; Azure Cache for Redis Standard; Blob Storage; ACR Premium; Service Bus Standard |
| Helm charts | `helm/charts/` + `helm/values/azure-*.yaml` | Same templates as AWS; only values files differ |
| Secrets rotation | ESO (azure provider) + Reloader | Key Vault → ESO → K8s Secret → Reloader restart |
| App Gateway Ingress | `underwriting-api` chart + AGIC | AGIC (not NGINX); WAF_v2 SKU; TLS via cert-manager + Let's Encrypt |
| CI pipeline | `.github/workflows/app-ci.yml` | Shared with AWS track; cloud-agnostic lint → test → build |
| CD pipeline | `.github/workflows/app-deploy-azure.yml` | ACR push → AKS Helm deploy → LangSmith eval gate → rollback |
| Infra pipeline | `infra-plan-azure.yml` + `infra-apply-azure.yml` | Plan as PR comment; apply on merge; manual approval for prod |

---

## 14. Infrastructure Architecture (Azure)

### Traffic flow

```
Internet
    │
    ▼
Azure Application Gateway (public IP, TLS/WAF, WAF_v2 SKU)
    │
    ▼
Kubernetes Ingress (ingressClassName: azure/application-gateway)
    │
    ├─ path /v1     ──→  underwriting-api Service :8000  → Pod × 2–10 (HPA)
    │
    ├─ path /health ──→  underwriting-api Service :8000  (AGIC health probe target)
    │
    └─ path /ready  ──→  underwriting-api Service :8000  (readiness probe)

Internal (ClusterIP — not reachable from internet):
  underwriting-api  → Azure Cache for Redis → underwriting-agent :8001
  underwriting-agent → document-ingestion :8002  (hybrid search)
  underwriting-agent → mock-services :8003        (external API calls)
  All pods           → PostgreSQL Flexible :5432  (data subnet, NSG-gated)
  All pods           → Azure Cache for Redis :6380 (data subnet, TLS required)
```

### VNet subnet design

```
VNet 10.0.0.0/16
├─ public         (10.0.1.0/24)   ← Application Gateway (requires public subnet)
├─ aks-nodes      (10.0.2.0/24)   ← AKS node VMs + pods (private, NAT Gateway for egress)
└─ data           (10.0.3.0/24)   ← PostgreSQL Flexible + Redis (no default route — isolated)
```

The data subnet has no internet route — NSG denies all inbound traffic not originating from the aks-nodes subnet. PostgreSQL and Redis cannot be reached from the public internet regardless of misconfiguration.

### AKS Workload Identity binding

| ServiceAccount | Namespace | Managed Identity Permissions |
|---|---|---|
| `underwriting-api` | underwriting | Key Vault: `secrets/get` (own prefix) |
| `underwriting-agent` | underwriting | Key Vault: `secrets/get`; Blob Storage: `read` (documents container) |
| `document-ingestion` | underwriting | Key Vault: `secrets/get`; Blob Storage: `read+write` (documents + audit) |
| `external-secrets-operator` | external-secrets | Key Vault: `secrets/get + list` (environment prefix) |
| `agic` | kube-system | Application Gateway Contributor role (scoped to gateway resource) |

Federated Identity Credentials link each Managed Identity to an exact ServiceAccount (namespace + name match). A pod in a different namespace cannot assume another service's identity.

### Secrets rotation chain (zero-touch)

```
1. Azure Key Vault rotates secret (Event Grid trigger or manual)

2. External Secrets Operator polls Key Vault (every 60 seconds)
   └─ Detects new SecretVersion → updates K8s Secret object

3. stakater/Reloader watches K8s Secrets
   └─ Detects Secret change → triggers rolling restart of annotated Deployments
      Annotation: secret.reloader.stakater.com/reload: "<release>-secrets"

4. New pods start, read new credential from updated K8s Secret
   └─ SQLAlchemy pool_pre_ping=True validates connections before use
      pool_recycle=3600 recycles stale connections within 1 hour
```

### Helm chart structure (Azure-specific annotations)

```
Chart.yaml
values.yaml                   ← environment-agnostic defaults
templates/
  serviceaccount.yaml         ← Workload Identity annotation: azure.workload.identity/client-id
  configmap.yaml              ← non-sensitive env vars
  externalsecret.yaml         ← ExternalSecret CRD (Key Vault provider)
  deployment.yaml             ← RollingUpdate, topology spread, readOnlyRootFilesystem
  service.yaml                ← ClusterIP
  hpa.yaml                    ← CPU-based autoscaling
  ingress.yaml                ← (underwriting-api only) AGIC annotations
```

### CI/CD environment promotion strategy (Azure)

```
Developer push
    │
    ├─ PR opened → app-ci.yml (lint + test + build verify — shared, cloud-agnostic)
    │            → infra-plan-azure.yml (terraform plan as PR comment)
    │
    └─ Merge to main
         ├─ app-deploy-azure.yml → staging (auto)
         │   └─ post-deploy LangSmith evals (blocks promotion if accuracy < 90%)
         └─ infra-apply-azure.yml → dev + staging (auto)

Tag v1.2.3
    └─ app-deploy-azure.yml → prod (requires GitHub Environment approval)
       infra-apply-azure.yml → prod (requires GitHub Environment approval)
```

**Why OIDC over static credentials (Azure):**
GitHub Actions exchanges an OIDC token for an Azure AD access token via a Federated Identity Credential on a Service Principal. No client secret is stored in GitHub. The trust policy is scoped to `repo:org/repo:environment:staging` — a PR from a fork cannot assume the deploy role.

---

## How to explain this system in a 5-minute technical interview (Azure)

**First 60 seconds — what it does and why it matters:** *(identical to AWS track)*
> "It's a production-grade AI system that automates life insurance underwriting. An underwriter submits an application through a FastAPI gateway. A LangGraph agent retrieves relevant policy guidelines from a pgvector store, scores composite risk using five external data sources — MIB coded history, Rx Check prescription data, health profile, financial review for STOLI risk, and OFAC sanctions screening — validates rules-engine eligibility, and uses GPT-4o to synthesize a structured recommendation with citation-backed reasoning including underwriting class assignment, table rating, and flat extra. The API is async — 202 on submit, the client polls for results. The whole thing is measurable: there's a 50-case golden eval dataset with a CI gate that blocks merges if decision accuracy drops below 90%."

**Next 90 seconds — why LangGraph:** *(identical to AWS track)*
> "Insurance underwriting has a legally mandated decision sequence — you cannot skip OFAC sanctions screening, you cannot issue a recommendation before rule validation. An autonomous ReAct agent that decides its own tool order would be a compliance violation. LangGraph compiles the workflow into an explicit directed graph: typed state, named nodes, declared failure transitions. Every state transition is logged, every failure is classified, and the full audit trail is persisted to PostgreSQL."

**Next 60 seconds — RAG and the citation problem:** *(identical to AWS track)*
> "Policy guidelines are chunked at 400 tokens, embedded with OpenAI text-embedding-3-small, and stored in pgvector alongside the application data. Hybrid search: semantic ANN and PostgreSQL full-text search in parallel, fused with RRF. The LLM outputs chunk IDs, not citation strings. The output_formatter resolves those IDs to full citations. The LLM physically cannot hallucinate a citation that isn't in the retrieved chunks."

**Infrastructure — Azure 60 seconds:**
> "On Azure, the infrastructure is AKS with two node pools — system and application. External traffic enters through Azure Application Gateway with WAF in Prevention mode, routed via AGIC to the API service. Pod identity uses AKS Workload Identity instead of IRSA — each pod's ServiceAccount is federated to a User-Assigned Managed Identity with least-privilege scoping to Key Vault and Blob Storage. Secrets live in Azure Key Vault, synced to Kubernetes Secrets by the External Secrets Operator, with stakater/Reloader triggering rolling restarts on rotation — fully automated, zero human steps. CI uses GitHub OIDC Federated Identity Credentials — no client secrets stored anywhere. The same Helm charts deploy to both AWS and Azure; only the values files change."

---

## 15. Architecture Risks and Production Hardening (Azure)

### Hardening Pass — Bugs Fixed

| File | Bug | Fix Applied |
|---|---|---|
| `helm/charts/underwriting-api/values.yaml` | Ingress path was `/api` (Prefix); all `/v1/*` requests returned 404 | Changed to `/v1` |
| `services/underwriting-api/src/underwriting_api/db/operations.py` | asyncpg requires `datetime.date` for DATE columns; ISO strings raised `'str' object has no attribute 'toordinal'` | Added `_date.fromisoformat()` conversion |
| `services/underwriting-api/migrations/versions/0003_user_id_columns_to_text.py` | `submitted_by`, `reviewer_id`, `audit_events.user_id` were `UUID REFERENCES users(id)`; dev passes plain strings | Migration 0003 (`down_revision = "0002"`, after `0002_ingestion_events.py`) converts to `TEXT` |

### Known Operational Gaps (Azure — Require Bootstrap Before Go-Live)

| Gap | Required Action |
|---|---|
| `ClusterSecretStore` not in Helm charts | Install ESO operator chart with Workload Identity annotation before running `helm upgrade` on app charts |
| Application Gateway SKU must be WAF_v2 | Ensure `sku.name = WAF_v2` and `sku.tier = WAF_v2` in Terraform `modules/aks/` App Gateway resource; Standard_v2 silently disables WAF |
| AGIC requires App Gateway pre-provisioned | Add explicit `depends_on` in Terraform between `modules/aks` and `modules/network` to ensure App Gateway exists before AKS add-on activates |
| No Kubernetes NetworkPolicy | Add NetworkPolicy: allow `agent → postgres/redis`, `api → redis`, `ingestion → postgres`; deny all other intra-namespace traffic |
| Agent HPA uses CPU not queue depth | Deploy KEDA `ScaledObject` targeting Redis `underwriting:task_queue` depth; remove CPU HPA |
| Redis TLS port | Azure Cache for Redis requires `rediss://` (port 6380) not `redis://` (port 6379); ensure `REDIS_URL` uses the correct scheme |

### Top 5 Production Risks (Azure)

| Risk | Mitigation |
|---|---|
| **Azure Cache for Redis is single-point of failure** — crash loses in-flight work | Migrate to Azure Service Bus (at-least-once delivery, DLQ, multi-AZ managed service); task payload schema is identical |
| **Human-review checkpoint lost if Redis down** | Reconciliation job: scan for stale `pending_human_review` status > 24h, re-create checkpoint from PostgreSQL `assessments` JSONB |
| **OpenAI rate limit cascades into queue buildup** | Circuit breaker in synthesizer node: pause new submissions for 60s after 3 consecutive 429s |
| **HNSW index rebuild required at 5M+ chunks** | Practice `CREATE INDEX CONCURRENTLY` on a read replica at 2M chunks as a rehearsal |
| **Federated Identity Credential subject mismatch** | Test Workload Identity binding in dev before staging; a wrong namespace or ServiceAccount name produces silent `Forbidden` at pod startup — add an init container that validates credential acquisition |
