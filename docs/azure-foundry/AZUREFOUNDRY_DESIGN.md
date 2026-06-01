# AZUREFOUNDRY_DESIGN.md
# Architecture Design — Azure AI Foundry Life Insurance Underwriting Assistant

> **Purpose:** Architecture reference for AI Director review, customer presentations, and solution architecture walkthroughs
> **Source of truth:** AZUREFOUNDRY_PLATFORM_BLUEPRINT.md
> **Platform:** Azure AI Foundry · Azure Kubernetes Service · Enterprise Life Insurance

---

## 1. Executive Summary

The Azure AI Foundry Life Insurance Underwriting Assistant automates the information work in individual life underwriting — policy retrieval, risk scoring, rule validation, and recommendation synthesis — so licensed underwriters focus on judgment rather than research.

**The business constraint that shapes everything:** This is a regulated, licensed financial services environment. The AI cannot make legally binding decisions. A licensed underwriter retains final authority on every application. Every recommendation must be traceable to specific policy document clauses, specific rule evaluations, and a specific confidence assessment. If a regulator or plaintiff asks "why was this application declined," the answer must be verifiable by reference to document, rule, and human reviewer — not by reading an LLM's reasoning.

**Measured outcomes:**

| Metric | Before | After | How Measured |
|--------|--------|-------|--------------|
| Assessment time | 45–90 min | 8–12 min | Operations log timestamps, 90-day post-launch window |
| Weekly throughput | Baseline | +40% without headcount | Applications processed per week, same team |
| Inter-underwriter disagreement | ~40% on equivalent cases | ~16% | Matched-pair validation, CUO-selected sample |
| Audit preparation | Days | Minutes | Time to export full audit trail by application ID |
| Regulatory defensibility | Narrative-only | Verbatim policy citation per claim | Citation format: document · section · effective date · page |

**What the platform is not:** Not a chatbot. Not an autonomous decision engine. Not a document search interface. It is a decision-support system that compresses the research layer of underwriting.

---

## 2. Architecture Principles

### Principle 1 — Deterministic Workflow Over Free-Form Agents

The underwriting workflow executes as a fixed sequence of five named AI agents, each with a defined responsibility and defined failure mode. There is no free-form agent loop where the LLM decides what to do next.

**Why it matters:** In a regulated environment, "the model decided" is not an acceptable audit response. A deterministic sequence of named agents with defined state transitions means a compliance officer can be shown exactly what the system did, in what order, with what inputs and outputs.

### Principle 2 — Evaluation as a Deployment Gate

Every pull request touching agent code triggers a full evaluation run against 50 labeled cases with known correct outcomes. Three evaluators can block the merge. A deployment that does not pass the evaluation gate does not ship.

**Why it matters:** Unit tests cannot detect AI quality regressions. A valid code change can shift the model's recommendation distribution in ways that pass all unit tests but change outcomes on edge cases. Only running the full workflow against labeled ground truth catches that.

### Principle 3 — Human Review Over Autonomous Decisions on High-Risk Cases

Seven defined conditions route a case unconditionally to a licensed human reviewer: retrieval degradation, composite risk score above 85, STOLI score in the refer band, any refer-severity rule, AI confidence below 0.72, face amount above $5M, and unresolved MIB Category 1 impairment.

**Why it matters:** These thresholds are regulatory commitments, not product preferences. The architecture makes it impossible to complete a case meeting these conditions without human review.

### Principle 4 — Security by Default, Not by Addition

No static credentials exist anywhere in the runtime or CI/CD environment. AKS pods authenticate via User-Assigned Managed Identities. GitHub Actions authenticates via OIDC Federated Identity Credentials. Azure AI Foundry Connections authenticate to Azure OpenAI and AI Search via Managed Identity — no API key in application code.

**Why it matters:** In insurance, each API key is a DPA boundary and a rotation policy. Eliminating static credentials eliminates the credential management surface.

### Principle 5 — Observability as a First-Class Deliverable

The platform ships pre-built Grafana dashboards, structured logs with consistent field names across all services, Application Insights distributed tracing with end-to-end `trace_id` propagation, and Azure Monitor alerts with defined owners. A new environment gets full observability on first deploy.

**Why it matters:** In a managed services delivery model, the client's internal team must be able to operate the platform after handoff without embedded ML engineers. Observability baked in is a handoff requirement, not an afterthought.

---

## 3. Platform Architecture Overview

### Azure AI Foundry Hub / Project Structure

Azure AI Foundry uses a two-level model: a **Hub** for shared infrastructure and **Projects** for per-environment isolation.

**Hub (`underwriting-hub`):** Shared compute, VNet integration, and named Connections to Azure services authenticated via Managed Identity. One Hub spans all environments.

**Projects (one per environment):** `underwriting-dev`, `underwriting-staging`, `underwriting-prod`. Each Project inherits Hub Connections but maintains separate Agent deployments, Prompt Flow evaluation runs, RBAC, and model registry entries. Dev engineers cannot access the prod Project.

