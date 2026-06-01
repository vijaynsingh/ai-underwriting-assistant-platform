# AI Underwriting Assistant Platform

Production-grade AI decision-support platform for life insurance underwriting.
Combines LangGraph deterministic orchestration, hybrid RAG retrieval, human-in-the-loop
review, evaluation-driven CI gates, and dual-cloud deployment on AWS EKS and Azure AKS.

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-Orchestration-FF6B35)
![LangSmith](https://img.shields.io/badge/LangSmith-Evaluation-2CA5E0)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688?logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL_+_pgvector-16-4169E1?logo=postgresql&logoColor=white)
![Redis](https://img.shields.io/badge/Redis-7-DC382D?logo=redis&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)
![Kubernetes](https://img.shields.io/badge/Kubernetes-EKS_%7C_AKS-326CE5?logo=kubernetes&logoColor=white)

[![Architecture Overview](docs/screenshots/01-architecture-overview.png)](docs/screenshots/01-architecture-overview.png)

---

## Why This Project Exists

Enterprise AI deployments in regulated industries fail in predictable ways: agents that produce
outputs nobody can audit, RAG pipelines that hallucinate citations, LLM workflows that degrade
silently with no quality signal, and "production" systems that amount to a single Python script
behind a FastAPI endpoint.

This platform addresses each of those failure modes directly. It demonstrates how to take an AI
agent from prototype to production in a regulated environment — with verifiable correctness,
explainable outputs, human oversight, evaluation-driven CI gates, and real deployment
infrastructure across two cloud providers.

The domain is life insurance underwriting. The architecture patterns — deterministic workflow
orchestration, hybrid RAG retrieval, citation integrity, evaluation as a deployment gate, and
HITL review — apply to any domain where AI-assisted decisions must be auditable and defensible.

---

## What This Is

A production-oriented reference implementation of an AI underwriting assistant for life
insurance. An underwriter submits an application. The platform:

1. Screens the applicant against OFAC sanctions (terminal if matched)
2. Retrieves relevant policy guidelines using hybrid vector + full-text search
3. Scores mortality risk using five parallel tool calls: MIB history, Rx Check, OFAC secondary screen, financial review, and prior life coverage history
4. Validates deterministic underwriting rules against the risk scores
5. Uses GPT-4o to synthesize a recommendation (approve / refer / decline) with citation-backed reasoning and an underwriting class assignment
6. Routes low-confidence or high-risk cases to a licensed underwriter for final review

**This is a decision-support tool, not an autonomous decision engine.** The licensed
underwriter makes the final call. The platform provides structured evidence, not a binding
decision.

---

## Platform Capabilities

| Capability | Description |
|---|---|
| **Deterministic AI orchestration** | 9-node LangGraph `StateGraph` with typed state, explicit transitions, per-node retry matrix, and a MAX_ITERATIONS guard to prevent runaway loops |
| **Hybrid RAG retrieval** | pgvector cosine-similarity ANN + PostgreSQL full-text search, fused with Reciprocal Rank Fusion — pre-filtered by line of business before the ANN search |
| **Citation integrity** | The LLM outputs chunk IDs only. The `output_formatter` node resolves them to `[document, §section, effective_date, page]`. The LLM has no mechanism to hallucinate a citation string. |
| **Human-in-the-loop review** | Low-confidence or high-risk assessments write a `pending_human_review` row to PostgreSQL and surface in the reviewer queue. Reviewer decisions are accepted via a separate API endpoint, independent of the LangGraph graph. |
| **Evaluation-driven CI** | 50-case golden dataset, 8 evaluators, 5 blocking CI thresholds. Merges blocked if recommendation accuracy drops below 90% or faithfulness drops below 80%. |
| **Production observability** | Prometheus metrics on all LangGraph nodes, tool calls, and external APIs. Pre-built Grafana dashboard (18 panels). LangSmith traces every workflow run with full node I/O and token counts. |
| **Multi-cloud deployment** | AWS EKS (IRSA, ALB, Secrets Manager, SQS) and Azure AKS (Workload Identity, AGIC, Key Vault, Service Bus). Terraform modules and Helm charts for both. |
| **Operations dashboard** | Browser-based UI: KPI cards, recommendation-split donut chart, per-LOB breakdown, filterable and sortable cases table, auto-refresh every 30 seconds. |

---

## Screenshots

**Underwriting workflow in progress** — real-time execution view of all 9 LangGraph nodes with
inferred status, confidence score, and composite risk:

[![Workflow Progress](docs/screenshots/02-workflow-progress.png)](docs/screenshots/02-workflow-progress.png)

**Human review interface** — elevated-risk cases surface to a licensed underwriter with full
reasoning narrative, risk flags, and confidence score before any recommendation is finalized:

[![Human Review Required](docs/screenshots/03-human-review-required.png)](docs/screenshots/03-human-review-required.png)

**Operations dashboard** — KPI cards, recommendation-split donut chart, per-LOB stacked bar
chart, and a filterable cases table with row-click navigation to individual assessments:

[![Operations Dashboard](docs/screenshots/04-operations-dashboard.png)](docs/screenshots/04-operations-dashboard.png)

Full screenshot gallery — assessment results, API payloads, Prometheus targets, alert rules,
and local Docker environment: [docs/screenshots/](docs/screenshots/README.md)

---

## Architecture

### LangGraph Workflow

The underwriting workflow is a deterministic `StateGraph`. Each node has a single responsibility,
explicit retry limits with categorized failure modes, and defined terminal and degradation paths.
The LLM is used exclusively for synthesis — not for rule evaluation, OFAC screening, or risk
scoring. Deterministic nodes produce reproducible, auditable results independent of the LLM.

```mermaid
flowchart TD
    START([Application Submitted]) --> IV[intake_validator]
    IV -->|schema valid, no OFAC hit| DR[document_retriever]
    IV -->|invalid schema or OFAC match| EH[error_handler]
    DR --> RS[risk_scorer]
    RS -. "parallel tool calls:\nMIB · Rx Check · OFAC · Financial Review · Life History" .-> RS
    RS --> RV[rule_validator]
    RV --> SY["synthesizer\n— GPT-4o —"]
    SY --> HRR[human_review_router]
    HRR -->|"confidence ≥ 0.72\nand risk score < 85"| OF[output_formatter]
    HRR -->|"confidence < 0.72\nor risk score ≥ 85\nor retrieval_degraded"| HRW[human_review_wait]
    OF --> DONE_A([Assessment Complete])
    HRW --> DONE_B([Pending Human Review\nDB row written])
    EH --> DONE_C([Terminal Failure\npartial results persisted])
```

#### Key design decisions

| Decision | Choice | Reason |
|---|---|---|
| Orchestration | LangGraph `StateGraph` | Mandated decision sequence enforced in code; typed state prevents silent field drift; interrupt/resume available for Phase 4 HITL upgrade |
| Vector store | pgvector in PostgreSQL | Same transaction boundary as application data — ACID joins between cited chunks and assessments; no second vendor or DPA |
| Retrieval | Hybrid semantic + FTS + RRF | Semantic leg finds conceptual matches; FTS leg finds exact policy codes and section references; RRF requires only rank position, robust to incompatible score scales |
| Citation integrity | LLM outputs chunk IDs only | `output_formatter` resolves IDs to full citations by DB join — structurally prevents the LLM from hallucinating a citation string |
| LLM scope | Synthesis only | OFAC screening, risk scoring, and rule validation run as deterministic code; LLM outputs are auditable against the retrieved evidence |
| Human review routing | Confidence and risk thresholds | `confidence < 0.72 OR risk_score ≥ 85 OR retrieval_degraded` forces human review — three independent paths ensure the reviewer gate cannot be bypassed |

### RAG Pipeline

Retrieval runs two parallel legs against the `policy_chunks` table: a pgvector cosine-similarity
ANN search (semantic) and a PostgreSQL `tsvector` / `ts_rank_cd` full-text search (keyword). Both
legs return top-20 results. Outputs are merged with Reciprocal Rank Fusion (k=60) — rank-based
fusion that is robust to the incompatible score scales between cosine distance and `ts_rank_cd`.
Final top-8 chunks (~400 tokens each, ~3,200 tokens of retrieved context) are passed to GPT-4o.

A `line_of_business = :lob AND is_active = TRUE` pre-filter runs before the ANN search on every
query. This is not optional — it prevents term-life policy exclusions from appearing in a
universal-life assessment. Policy documents are chunked with `RecursiveCharacterTextSplitter` at
400 tokens with 50-token overlap, sized for insurance clause density where a coverage exclusion
in §4.3 routinely references a definition from §1.2.

Embeddings: OpenAI `text-embedding-3-small` (1536 dimensions). pgvector HNSW index:
`m=16, ef_construction=64`. Re-ingestion is atomic: new chunks upsert before old chunks are
marked inactive, within a single transaction.

### Observability

All LangGraph nodes, tool calls, and external API calls emit labeled Prometheus metrics under
the `underwriting_` prefix. A pre-built Grafana dashboard (18 panels, auto-provisioned on
`docker compose up`) covers assessment throughput, node latency, LLM token usage, external API
error rates, RAG retrieval latency by search type, and human review queue depth. Eight alert
rules cover OFAC API failure, rules engine failure, latency SLO breaches, and anomalous human
override rates (>20% daily overrides pages the ML team).

LangSmith traces every workflow run with full input/output per node, token counts, and the
exact prompt and structured output at the synthesizer. Sensitive fields (`ssn`, `dob`,
`address`) are masked via a custom callback before traces are sent.

---

## What Makes This Different

Most "production AI" repositories are a single LangChain script or a Jupyter notebook with a
deployment section appended. This platform addresses the full engineering surface of a
production AI system.

**Evaluation-driven development.** A 50-case golden dataset covers all six life insurance lines
of business across approve / decline / refer / OFAC / STOLI / table-rated / retrieval-degraded
scenarios. Eight evaluators run against it on every PR. Merges are blocked if recommendation
accuracy drops below 90%, human review routing drops below 90%, faithfulness drops below 80%,
or structured output validity drops below 100%. AI regressions fail CI the same way code
regressions do — there is no "the tests pass but the AI got worse" failure mode.

**Citation integrity by design.** The synthesizer outputs chunk IDs; it never generates citation
strings. The `output_formatter` node resolves IDs to `[document_name, §section, effective_date,
page]` via a DB join on `policy_chunks`. The LLM has no mechanism to reference a chunk that was
not in the retrieval result and no mechanism to format a citation differently from what the
schema specifies. This is the correct pattern for regulated environments and is non-obvious
from standard LangChain documentation.

**Human oversight is structural, not configurable.** The `human_review_wait` node writes a
`pending_human_review` row to PostgreSQL before the graph terminates. Reviewer decisions are
accepted via `POST /v1/applications/{id}/review`, out of band from the LangGraph graph. The
DB-write contract is load-bearing: referred cases are visible to reviewers through a standard
database read — no LangGraph session state required, no in-memory wait that vanishes on pod
restart.

**Honest production gap documentation.** The platform documents known production gaps (Redis
SPOF, missing NetworkPolicy, no WAF) alongside their mitigation paths. Listing known gaps is
standard pre-launch practice for any production system undergoing engineering review. A platform
that claims to have no gaps is not production-ready; a platform that knows exactly what its
gaps are and why they are deferred is.

**Multi-cloud with architectural depth.** The AWS and Azure tracks are not "change the provider
name" variants. Each makes concrete managed-service decisions: IRSA vs. Workload Identity,
ALB vs. AGIC, Secrets Manager vs. Key Vault, SQS vs. Service Bus — with tradeoffs documented
in the ADRs. The Azure AI Foundry reference architecture track adds a third variant that
replaces the LangGraph / pgvector / LangSmith runtime entirely with Azure Agent Service,
AI Search, Azure SQL Hyperscale, and Azure Monitor.

---

## Quick Start

**Prerequisites:** Docker Desktop 4.x+

An OpenAI API key is required for GPT-4o synthesis at the `synthesizer` node. The full
LangGraph graph runs end-to-end without one using the built-in rule-based fallback
(blocker rule → decline, high risk → refer, else → approve), but the reasoning narrative
will not be LLM-generated.

```bash
# 1. Clone and configure
git clone https://github.com/<org>/ai-underwriting-platform.git
cd ai-underwriting-platform
cp .env.example .env
# Edit .env:
#   OPENAI_API_KEY=sk-...          (required for LLM synthesis)
#   LANGSMITH_API_KEY=ls__...      (optional — set LANGCHAIN_TRACING_V2=true to enable)

# 2. Start the full stack
# First build: 3–5 minutes (image pulls + dependency installs)
# Subsequent starts: fast (layers cached)
docker compose up --build

# 3. Verify all services are healthy
curl http://localhost:8000/health   # underwriting-api
curl http://localhost:8001/health   # underwriting-agent
curl http://localhost:8002/health   # document-ingestion
curl http://localhost:8003/health   # mock-services
```

```bash
# 4. Open the frontend (separate terminal)
cd frontend && python -m http.server 3000
```

```bash
# 5. Submit a sample application
curl -s -X POST http://localhost:8000/v1/applications \
  -H "Content-Type: application/json" \
  -H "X-Dev-User: test-underwriter" \
  -d '{
    "applicant": {
      "applicant_id": "STD-001", "name": "Jane Smith",
      "dob": "1985-03-20", "gender": "female",
      "nicotine_status": "never", "height_inches": 65, "weight_lbs": 135
    },
    "coverage_request": {
      "line_of_business": "term_life", "face_amount": 500000,
      "benefit_period_years": 20, "effective_date": "2024-07-01"
    }
  }' | jq .
# Returns: { "application_id": "...", "run_id": "...", "status": "queued" }

# 6. Poll for the result
curl -s http://localhost:8000/v1/applications/{application_id}/assessment \
  -H "X-Dev-User: test-underwriter" | jq .
```

| Endpoint | URL |
|---|---|
| Submission + assessment view | http://localhost:3000 |
| Operations dashboard | http://localhost:3000/dashboard.html |
| FastAPI interactive docs | http://localhost:8000/docs |
| Grafana (admin / underwriting) | http://localhost:3001 |
| Prometheus | http://localhost:9090 |

**Trigger specific workflow paths** using `applicant_id` prefixes: `OFAC-` (sanctions hit →
terminal), `HIGH-` (elevated risk → human review), `DECLINE-` (hard decline), `TABLE-`
(table-rated referral), `TOBACCO-` (smoker rate class approval).

For cloud deployment, see [docs/aws/DEPLOYMENT-AWS.md](docs/aws/DEPLOYMENT-AWS.md) or
[docs/azure/DEPLOYMENT-AZURE.md](docs/azure/DEPLOYMENT-AZURE.md).

---

## Repository Structure

```
ai-underwriting-platform/
├── services/           # Four microservices: api · agent · document-ingestion · mock-services
├── frontend/           # Single-file HTML clients — no build step required
├── shared/             # Shared Python package: TypedDict state, Pydantic models, metrics, logging
├── evals/              # LangSmith evaluation harness, 50-case golden dataset, 8 evaluators
├── infra/              # Terraform modules (AWS) and Helm charts for both cloud tracks
├── observability/      # Prometheus scrape config, alert rules, Grafana dashboard (auto-provisioned)
├── docs/               # Architecture docs, ADRs, research decisions, cloud guides, screenshots
├── .github/workflows/  # CI (lint · typecheck · unit · integration) and CD (ECR push + Helm upgrade)
├── docker-compose.yml  # Full local stack: all services + PostgreSQL + Redis + Prometheus + Grafana
└── .env.example        # Annotated environment variable catalog (30+ variables with descriptions)
```

---

## Documentation

### Architecture Decision Records

Seven ADRs documenting the reasoning behind key architectural choices — written before
implementation, not as post-hoc rationalization.

| ADR | Decision |
|---|---|
| [ADR-001](docs/adr/ADR-001-AGENT-ORCHESTRATION.md) | LangGraph `StateGraph` over free-form agent loops |
| [ADR-002](docs/adr/ADR-002-RAG-RETRIEVAL.md) | Hybrid semantic + FTS + RRF over pure vector search |
| [ADR-003](docs/adr/ADR-003-HUMAN-REVIEW-WORKFLOW.md) | DB-write HITL pattern over LangGraph interrupt/resume |
| [ADR-004](docs/adr/ADR-004-EVALUATION-GATES.md) | Golden dataset CI gate over test-suite-only quality checks |
| [ADR-005](docs/adr/ADR-005-QUEUE-BASED-PROCESSING.md) | Redis task queue (local) / SQS (production) over synchronous processing |
| [ADR-006](docs/adr/ADR-006-MULTI-CLOUD-REFERENCE-ARCHITECTURE.md) | Parallel cloud deployment tracks over a single-cloud implementation |
| [ADR-007](docs/adr/ADR-007-DASHBOARD-AND-REVIEWER-UI.md) | Single-file HTML dashboard over a React build |

Research log: [docs/research/RESEARCH_DECISIONS.md](docs/research/RESEARCH_DECISIONS.md) —
RAG chunking strategy, embedding model selection, pgvector index configuration, evaluator
design rationale, and alternatives evaluated for each.

### AWS Deployment Track — `docs/aws/`

| Document | Contents |
|---|---|
| [README-AWS.md](docs/aws/README-AWS.md) | AWS deployment quickstart |
| [DESIGN-AWS.md](docs/aws/DESIGN-AWS.md) | System design: LangGraph workflow, RAG, API layer, AWS infrastructure |
| [INFRASTRUCTURE-AWS.md](docs/aws/INFRASTRUCTURE-AWS.md) | VPC, EKS, IRSA, ALB, Secrets Manager, RDS, ElastiCache — with Mermaid diagrams |
| [DEPLOYMENT-AWS.md](docs/aws/DEPLOYMENT-AWS.md) | Step-by-step deploy, test, debug, and validate guide (local + EKS) |
| [CICD-AWS.md](docs/aws/CICD-AWS.md) | GitHub Actions pipelines, eval gate, environment promotion, rollback, security model |

### Azure AKS Deployment Track — `docs/azure/`

| Document | Contents |
|---|---|
| [README-AZURE.md](docs/azure/README-AZURE.md) | Azure deployment quickstart |
| [DESIGN-AZURE.md](docs/azure/DESIGN-AZURE.md) | System design: LangGraph workflow, RAG, API layer, Azure infrastructure |
| [INFRASTRUCTURE-AZURE.md](docs/azure/INFRASTRUCTURE-AZURE.md) | VNet, AKS, Workload Identity, AGIC, Key Vault, Service Bus — with diagrams |
| [DEPLOYMENT-AZURE.md](docs/azure/DEPLOYMENT-AZURE.md) | Step-by-step deploy, test, debug, and validate guide (local + AKS) |
| [CICD-AZURE.md](docs/azure/CICD-AZURE.md) | GitHub Actions pipelines, eval gate, environment promotion, rollback, security model |

### Azure AI Foundry Reference Architecture — `docs/azure-foundry/`

A reference architecture track that replaces the LangGraph / pgvector / Redis / LangSmith
runtime with Azure-native equivalents: Agent Service for orchestration, AI Search for hybrid
retrieval, Azure SQL Hyperscale for the application database, Cosmos DB for the HITL durable
state store, and Azure Monitor + LangSmith for observability. The business logic is identical;
only the managed service layer changes. See [docs/azure-foundry/README.md](docs/azure-foundry/README.md)
for the track overview and the LangGraph-to-Foundry component mapping.

| Document | Contents |
|---|---|
| [AZUREFOUNDRY_PLATFORM_BLUEPRINT.md](docs/azure-foundry/AZUREFOUNDRY_PLATFORM_BLUEPRINT.md) | Platform blueprint: capabilities, data flow, identity model, performance targets |
| [AZUREFOUNDRY_DESIGN.md](docs/azure-foundry/AZUREFOUNDRY_DESIGN.md) | Agent Service orchestration design, Cosmos DB HITL pattern, AI Search hybrid retrieval |
| [AZUREFOUNDRY_INFRASTRUCTURE.md](docs/azure-foundry/AZUREFOUNDRY_INFRASTRUCTURE.md) | AKS, VNet, Managed Identity, AGIC, Key Vault, private endpoints |
| [AZUREFOUNDRY_CICD.md](docs/azure-foundry/AZUREFOUNDRY_CICD.md) | GitHub Actions pipelines, Content Safety gate, prompt versioning strategy |
| [AZUREFOUNDRY_DEPLOYMENT.md](docs/azure-foundry/AZUREFOUNDRY_DEPLOYMENT.md) | Deployment runbook and operational procedures |

Screenshot gallery: [docs/screenshots/](docs/screenshots/README.md)

---

## Technology Stack

| Layer | Technology | Role |
|---|---|---|
| **API gateway** | FastAPI + Uvicorn | Application submission, JWT auth, RBAC enforcement, Redis queue dispatch |
| **AI orchestration** | LangGraph `StateGraph` | Deterministic 9-node underwriting workflow with typed state |
| **LLM** | OpenAI GPT-4o | Synthesis node only — reasoning narrative and underwriting class assignment |
| **Embeddings** | OpenAI `text-embedding-3-small` | 1536-dimension document chunk embeddings |
| **Vector store** | pgvector (PostgreSQL 16) | ANN cosine similarity search with HNSW index (`m=16, ef_construction=64`) |
| **Full-text search** | PostgreSQL `tsvector` | Keyword retrieval leg for exact policy term and section code matching |
| **Retrieval fusion** | Reciprocal Rank Fusion (k=60) | Rank-based fusion of semantic and keyword results — robust to incompatible score scales |
| **Document parsing** | pdfplumber, python-docx | PDF and DOCX ingestion with section heading and page number extraction |
| **Task queue** | Redis / SQS | Async workflow dispatch — same payload schema across both; SQS adds DLQ and at-least-once |
| **Evaluation** | LangSmith + 8 custom evaluators | Offline CI gate against golden dataset + online production monitoring |
| **Tracing** | LangSmith | Per-run traces with full node I/O, token counts, and sensitive field masking |
| **Metrics** | Prometheus + Grafana | Infrastructure and AI quality metrics — separate from LangSmith by design |
| **Authentication** | OIDC (Okta) + JWT RBAC | ALB-level auth + per-route role enforcement (underwriter / reviewer / admin) |
| **Secrets** | Secrets Manager → ESO → Reloader | Zero-touch rotation: new credential → ESO updates K8s Secret → Reloader rolling restart |
| **Infrastructure** | Terraform (AWS) | VPC, EKS, IRSA, RDS PostgreSQL 16, ElastiCache, S3 — 4 modular units |
| **Deployment** | Helm + GitHub Actions | Environment promotion with eval gate, automatic rollback on deploy failure |
| **Package management** | uv + `pyproject.toml` | Per-service lock files, Python 3.12 |
| **Code quality** | ruff (lint + format) + mypy (strict) | Enforced in CI — bare `# type: ignore` is a CI failure |

---

## Evaluation & Quality Gates

The `evals/` harness runs the full LangGraph workflow against a 50-case golden dataset and
enforces quality thresholds as a CI blocking gate — the same mechanism that prevents code
regressions prevents AI regressions.

### Golden dataset

50 cases covering all six life insurance lines of business (`term_life`, `whole_life`, `ul`,
`iul`, `gul`, `vul`) in three run subsets:

| Subset | Cases | Use |
|---|---|---|
| `smoke` | 10 | Sanity check — runs in < 1 second, no real services required |
| `ci` | 25 | Pre-merge gate — representative cross-LOB coverage |
| `all` | 50 | Nightly or pre-release full suite |

Scenario coverage: standard approvals, smoker / non-smoker rate classes, table-rated substandard
applicants, flat extra premium cases, OFAC sanctions hits, STOLI risk declines, high composite
risk referrals, retrieval-degraded forced referrals, low-confidence synthesis, financial
justification failures, and OFAC API unavailability (terminal failure path).

### CI thresholds

| Evaluator | Threshold | CI behavior on failure |
|---|---|---|
| `recommendation_accuracy` | ≥ 90% | Block merge |
| `human_review_routing` | ≥ 90% | Block merge |
| `structured_output_validity` | 100% | Block merge |
| `faithfulness` | ≥ 80% | Block merge |
| `rule_coverage` | 100% | Block merge |
| `citation_precision` | ≥ 75% | Warning only |
| `p95_latency` | ≤ 45 s | Warning only |

```bash
# Run the CI subset locally — no real services required in fake mode
cd evals && python run_evals.py --subset ci

# Full 50-case suite with LangSmith result push
python run_evals.py --subset all --langsmith
```

---

## Production Risk / Known Limitations

This platform is production-oriented but not production-deployed. The following gaps are
documented with their mitigation paths — standard pre-launch work items for any system in
this class.

| Risk | Status | Mitigation path |
|---|---|---|
| Redis task queue is a single-node SPOF | **Gap** | Migrate to SQS — same payload schema, one day to migrate; adds DLQ and at-least-once delivery |
| No Kubernetes NetworkPolicy in `underwriting` namespace | **Gap** | Add `NetworkPolicy` manifests before go-live; Azure track Terraform CNI config is already `network_policy = "azure"` |
| No WAF rules on ALB | **Gap** | Attach `AWSManagedRulesCommonRuleSet` WebACL to ALB |
| No DB migration init container in Helm chart | **Gap** | Add init container to `underwriting-api` Deployment for automated migration on pod start |
| OFAC API outage halts all new intake | **By design** | Cannot proceed without sanctions screening in a regulated environment — manual fallback procedure documented in ops runbook |
| LangGraph interrupt/resume not implemented | **Deferred** | Current HITL pattern uses a DB-write to `pending_human_review`. Phase 4: replace `MemorySaver` with `AsyncRedisSaver` and use `interrupt()` in `human_review_wait` — the DB-write contract is identical to what interrupt/resume would produce |

---

## Roadmap

- [ ] LangGraph interrupt/resume with `AsyncRedisSaver` (replaces current DB-write HITL pattern)
- [ ] Azure Terraform modules (AKS, Key Vault, Service Bus, ACR)
- [ ] Kubernetes NetworkPolicy manifests for the `underwriting` namespace
- [ ] KEDA `ScaledObject` for queue-depth-based agent autoscaling
- [ ] Multi-modal ingestion: OCR pipeline for scanned policy PDFs
- [ ] LangSmith evaluation dataset expansion: 50 → 200 cases
- [ ] OpenAPI spec generation and Swagger UI integration

---

*Production AI in regulated environments requires auditability, human oversight, measurable
quality, and real deployment infrastructure — not just a working demo. The architecture patterns
here are designed to hold up under those constraints.*