**Connections pattern:** A Connection named `azure-openai-underwriting` is referenced by name in any flow or agent definition. The platform resolves it to the actual endpoint and token — no API key appears in application code.

```
AI Foundry Hub: underwriting-hub
    │
    ├── Connections (Managed Identity auth — no API keys in flow code)
    │   ├── azure-openai-underwriting     (GPT-4o PTU · text-embedding-3-small)
    │   └── azure-ai-search-underwriting  (Policy knowledge index)
    │
    │   Note: Azure SQL is NOT a Foundry Connection. The underwriting-agent
    │   authenticates to Azure SQL Hyperscale directly via Managed Identity —
    │   Authentication=ActiveDirectoryMsi in the aioodbc driver. The
    │   mi-underwriting-agent identity is granted db_datareader and
    │   db_datawriter database roles at provisioning time. No SQL password
    │   or connection string credential exists anywhere — zero static
    │   credentials is fully enforced across every service connection.
    │
    ├── Project: underwriting-dev
    ├── Project: underwriting-staging
    └── Project: underwriting-prod
            ├── Agent Service (five bots · three system nodes)
            ├── Prompt Flow (evaluation harness only — not orchestration runtime)
            ├── Azure ML Workspace (experiment tracking · model registry)
            └── Responsible AI Dashboard (model release governance)
```

**Prompt Flow scope:** Prompt Flow is used exclusively for the evaluation harness in CI and the offline golden dataset evaluation pipeline. It is **not** the orchestration runtime for the underwriting workflow. Document ingestion is a standalone FastAPI service (`document-ingestion`, port 8002) with KEDA scaling — it is not a Prompt Flow DAG.

### Platform Layers

```
┌─────────────────────────────────────────────────────────────────┐
│             AZURE AI FOUNDRY CONTROL PLANE (Hub)                 │
│  Agent Service · Model Catalog · Prompt Flow · RAI Dashboard     │
│  Connections: [Azure OpenAI] [Azure AI Search]                    │
└──────────────────────────┬──────────────────────────────────────┘
                           │
┌──────────────────────────▼──────────────────────────────────────┐
│                    AGENT WORKFORCE LAYER                          │
│  DocIntakeBot → PolicyReviewBot → RiskScoringBot → ComplianceBot │
│  Synthesizer · output_formatter · error_handler                  │
│  HumanReviewBot (Cosmos DB state bridge)                         │
└────────┬────────────┬──────────────┬──────────────┬─────────────┘
         │            │              │              │
    Azure OpenAI  Azure AI Search  Azure SQL    Cosmos DB
    (GPT-4o PTU)  (Hybrid RAG)    (Assessments) (Review state)
┌─────────────────────────────────────────────────────────────────┐
│             INFRASTRUCTURE LAYER (AKS on Azure)                  │
│  Front Door · App Gateway WAF_v2 · AGIC · AKS · Workload ID     │
│  Service Bus Premium · Key Vault · Blob Storage · App Insights   │
└─────────────────────────────────────────────────────────────────┘
```

---

## 4. Agent Workforce Architecture

### Orchestration Model

The agent workforce runs on **Azure AI Foundry Agent Service** — not a custom state machine, not Prompt Flow, and not a free-form LLM loop.

Agent Service provides:
- **Agents:** Named AI workers with defined tools, instructions, and model assignments. Each bot is a named Agent definition within the AI Foundry Project.
- **Threads:** Durable workflow state containers. One thread per underwriting application, from intake to output.
- **Runs:** An execution of an Agent against a Thread. One underwriting workflow is a sequence of up to five Runs on the same thread.
- **Tool calling:** Each agent declares Python function tools; the platform routes invocations. External API calls, database queries, and rules evaluation are all tool calls.

**Prompt Flow is not the orchestration runtime.** Prompt Flow runs the evaluation harness in CI — the Prompt Flow DAG executes the golden dataset evaluation jobs against Azure ML compute. The stateful underwriting workflow — with conditional branching, human-in-the-loop suspension, and error recovery — is handled by Agent Service. Document ingestion is a standalone FastAPI service (`document-ingestion`, port 8002) with its own KEDA scaler and is not a Prompt Flow DAG.

### Five Primary Bots

> **Clarification:** The "Run 1–5" labels below are logical workflow stages, not separate Agent Service API Run calls. A standard assessment typically executes within one or two Agent Service Runs; multiple bots may operate inside a single Run.

| Bot | Logical Stage | Responsibility | LLM Call? |
|-----|--------------|----------------|-----------|
| DocIntakeBot | Run 1 | Schema validation, LOB eligibility, OFAC pre-screen | No |
| PolicyReviewBot | Run 2 | Azure AI Search hybrid retrieval, top-8 policy chunks | No (embedding only) |
| RiskScoringBot | Run 3 | Five concurrent external data calls, composite risk score | No |
| ComplianceBot | Run 4 | Deterministic rules engine, underwriting class, table rating, STOLI | No |
| HumanReviewBot | Run 5 | External state persistence to Cosmos DB, reviewer notification, two-run resume | No |

**The Synthesizer is a system node, not a bot.** It invokes GPT-4o after ComplianceBot completes. It outputs a recommendation, confidence score, reasoning narrative, and chunk IDs — never citation strings. Citation strings are generated deterministically by the output_formatter.

**Orchestration clarification — how many Agent Service Runs does one assessment involve?** The five bots execute as the primary logical stages, but Synthesizer and output_formatter are not separate Agent Service Runs. They run as function tools or inline orchestration code within the same Agent Service Run context — specifically within the final orchestrating Run of the `underwriting-agent` service after ComplianceBot completes. A standard (non-human-review) assessment involves: up to five bot-level orchestration steps plus the Synthesizer and output_formatter executing inside one or two Agent Service Runs depending on whether human review is triggered. A human review case involves one Run completing at HumanReviewBot and a second Run initiating on the same thread after reviewer decision. The thread_id is the durable continuity identifier across both Runs.

### Three System Nodes

**Synthesizer:**
Invokes GPT-4o (via `azure-openai-underwriting` Connection) with retrieved chunks, rule results, and composite risk score. Outputs: recommendation (`approve` / `decline` / `refer`), confidence score (0.0–1.0), reasoning narrative, and chunk IDs. The LLM outputs chunk IDs — never citation strings. Hallucination of citations is architecturally prevented by this design.

Fallback: if GPT-4o is unavailable after one retry, a rule-based fallback synthesizer produces a minimal recommendation from ComplianceBot's rule results only. Always triggers human review.

**output_formatter:**
Resolves chunk IDs to full citation strings by querying Azure SQL chunk metadata. Writes the final assessment to Azure SQL (idempotent — safe for Service Bus at-least-once redelivery). Exports the immutable assessment snapshot to Blob Storage WORM container. Appends the final audit event to Cosmos DB `audit-events`.

Citation format: `[{document_name}, §{section_heading}, effective {effective_date}, p.{page_number}]`

**error_handler:**
Classifies exceptions into named categories: `database_unavailable`, `external_api_unavailable`, `llm_unavailable`, `validation_failed`, `ofac_hit`, `stoli_terminal`, `unknown`. Persists partial state for audit. Enforces maximum iteration guard (default: 3) to prevent infinite retry loops.

### Full Workflow Graph

```mermaid
flowchart TD
    A([Application Received]) --> B

    subgraph R1["Run 1 — DocIntakeBot"]
        B[Schema validation\nLOB eligibility\nOFAC pre-screen]
    end

    B -->|OFAC hit or service unavailable| Z([Terminal — Compliance alert\nNo degraded mode for sanctions])
    B -->|Valid| C

    subgraph R2["Run 2 — PolicyReviewBot"]
        C[Azure AI Search\nNative hybrid search\nTop-8 policy chunks]
    end

    C -->|Search unavailable after 2 retries| CD[retrieval_degraded = True\nHuman review forced unconditionally]
    CD --> D
    C -->|Chunks retrieved| D

    subgraph R3["Run 3 — RiskScoringBot"]
        D[5 concurrent external calls\nMIB · Rx Check · Health · Financial · OFAC full\nComposite risk score 0–100]
    end

    D -->|OFAC full hit or unavailable| Z
    D -->|Scores computed| E

    subgraph R4["Run 4 — ComplianceBot"]
        E[Deterministic rules engine\nUnderwriting class · Table rating\nSTOLI thresholds — no LLM]
    end

    E -->|Blocker rule fails| F[output_formatter\nDecline record]
    E -->|Rules passed or refer triggered| G

    subgraph SYS["System Nodes"]
        G[Synthesizer\nGPT-4o · Chunk IDs only\nNo citation strings]
        H[output_formatter\nResolve citations · Write Azure SQL\nWORM audit export]
    end

    G -->|LLM unavailable| FB[Rule-based fallback\n→ HumanReviewBot]
    G -->|Human review trigger| I

    subgraph R5["Run 5 — HumanReviewBot"]
        I[Persist state to Cosmos DB\nSend Service Bus notification\nComplete run — no blocking]
    end

    G -->|High confidence · no triggers| H
    FB --> I
    I -->|Reviewer submits decision| J[New Agent Service Run\nSame thread_id\nFull prior context]
    J --> H
    H --> K([Assessment Complete])
    F --> K
```

---

## 5. Workflow State Lifecycle

The `UnderwritingWorkflowState` is a typed Python dict that accumulates outputs as each bot runs. It is the shared contract between all five bots and the three system nodes.

**Key state sections:**

| Section | Populated By | Contents |
|---------|-------------|----------|
| Input context | API layer | application_id, applicant profile, coverage request, LOB |
| Workflow control | All nodes | current_node, iteration_count, errors, retrieval_degraded |
| PolicyReviewBot outputs | PolicyReviewBot | retrieved_chunks (top-8), retrieval_query |
| RiskScoringBot outputs | RiskScoringBot | composite_risk_score, risk_flags, STOLI flags, external tool results |
| ComplianceBot outputs | ComplianceBot | rule_results, blocker_rules_failed, underwriting_class, table_rating |
| Synthesizer outputs | Synthesizer | recommendation, confidence_score, reasoning_narrative, cited_chunk_ids |
| Human review state | HumanReviewBot / API | human_review_required, cosmos_checkpoint_id, reviewer_decision |
| Audit trail | All nodes | Append-only list of timestamped events |

**State durability:** The Agent Service thread holds volatile conversation history. At each significant transition (OFAC cleared, risk scoring completed, rules evaluated, synthesis completed, review triggered), the full state is checkpointed to Cosmos DB. The Cosmos DB checkpoint is the authoritative durable record — it survives service restarts and platform-level disruptions that thread state does not.

---

## 6. Human Review Lifecycle

Human review is triggered by seven conditions:

| Trigger | Source Bot |
|---------|-----------|
| `retrieval_degraded = True` | PolicyReviewBot |
| `composite_risk_score >= 85` | RiskScoringBot |
| STOLI score 70–89 | ComplianceBot |
| Any refer-severity rule failure | ComplianceBot |
| `confidence_score < 0.72` | Synthesizer |
| Face amount > $5M | DocIntakeBot |
| Unresolved MIB Category 1 impairment | ComplianceBot |

**The design challenge:** Azure AI Foundry Agent Service has no native suspend/resume primitive. A workflow cannot block a Run waiting for an external event that may arrive hours later.

**The pattern:** Two Runs against the same thread, with Cosmos DB as the durable bridge.

```mermaid
sequenceDiagram
    participant API as underwriting-api
    participant Agent as underwriting-agent
    participant Cosmos as Cosmos DB
    participant SB as Service Bus
    participant SQL as Azure SQL
    participant Portal as Reviewer Portal
    participant Rev as Licensed Underwriter

    API->>SB: Publish assessment task
    Agent->>SB: Consume task
    Agent->>Agent: Runs 1–4 complete
    Agent->>Agent: Synthesizer produces partial recommendation
    Note over Agent: human_review_required = True

    Agent->>Cosmos: Persist full UnderwritingWorkflowState\nhuman-review-queue · /reviewer_id partition
    Agent->>SB: Notify human-review-notifications queue
    Agent->>SQL: Set status = pending_human_review
    Note over Agent: Run 5 completes — no blocking\nNo hanging worker thread

    Rev->>Portal: Opens review queue
    Portal->>Cosmos: Fetch pending cases\nSingle-partition read on /reviewer_id
    Portal-->>Rev: AI recommendation · risk scores · rule results · cited chunks

    Rev->>API: POST /v1/applications/{id}/review\n{ reviewer_decision, reviewer_notes }
    API->>SQL: Retrieve cosmos_checkpoint_id
    API->>Cosmos: Load state · update reviewer_decision
    API->>Agent: Initiate new Run on same thread_id

    Agent->>Agent: output_formatter runs
    Agent->>SQL: Write final assessment (idempotent)
    Agent->>Cosmos: Append audit event
    Agent->>Agent: Export to Blob Storage WORM
    Note over Agent: human_override = True if reviewer changed recommendation
```

**Escalation:** If no reviewer acts within 24 hours, an Azure Monitor scheduled query fires. The escalation handler queries Cosmos DB for overdue reviews, publishes to the Service Bus escalation queue, and reassigns to a senior underwriter. The Cosmos DB document is updated with the new reviewer assignment.

---

## 6a. Frontend: Reviewer Portal and Operations Dashboard

The platform ships two static HTML UIs in `frontend/` served by the `underwriting-api` FastAPI service (or any static file server). No build step, no bundler, no npm dependency — the UIs are operational on first `docker compose up`.

### Reviewer Portal (`frontend/index.html`)

The reviewer portal is the human-in-the-loop interface for licensed underwriters:

| Action | API Call | Notes |
|--------|----------|-------|
| Load pending case queue | `GET /v1/applications?status=pending_human_review` | Filtered list of cases awaiting review |
| View assessment detail | `GET /v1/applications/{id}/assessment` | Full view: AI recommendation, confidence, risk scores, rule results, resolved citations |
| Submit review decision | `POST /v1/applications/{id}/review` | Body: `{ reviewer_decision, reviewer_notes }` |

**Authentication:** JWT passed in `Authorization: Bearer` header. Role required: `reviewer` or `senior_underwriter`. Underwriters without the reviewer role can view but not submit decisions.

**Citation rendering:** The portal renders policy citations in the format `[{document_name}, §{section_heading}, effective {effective_date}, p.{page_number}]` — the same format produced by the output_formatter node. Citations are resolver-produced, not LLM-generated.

### Operations Dashboard (`frontend/dashboard.html`)

The dashboard provides the operations team and Chief Underwriting Officer with a real-time view of platform throughput:

**Data source:** `GET /v1/stats` → `DashboardStats`

```
DashboardStats:
  total_today:     int     — assessments submitted today
  pending_review:  int     — currently in pending_human_review status
  completed_today: int     — terminal status (approved/declined/referred) today
  avg_confidence:  float   — mean confidence score across completed today
  by_lob:          list[LobStat]

LobStat:
  lob:             str     — line of business
  total:           int     — assessments for this LOB today
  approved:        int
  declined:        int
  referred:        int
  pending:         int
```

**Dashboard components:**
- KPI cards: total today, pending review count, completed today, average confidence score
- Approval / decline / refer distribution chart
- LOB breakdown table
- Auto-refresh every 30 seconds; manual refresh toggle
- Case table with status and LOB filters, pagination

**No separate analytics database required** — `GET /v1/stats` aggregates from Azure SQL directly. At current throughput this is sufficient; a dedicated analytics layer (Databricks, Azure Synapse) is the future path for multi-day historical trend queries.

---

## 7. RAG and Policy Retrieval Design

### Document Ingestion Pipeline

Policy documents enter the platform through a managed ingestion flow:

```
Blob Storage upload (PDF / DOCX / scanned document)
    │
    ▼
Azure Document Intelligence Layout API
    Returns: markdown-structured text · section headings · page numbers
    Handles: scanned OCR · multi-column layouts · embedded tables
    │
    ▼
Section-aware chunking (RecursiveCharacterTextSplitter)
    Chunk size: 400 tokens · Overlap: 50 tokens
    Separators: section headings first, then paragraphs, then sentences
    │
    ▼
Embedding (Azure OpenAI text-embedding-3-small · 1536 dimensions)
    │
    ▼
Index upsert (Azure AI Search — upload or merge by document key)
```

**Why 400-token chunks:** Insurance clauses reference each other densely. At 512+ tokens, a chunk embeds too much context, reducing retrieval precision. At 256 tokens, individual clauses fragment. 400 tokens is the validated sweet spot for regulatory documents.

**Why Document Intelligence over text-based parsers:** Insurance policy documents include scanned legacy versions, multi-column layouts, and tables embedded in text. Document Intelligence handles all formats through the same managed API and preserves section heading hierarchy — critical for the heading-aware chunker that produces contextually coherent chunks aligned to document structure.

### Hybrid Retrieval

PolicyReviewBot calls Azure AI Search native hybrid search — a single API call that runs both vector (HNSW cosine) and BM25 keyword search internally and fuses results with built-in Reciprocal Rank Fusion, returning the top-8 chunks.

**Pre-filter (always applied):** `line_of_business = {lob} AND is_active = true` — applied before the ANN search. Cross-LOB chunk contamination (a UL policy clause retrieved for a term life case) is treated as a data quality failure, not a degradation mode.

**Why native hybrid over two separate queries:** One network round trip instead of two. No manual RRF Python code to maintain. One managed service in the compliance boundary instead of two. The platform's optimized internal fusion outperforms naive Python RRF implementations.

**Citation hallucination prevention:** The LLM never generates citation strings. It outputs chunk IDs from the retrieved set. The output_formatter resolves those IDs against Azure SQL chunk metadata to produce: `[{document_name}, §{section_heading}, effective {effective_date}, p.{page_number}]`. It is architecturally impossible for the LLM to cite a chunk that was not retrieved.

---

## 8. Model Evaluation Strategy

Evaluation is a CI gate, not a retrospective QA step.

```mermaid
flowchart LR
    PR[Pull Request\ntouches agent code] --> CI[app-ci.yml\nlint · type check · unit tests]
    CI --> PF[Prompt Flow eval job\nAzure ML compute]
    PF --> DS[50 labeled cases\nAll 6 LOBs · Edge cases\nOFAC · STOLI · Table 4]

    DS --> E1{recommendation_accuracy\n≥ 90%}
    DS --> E2{faithfulness\n≥ 0.80}
    DS --> E3{rule_coverage\n= 100%}
    DS --> E4{citation_precision\n≥ 0.75}
    DS --> E5{p95_latency\n≤ 45s}

    E1 -->|Fail| BLOCK[Block merge]
    E2 -->|Fail| BLOCK
    E3 -->|Fail| BLOCK
    E4 -->|Fail| WARN[Warning only]
    E5 -->|Fail| WARN

    E1 -->|Pass| ML[Azure ML Experiment\nci-underwriting-evals]
    E2 -->|Pass| ML
    E3 -->|Pass| ML
    ML --> STAGE[Deploy to Staging\nArgo Rollouts — Blue/Green\nPod drain · Analysis templates]
    STAGE --> ONLINE[Online Monitoring\nAzure Monitor\nHuman override rate]
```

**Block-merge evaluators (correctness):** Recommendation accuracy, faithfulness, rule coverage — these failing means the system is producing wrong answers. No deployment proceeds.

**Warning-only evaluators (quality):** Citation precision and p95 latency — these failing means quality degradation that warrants investigation, not an automatic rollback.

**Faithfulness — two distinct thresholds:**
- CI gate: ≥ 0.80 — higher bar for validating a new model version before deployment
- Online monitoring: < 0.75 alert — lower threshold on a 5% production sample using the cheaper judge model. Triggers investigation; does not auto-rollback. A trend signal, not a precise gate.

**Faithfulness judge:** GPT-4o-mini (`gpt4o-mini-eval` deployment — Standard tier, not PTU). Receives retrieved chunks plus the reasoning narrative; scores whether the narrative makes claims not supported by the chunks. Primary hallucination control.

**Golden dataset:** 50 cases. Distribution: 40% approve, 30% decline, 30% refer. All six LOBs. Required edge cases: OFAC hit, STOLI decline, Table 4 referral, blocker rule failure, low-confidence synthesis, retrieval degradation.

**Post-deploy evaluation (Argo Rollouts):** Automatic rollback if error rate exceeds 1% or p95 latency exceeds 45 seconds during any canary pause phase. Human override rate > 20% in a rolling 24-hour window pages the ML team — the most reliable signal for silent quality degradation.

---

## 9. Responsible AI Architecture

### Three Distinct Layers — Different Purposes, Different Timing

**Layer 1 — Responsible AI Dashboard (evaluation-time, model release gate):**

The RAI dashboard is run against the evaluation dataset at model release time — not against live production traffic.

- **Fairness:** Recommendation distribution by age band and gender (where legally permitted). Disparate impact detection — approval rate disparity above statistical thresholds blocks the model release.
- **Groundedness:** Faithfulness scores — does the narrative make claims supported by retrieved chunks? Below 0.80 blocks the model release (same threshold as CI gate).
- **Explainability:** Every assessment produces retrieved chunks (verbatim), per-rule evaluation results, composite risk score breakdown, and confidence score. Citations are resolver-produced, not LLM-generated.

Run at: every model release (before staging → prod promotion) and quarterly as a standing governance review.

**Layer 2 — Azure AI Content Safety (inference-time, every production synthesis):**

A distinct Azure service, separate from the RAI dashboard. Invoked on every production synthesis output before writing to the assessment record.

- Blocks LLM-generated PII patterns: SSN reconstruction, verbatim address repetition
- Custom blocklist for insurance-specific sensitive terms
- Operates continuously in production; the RAI dashboard operates at model release time

**Layer 3 — Azure Monitor (real-time, continuous production fairness):**

Custom metrics track recommendation distribution by LOB over rolling 24-hour windows. A skew alert fires if approval rate for any LOB deviates more than 15% from the 30-day baseline.

**The distinction that matters:** The RAI dashboard analyzes a model snapshot at release time. Azure AI Content Safety guards every production inference in real time. Azure Monitor tracks population-level recommendation drift continuously. Three tools, three failure modes, three points in the lifecycle.

---

## 10. Security Architecture

### Identity Model

```
Underwriter → Okta (corporate IdP) → Entra ID (federated)
                                          │
                                     Entra ID issues JWT (RS256)
                                          │
                              underwriting-api validates JWT
                              JWKS cached in Azure Cache for Redis
                              TTL: 1 hour · sub-millisecond read
```

**Platform service identities:** Every AKS workload has its own User-Assigned Managed Identity, federated to a specific Kubernetes ServiceAccount via AKS Workload Identity. This is pod-level isolation — a compromised pod cannot assume permissions of other pods on the same node.

**No static credentials anywhere:**
- AKS pods: Managed Identity, no environment variable secrets
- GitHub Actions: OIDC Federated Identity Credentials, no client secrets
- AI Foundry Connections: Managed Identity auth to Azure OpenAI and AI Search, no API keys in flow code
- Azure SQL: Managed Identity auth (`Authentication=ActiveDirectoryMsi`) — no SQL password, no connection string credential. The `mi-underwriting-agent` identity holds `db_datareader` and `db_datawriter` database roles. Zero static credentials is now fully enforced across every service the platform connects to.

### PII Protection at Three Boundaries

| Boundary | What Is Protected | Method |
|----------|------------------|--------|
| Application Insights traces | SSN, DOB, address | Custom callback redacts before any span leaves the process |
| Azure ML experiment data | All PII fields | Format-preserving encryption (Key Vault-backed) |
| Structured logs | All raw applicant data | Logs contain application_id UUID only — no name, SSN, DOB |

### Audit Immutability

Two-tier audit design enforces 7-year NAIC regulatory retention:

- **Azure SQL:** Queryable assessment record — operational (mutable for status updates and reviewer decision capture)
- **Blob Storage `audit` container:** WORM, Compliance mode, 7-year retention. Written once at assessment completion. Cannot be modified or deleted even by subscription admins.
- **Cosmos DB `audit-events`:** Append-only event stream per application. Full lifecycle: intake → OFAC → retrieval → risk scoring → rules → synthesis → output.

---

## 11. Reliability Patterns

### Retry and Degradation Matrix

| Component | Failure Mode | Retries | On Exhaustion |
|-----------|-------------|---------|---------------|
| OFAC (DocIntakeBot) | Service unavailable | 2 (2s, 4s) | Terminal — no fallback. Compliance alert. |
| Azure AI Search | Service unavailable | 2 (1s, 2s) | retrieval_degraded = True · human review forced |
| MIB / Rx Check / Health Profile | Service unavailable | 2 (2s, 4s) | Mark unavailable · partial score · flag in narrative |
| OFAC full (RiskScoringBot) | Service unavailable | 2 (2s, 4s) | Terminal — no fallback |
| Azure OpenAI GPT-4o | 5xx / timeout | 1 (2s) | Rule-based fallback synthesizer · human review forced |
| Azure SQL write | Connection failure | 2 (1s, 2s) | Service Bus re-delivers · MERGE INTO is idempotent |

**Why OFAC is always terminal:** Cannot deliver a recommendation in a regulated environment without complete sanctions screening. No degraded mode is acceptable.

**Why retrieval degradation forces human review:** A recommendation without retrieved policy context cannot be verified by a regulator. The underwriter sees the degradation flag and exercises judgment with full context.

### Maximum Iteration Guard

Every conditional edge that can route back to a prior node checks `iteration_count` against the maximum (default: 3). If the limit is reached, the workflow routes to `error_handler` — terminal. This prevents infinite retry loops regardless of failure pattern.

---

## 12. Scaling Architecture

| Service | Scale Trigger | Range | Why This Trigger |
|---------|--------------|-------|-----------------|
| `underwriting-api` | CPU utilization 70% | 2–10 replicas | Stateless — scales on compute load, not queue |
| `underwriting-agent` | Service Bus queue depth (KEDA) | 2–4 replicas | Scales on the authoritative queue, not a proxy |
| `document-ingestion` | Service Bus queue depth (KEDA) | 1–3 replicas | Scales to ingestion demand |

**KEDA reads Service Bus queue depth directly.** In pre-production, the KEDA scaler was mistakenly configured to read Redis queue depth. The production task queue was Service Bus. Under load, the Service Bus backlog built while KEDA showed zero and autoscaling never triggered. The lesson: your autoscaling signal must read the authoritative system.

**Argo Rollouts applies to `underwriting-agent` only.** The API and document ingestion services use standard Kubernetes rolling updates. The `underwriting-agent` uses Argo Rollouts for **blue/green deployment behavior with automated analysis**: old pods drain in-flight assessments while new pods begin consuming from the same Service Bus queue. `setWeight` controls pod count ratio, not HTTP traffic percentage — this is not traffic splitting. Argo analysis templates enforce automatic rollback if error rate exceeds 1% or p95 latency exceeds 45 seconds during any observation window. The value is quality gate enforcement and safe in-flight task drain before the old version is retired.

---

## 13. Key Architectural Tradeoffs

| Decision | Alternative Considered | Why This Choice | Tradeoff Acknowledged |
|----------|----------------------|-----------------|----------------------|
| Azure AI Foundry Agent Service for orchestration | Custom LangGraph state machine | Agent Service provides threads, tool calling, and multi-run coordination natively. Reduces custom infrastructure. | Agent Service is a maturing platform — some capabilities (fine-grained run control) are still evolving. Compensated with Cosmos DB as external durable state. |
| Azure AI Search native hybrid search | pgvector + PostgreSQL FTS, separate vector DB | Single API call, built-in RRF, one managed service, one compliance boundary, one private endpoint. | AI Search Standard tier is sufficient to ~1M chunks. Beyond that, a dedicated vector DB (Pinecone, Weaviate) offers better indexing flexibility. |
| Azure SQL Hyperscale for assessment records | Cosmos DB for all data | Assessment records require ACID consistency and GROUP BY reporting queries. Cosmos DB eventual consistency is inappropriate for the authoritative regulated decision record. | Always-on compute cost. Schema migrations required for column changes. |
| Cosmos DB — two-account design (Account A: review queue, Provisioned + multi-region write; Account B: audit events, Serverless) | Azure SQL for all data; or single Cosmos DB account | Review queue needs multi-region write for reviewer HA — Serverless does not support this. Audit log needs scale-to-zero economics — Provisioned throughput is wasteful for a rarely-read append-only container. Two accounts give each workload the correct throughput model. | Two accounts double the Cosmos DB management surface (monitoring, private endpoints, DR runbook). Worth it because the alternative forces one workload into the wrong throughput model. |
| Azure Service Bus Premium (not Standard) | Service Bus Standard, Azure Event Hubs, Kafka | Zone redundancy, VNET integration, and private link are Premium-only. At-least-once delivery for regulated assessment tasks. | Premium is ~10× the per-hour cost of Standard. At current throughput, the cost differential is minimal relative to the availability guarantee. |
| Two-Run human review pattern | Polling loop, blocking worker | Two Runs on the same thread with Cosmos DB as the bridge is the correct Agent Service pattern. No blocking, no polling, no long-lived open connections. | Requires coordinating two distinct system events (initial run + reviewer action). Cosmos DB is the coordination point. |
| LLM outputs chunk IDs, not citations | LLM generates formatted citations | Architecturally prevents hallucinated citations. It is impossible for the LLM to cite a chunk not in the retrieved set. | Adds a processing step (ID resolution). The regulatory risk eliminated justifies the latency addition. |

---

## 14. Key Technology Decisions

Three decisions in this architecture are worth defending in depth because each had a genuine alternative and the wrong choice would have caused a real problem. The remaining technology choices (Service Bus Premium over Standard for zone redundancy, Redis for JWKS caching, Azure OpenAI PTU for throughput predictability) follow from the constraints and are defensible in one sentence each.

---

### Decision 1 — Why Agent Service, Not a Custom State Machine

The early question in the design was whether to build the workflow orchestration as custom application code — a Python state machine with explicit transitions — or to use a platform-level orchestration runtime.

The argument for custom code was control: we could model exactly the state transitions we needed, run integration tests against deterministic state, and not take a dependency on a maturing platform. The argument against: we would be reimplementing thread management, tool call routing, concurrent run coordination, and audit trail persistence ourselves. All of those exist in Agent Service as platform primitives.

We chose Agent Service. The Connections pattern alone justified it — every Agent Service tool call that accesses Azure OpenAI or AI Search authenticates via Managed Identity, with no API key in tool definition code. In a regulated environment where each API key is a DPA boundary, eliminating that class of credential is architecturally significant.

The tradeoff we accepted is that Agent Service doesn't provide native suspend/resume for human-in-the-loop workflows. A workflow cannot block a Run waiting for a reviewer who might act 48 hours later. We solved this with Cosmos DB as the external durable bridge — Run 1 completes, persists full state to Cosmos DB, and a new Run 2 initiates on the same thread_id after the reviewer acts. It's more coordination to implement, but it's the correct pattern. And it's more robust than a native blocking primitive would be anyway, because the Cosmos DB checkpoint survives platform restarts.

---

### Decision 2 — Why Three Data Stores, Not One

The simplest architecture would have used one database for everything. The regulated case for that is consistency — one store, one backup strategy, one audit policy. But three different workloads in this system have genuinely incompatible requirements:

**Azure SQL Hyperscale** for assessment records. Every final underwriting decision is a regulated output — it needs ACID consistency on write, GROUP BY reporting for override rate analysis, and immutable semantics once committed. Cosmos DB's eventual consistency model is not appropriate for the authoritative decision record. We use T-SQL `MERGE INTO` for idempotent writes, which is critical for Service Bus at-least-once delivery.

**Cosmos DB — two accounts.** This is where the design is more nuanced. The human review queue (Account A) needs Provisioned throughput and multi-region write: reviewers need consistent reads of their full case queue, and if East US fails mid-review, the reviewer must be able to complete decisions from the West US write replica. The audit event log (Account B) needs Serverless: it receives one batch of writes at assessment completion and is almost never read except on compliance requests. Serverless scales to zero between those requests. The reason for two accounts rather than one: Cosmos DB Serverless does not support multi-region write. These two requirements are physically incompatible on a single account.

**Redis Premium** for JWKS caching. JWT validation happens on every API request. Without caching, every request makes a round trip to Entra ID to fetch the public key set — 100–200ms of added latency plus an identity provider availability dependency on the hot path. Redis reduces that to a sub-millisecond read. Premium tier for zone redundancy: if Redis fails, every concurrent API request tries to fetch JWKS from Entra ID simultaneously. That thundering herd is the failure we're preventing.

---

### Decision 3 — Why Azure AI Search Native Hybrid, Not a Separate Vector Database

The early retrieval design ran two separate queries: a pgvector cosine similarity query and a PostgreSQL full-text search query, then fused results in Python using Reciprocal Rank Fusion. That's a reasonable approach and it works. We moved away from it for three reasons.

First, two round trips to two separate databases added latency on every PolicyReviewBot invocation. Azure AI Search runs both the vector (HNSW cosine) and BM25 keyword legs internally and returns fused results in one call. Second, maintaining manual RRF code is a maintenance surface — the RRF constant, the merge logic, and the rank normalization all have to stay in sync with any changes to retrieval parameters. Third, in a regulated environment, each additional managed service is a separate compliance boundary, DPA, and security review. Consolidating retrieval into one managed service that sits behind a single private endpoint is a meaningful operational simplification.

The ceiling on this choice: Azure AI Search Standard tier handles our corpus well. At multi-billion chunk scale, or if index schema changes require more flexibility than AI Search's rebuild-on-schema-change model allows, a dedicated vector database becomes the better call. We're not there, and the simplicity of the native hybrid implementation is worth the future flexibility cost.

---

> **Architecture review history:** For the full record of corrections applied across v1.0 → v1.3 of this document, see [docs/architecture/ARCHITECTURE_REVIEW_HISTORY.md](../architecture/ARCHITECTURE_REVIEW_HISTORY.md).

---

*End of AZUREFOUNDRY_DESIGN.md*
