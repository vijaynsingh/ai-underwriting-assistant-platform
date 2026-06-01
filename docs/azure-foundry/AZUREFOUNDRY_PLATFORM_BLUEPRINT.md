# AzureFoundry_PLATFORM_BLUEPRINT.md
# Azure AI Foundry Life Insurance Underwriting Assistant Platform

> **Platform classification:** Enterprise AI Agent Workforce
> **Industry vertical:** Life Insurance — Regulated Underwriting
> **Delivery model:** Enterprise Managed AI Platform
> **Target audience:** Chief Underwriting Officer, Chief Digital Officer, Enterprise Architecture
> **Document purpose:** Definitive platform blueprint for architecture review and stakeholder alignment
> **Version:** 2.0 — Architecture corrections applied (see Appendix A)

---

## Table of Contents

1. [Executive Summary](#1-executive-summary)
2. [Platform Vision](#2-platform-vision)
3. [Agent Workforce](#3-agent-workforce)
4. [Data Layer](#4-data-layer)
5. [AI Layer](#5-ai-layer)
6. [Governance Layer](#6-governance-layer)
7. [Infrastructure Layer](#7-infrastructure-layer)
8. [MLOps Layer](#8-mlops-layer)
9. [Reliability — HA, DR, RTO, RPO](#9-reliability--ha-dr-rto-rpo)
10. [Architecture Reference: Common Technical Questions](#10-architecture-reference-common-technical-questions)
11. [Design Rationale: Why Azure AI Foundry](#11-design-rationale-why-azure-ai-foundry)
12. [Appendix A — Architecture Corrections Applied](#12-appendix-a--architecture-corrections-applied)

---

## 1. Executive Summary

The Azure AI Foundry Life Insurance Underwriting Assistant Platform is a production-grade, enterprise AI system that automates the assessment of individual life insurance applications using a coordinated workforce of specialized AI agents. It is designed for carriers writing term life, whole life, universal life (UL), indexed universal life (IUL), guaranteed universal life (GUL), and variable universal life (VUL) products.

**Business problem it solves:** Manual underwriting requires a trained human to spend 45–90 minutes on every application — retrieving policy guidelines from document libraries, ordering MIB coded history and Rx Check prescription data from external vendors, screening applicants through OFAC, performing STOLI risk evaluation, applying coverage rules and table rating schedules, and writing a justified recommendation. The bottleneck is not underwriter judgment; it is information retrieval and synthesis.

**What the platform delivers:**

| Metric | Before | After | How Measured |
|--------|--------|-------|--------------|
| Mean assessment time | 45–90 minutes | 8–12 minutes | Operations log timestamps, 90-day post-launch window |
| Weekly application throughput | Baseline | +40% without headcount | Applications processed per week, same team size |
| Inter-underwriter disagreement | ~40% on equivalent cases | ~16% (60% reduction) | Matched-pair validation, CUO-selected sample |
| Audit preparation time | Days (manual retrieval) | Minutes (automated trail) | Time to export full audit trail by application ID |
| Regulatory defensibility | Narrative-only | Full citation-backed reasoning | Citation format: document · section · effective date · page |

**What it is not:** This is not a chatbot, not a document search interface, and not an autonomous decision engine. It is a decision-support platform — a licensed underwriter retains final authority on every application. The AI workforce compresses the information work; the underwriter exercises the judgment.

**Platform foundation:** Azure AI Foundry provides the unified model catalog, Agent Service orchestration, Prompt Flow for deterministic evaluation flows, and the Responsible AI governance layer. Azure OpenAI delivers enterprise-SLA language model inference through PTU deployments. Azure AI Search delivers native hybrid retrieval over the policy document corpus. AKS provides the Kubernetes runtime with Workload Identity for pod-level least privilege. Azure Key Vault, Entra ID, and RBAC provide the security and compliance perimeter. Azure SQL Hyperscale is the authoritative transactional data store.

---

## 2. Platform Vision

### 2.1 Platform Delivery Philosophy

This platform is built as an enterprise-grade managed AI platform — not a proof-of-concept, not a sandbox demo. Every component is chosen, designed, and configured to hold up under enterprise scrutiny: regulatory audit, SOC 2 review, information security assessment, and day-2 operational handoff to a client's internal team.

The platform philosophy has three pillars:

**Pillar 1 — Constrain the AI, empower the underwriter.** AI agents retrieve, score, and synthesize. They do not make legally binding decisions. The underwriting class assignment, table rating determination, and final recommendation are produced by a deterministic workflow with LLM synthesis — not by an LLM deciding unilaterally. Every step is logged, every citation is traceable, every override is recorded.

**Pillar 2 — Measurable or it doesn't count.** Every agent behavior that matters to the business has an evaluator with a numerical threshold. Recommendation accuracy, faithfulness to retrieved policy text, rule coverage, and citation precision are measured before every production deployment. A deployment that does not pass the evaluation gate does not ship.

**Pillar 3 — Azure-native from day one.** This platform treats Azure AI Foundry Agent Service, Azure OpenAI, Azure AI Search, Azure SQL, Entra ID, Key Vault, and AKS Workload Identity as first-class architectural requirements — not optional add-ons. The benefit is a compliance and security posture that does not require a second project to achieve.

### 2.2 Azure AI Foundry Hub and Project Architecture

Azure AI Foundry uses a two-level organizational model:

**Hub:** Shared infrastructure layer — managed compute, VNet integration, shared Connections to Azure services (Azure OpenAI, Azure AI Search, Blob Storage), and centralized governance. One Hub spans all environments for the underwriting platform.

**Projects:** Scoped work environments within the Hub — one per environment (dev, staging, prod). Each Project inherits Hub Connections but maintains separate:
- Agent deployments and thread stores
- Prompt Flow evaluation runs and experiment tracking
- Access control (dev engineers cannot access prod Project)
- Model registry entries tagged by environment

```
AI Foundry Hub: underwriting-hub
    ├── Connections (shared):
    │   ├── azure-openai-underwriting      (Azure OpenAI endpoint, Managed Identity auth)
    │   ├── azure-ai-search-underwriting   (Azure AI Search endpoint, Managed Identity auth)
    │   └── azure-sql-underwriting         (Azure SQL connection, Managed Identity auth)
    │
    ├── Project: underwriting-dev
    ├── Project: underwriting-staging
    └── Project: underwriting-prod
```

**Why Connections matter:** AI Foundry Connections are named references to external services that authenticate via Managed Identity — no API keys or connection strings appear in flow code or agent definitions. A Connection named `azure-openai-underwriting` is called by that name from any Prompt Flow node or Agent tool; the platform resolves it to the actual endpoint and token. This is the mechanism that makes the platform credential-free at the application layer.

### 2.3 Platform Architecture Map

```
┌──────────────────────────────────────────────────────────────────────────────┐
│                    AZURE AI FOUNDRY CONTROL PLANE (Hub)                       │
│  Agent Service ─── Model Catalog ─── Prompt Flow ─── Evaluation ─── RAI     │
│  Connections: [Azure OpenAI] [Azure AI Search] [Azure SQL]                   │
└────────────────────────────────────┬─────────────────────────────────────────┘
                                     │
┌────────────────────────────────────▼─────────────────────────────────────────┐
│                           AGENT WORKFORCE LAYER                               │
│                                                                               │
│   DocIntakeBot → PolicyReviewBot → RiskScoringBot → ComplianceBot            │
│        │                                                  │                   │
│        └──── System Nodes: Synthesizer, output_formatter, error_handler      │
│                                                  │                            │
│                                            HumanReviewBot                    │
│                                     (state persisted in Cosmos DB)           │
└────────────────────────────────────┬─────────────────────────────────────────┘
                                     │
          ┌──────────────┬───────────┴──────────┬──────────────────┐
          │              │                       │                  │
┌─────────▼──────┐ ┌─────▼──────────┐ ┌────────▼──────┐ ┌────────▼───────┐
│ Azure OpenAI   │ │ Azure AI Search │ │ Azure SQL      │ │ Cosmos DB      │
│ (GPT-4o PTU +  │ │ (Native Hybrid  │ │ Hyperscale     │ │ (Human review  │
│  Embeddings)   │ │  RAG, built-in  │ │ (Applications, │ │  state + audit │
│                │ │  RRF)           │ │  assessments)  │ │  event log)    │
└────────────────┘ └────────────────┘ └───────────────┘ └────────────────┘

┌────────────────────────────────────────────────────────────────────────────┐
│                         INFRASTRUCTURE LAYER (AKS)                          │
│  Azure Front Door → Application Gateway (WAF_v2) → AKS → Workload Identity │
│  Service Bus Premium · Key Vault · Blob Storage · ACR · App Insights        │
└────────────────────────────────────────────────────────────────────────────┘
```

### 2.4 Lines of Business Supported

| LOB Code | Product | Key Underwriting Complexity |
|----------|---------|---------------------------|
| `term_life` | Term Life | Mortality table lookup, face amount banding |
| `whole_life` | Whole Life | Cash value impact on underwriting class |
| `ul` | Universal Life | Flexible premium — STOLI risk evaluation required |
| `iul` | Indexed Universal Life | Index allocation — same STOLI screening |
| `gul` | Guaranteed Universal Life | No-lapse guarantee riders — strict table rating |
| `vul` | Variable Universal Life | FINRA suitability overlay on underwriting workflow |

---

## 3. Agent Workforce

### 3.1 Orchestration Model: Azure AI Foundry Agent Service

The agent workforce is orchestrated by **Azure AI Foundry Agent Service** — not a free-form agentic loop, and not a custom state machine. Agent Service provides:

- **Agents:** Named AI workers with defined tools, instructions, and model assignments. Each bot (DocIntakeBot, PolicyReviewBot, etc.) is an Agent definition in the AI Foundry Project.
- **Threads:** Durable workflow state containers. A thread holds the full conversation/state history for one underwriting application from intake to output. Thread state is managed by the Agent Service, not by application code.
- **Runs:** An execution of an Agent against a Thread. One underwriting workflow = a sequence of Runs, each corresponding to a bot executing against the same thread.
- **Tool calling:** Each agent exposes custom function tools (external API calls, database queries, rules evaluation). The Agent Service handles tool call dispatch — the agent declares the tool signature; the platform routes the invocation.
- **Human-in-the-loop via thread suspension:** When human review is required, the current run completes with a structured output signaling suspension. The thread ID and full workflow state are persisted to Cosmos DB. A new run is initiated against the same thread only after the reviewer submits a decision through the API. This external state-managed pattern is how Agent Service supports human-in-the-loop without native interrupt primitives.

**Prompt Flow is not the orchestration runtime.** Prompt Flow is used for:
- Deterministic evaluation flows run against the golden dataset in CI
- Structured single-pass document processing flows (document ingestion)
- Visual representation of workflow topology for stakeholder walkthroughs

The stateful, multi-step underwriting workflow with conditional branching, human-in-the-loop suspension, and error recovery is handled by Agent Service.

### 3.2 Workflow State Contract

Every bot reads from and writes to a shared `UnderwritingWorkflowState` object passed through the Agent thread. The state is serialized to Cosmos DB at each significant transition — the Cosmos DB record is the durable checkpoint, not the Agent thread store, which should be treated as volatile.

```python
class UnderwritingWorkflowState(TypedDict):
    # ── Immutable input context ──────────────────────────────────────────────
    run_id:                   str        # Agent Service thread run ID
    thread_id:                str        # Agent Service thread ID (for resume)
    application_id:           str        # Insurance application UUID
    requesting_user_id:       str        # Entra ID object ID
    requesting_user_role:     str        # underwriter | senior_underwriter
    applicant:                dict       # Full applicant profile
    coverage_request:         dict       # Product, face amount, LOB, riders
    line_of_business:         str        # term_life | whole_life | ul | iul | gul | vul

    # ── Workflow control ─────────────────────────────────────────────────────
    current_node:             str
    iteration_count:          int
    errors:                   list[str]  # Append-only across all nodes
    retrieval_degraded:       bool       # Forces human review when True

    # ── PolicyReviewBot outputs ──────────────────────────────────────────────
    retrieval_query:          str
    retrieved_chunks:         list[dict] # Top-8 policy chunks (content + metadata)
    policy_context_summary:   str        # Compressed context for LLM prompt

    # ── RiskScoringBot outputs ───────────────────────────────────────────────
    mib_coded_history:        dict
    rx_check_result:          dict
    health_risk_score:        float
    stoli_risk_flags:         list[str]
    financial_review_result:  dict
    life_history_result:      dict
    ofac_clear:               bool
    composite_risk_score:     float      # 0–100
    risk_flags:               list[str]

    # ── ComplianceBot outputs ─────────────────────────────────────────────────
    rule_results:             list[dict]
    blocker_rules_failed:     bool
    warning_count:            int

    # ── Synthesizer node outputs ──────────────────────────────────────────────
    synthesis_prompt_tokens:  int
    recommendation:           str        # "approve" | "decline" | "refer"
    confidence_score:         float      # 0.0–1.0
    reasoning_narrative:      str
    cited_chunk_ids:          list[str]  # Chunk IDs only — formatter resolves
    underwriting_class:       str | None
    table_rating:             str | None # e.g., "Table 4"
    flat_extra_per_thousand:  float | None
    suggested_conditions:     list[str]

    # ── Human review state ────────────────────────────────────────────────────
    human_review_required:    bool
    human_review_reason:      str
    cosmos_checkpoint_id:     str | None # Cosmos DB document ID for resume
    reviewer_id:              str | None
    reviewer_decision:        str | None
    reviewer_notes:           str | None
    review_completed_at:      str | None

    # ── Failure tracking ──────────────────────────────────────────────────────
    failure_node:             str | None
    failure_reason:           str | None

    # ── Audit trail (append-only) ─────────────────────────────────────────────
    audit_trail:              list[dict]
```

---

### 3.3 DocIntakeBot

**Role:** Intake validation, schema enforcement, and sanctions pre-screening.

**Agent tools:**
- `validate_application_schema(payload)` — Pydantic validation of `ApplicantProfile` and `CoverageRequest`
- `check_lob_active(lob)` — confirms the LOB is supported
- `ofac_screen(name, dob, address)` — sanctions check before any other processing
- `check_face_amount_rules(lob, face_amount)` — mandatory senior underwriter trigger for large face amounts

**OFAC handling (terminal):** If the OFAC service returns a match or is unreachable, the workflow terminates immediately. OFAC unavailability is terminal — not a degraded mode. The application is marked `ofac_terminal` and a human compliance officer is notified via Service Bus alert queue.

**State transitions:**
```
intake_valid → PolicyReviewBot
intake_invalid (schema error) → error_handler (terminal)
ofac_hit → error_handler (terminal, compliance alert)
ofac_service_unavailable → error_handler (terminal)
```

**Orchestration:** Single Agent run, synchronous, no LLM call. Pure deterministic tool invocations. Retry count: 0 on validation failures (always final). OFAC service: 2 retries with 2s, 4s backoff before terminal.

---

### 3.4 PolicyReviewBot

**Role:** Retrieve the relevant policy guidelines and product specifications.

**Agent tools:**
- `build_retrieval_query(applicant, coverage_request)` — constructs a rich semantic query
- `hybrid_search(query, lob, top_n)` — Azure AI Search native hybrid retrieval (single API call)

**Retrieval design:** PolicyReviewBot uses Azure AI Search's **native hybrid search** — a single API call that runs both vector (cosine similarity) and BM25 keyword search internally and fuses results with built-in RRF. This eliminates the need for two separate calls and manual RRF Python code.

```python
results = await search_client.search(
    search_text=query_text,
    vector_queries=[VectorizedQuery(
        vector=query_embedding,          # embedded via Azure OpenAI Connection
        k_nearest_neighbors=20,
        fields="embedding"
    )],
    filter=f"line_of_business eq '{lob}' and is_active eq true",
    search_mode=SearchMode.ANY,          # OR semantics — preserves recall
    query_language="en-us",
    top=8                                # Azure AI Search returns RRF-fused top-8 directly
)
```

The mandatory pre-filter `line_of_business = :lob AND is_active = true` is applied before the ANN search — cross-LOB chunk contamination is treated as a data quality failure, not a degradation.

**Why `SearchMode.ANY`:** Insurance retrieval queries are multi-term. `SearchMode.ALL` (AND semantics) would return zero results for any query term absent from a chunk's exact text — eliminating the recall benefit of BM25. `SearchMode.ANY` (OR semantics, the Azure AI Search default) preserves recall while the vector leg handles semantic precision.

**Degradation design:** If Azure AI Search is unavailable after two retries (1s, 2s), PolicyReviewBot sets `retrieval_degraded = True` and returns an empty chunk list. HumanReviewBot is activated unconditionally when `retrieval_degraded` is True.

**Citation metadata preservation:** Every chunk carries `document_name`, `section_heading`, `effective_date`, `page_number`. The LLM never generates citation strings — it outputs chunk IDs; the output_formatter node resolves them.

**State transitions:**
```
retrieval_successful → RiskScoringBot
retrieval_degraded (after retries) → RiskScoringBot (retrieval_degraded=True, human review forced)
```

---

### 3.5 RiskScoringBot

**Role:** Gather mortality risk signals from external data sources and compute a composite risk score.

**Agent tools (all invoked concurrently via asyncio.gather):**

| Tool | Data Source | Terminal on Failure? |
|------|-------------|----------------------|
| `call_mib(applicant_id)` | MIB coded impairment history | No — degrade |
| `call_rx_check(applicant_id)` | Prescription drug history | No — degrade |
| `call_health_profile(applicant)` | BMI, build chart, family history | No — degrade |
| `call_financial_review(applicant, coverage)` | STOLI risk flags | No — degrade |
| `call_ofac_full(applicant)` | Sanctions match (full data) | **Yes — terminal** |

**STOLI-specific logic:** Financial Review returns a STOLI score (0–100). ComplianceBot applies deterministic thresholds — not the LLM.

**Composite risk score:**
```
composite_risk_score = weighted_average(
    mib_risk_contribution     * 0.35,
    rx_check_contribution     * 0.25,
    health_profile_score      * 0.25,
    financial_review_score    * 0.15
) + modifier(table_triggers)
```
Clamped to 0–100. Score ≥ 85 forces human review independently of confidence threshold.

**Retry matrix:**

| Tool | Max Retries | Delay | On Exhaustion |
|------|-------------|-------|---------------|
| MIB | 2 | 2s, 4s | Mark unavailable, degrade |
| Rx Check | 2 | 2s, 4s | Mark unavailable, degrade |
| Health Profile | 2 | 2s, 4s | Mark unavailable, degrade |
| Financial Review | 2 | 2s, 4s | Mark unavailable, degrade |
| OFAC | 2 | 2s, 4s | Terminal |

**State transitions:**
```
all_tools_complete → ComplianceBot
ofac_unavailable → error_handler (terminal)
partial_scores → ComplianceBot (risk_flags populated, human review if ≥ 2 tools unavailable)
```

---

### 3.6 ComplianceBot

**Role:** Apply the deterministic underwriting rules engine. The LLM does not apply rules — ComplianceBot does.

**Agent tools:**
- `evaluate_eligibility_rules(state)` — applies all active rules for the LOB
- `assign_underwriting_class(risk_scores, rule_results)` — returns class candidate
- `compute_table_rating(composite_risk_score, mib_result)` — table math (each table = 25% mortality multiplier)
- `evaluate_stoli_rules(financial_review_result)` — STOLI threshold enforcement

**Underwriting classes assigned:**
- Preferred Plus | Preferred | Standard Plus | Standard | Substandard (Table Ratings 1–16)

**Blocker rules (automatic decline, Synthesizer not invoked):**
- STOLI financial review score > 90
- Applicant age + term length exceeds product maximum maturity age
- Terminal illness disclosure

**Refer rules (human review mandatory regardless of AI confidence):**
- Composite risk score ≥ 85
- STOLI score 70–89
- MIB coded history: unresolved Category 1 impairment
- Face amount > $2M on applicant age 70+
- Confidence score < 0.72 (set after Synthesizer runs)

**Rule output format:**
```json
{
  "rule_id":     "RULE-UL-007",
  "description": "STOLI risk score exceeds refer threshold",
  "status":      "failed",
  "severity":    "refer",
  "evidence":    "financial_review_score=78, threshold=70",
  "lob":         "ul"
}
```

**State transitions:**
```
blocker_rules_failed → output_formatter (writes decline record, terminal)
refer_rules_triggered → Synthesizer → HumanReviewBot
all_rules_passed → Synthesizer → output_formatter (or HumanReviewBot if confidence low)
```

---

### 3.7 HumanReviewBot

**Role:** Orchestrate the human-in-the-loop workflow via external state persistence. Prompt Flow does not provide a native suspend/resume primitive; this bot implements the pattern externally using Cosmos DB as the workflow state store and Agent Service threads for reviewer interaction.

**Human review triggers:**

| Trigger | Source |
|---------|--------|
| `retrieval_degraded = True` | PolicyReviewBot |
| `composite_risk_score >= 85` | RiskScoringBot |
| STOLI score 70–89 | ComplianceBot |
| Any `refer`-severity rule failed | ComplianceBot |
| `confidence_score < 0.72` | Synthesizer |
| Face amount > $5M (mandatory senior underwriter) | DocIntakeBot |
| MIB Category 1 unresolved impairment | ComplianceBot |

**Human review workflow — external state management pattern:**

```
1. HumanReviewBot receives completed workflow state
   (Synthesizer has already produced partial recommendation, confidence, cited_chunk_ids)

2. Persists full UnderwritingWorkflowState to Cosmos DB:
   Container: human-review-queue
   Partition key: /reviewer_id (or "unassigned" until assigned)
   Document includes:
     application_id, thread_id, run_id, lob,
     human_review_reason, partial_assessment,
     risk_flags, rule_results, composite_risk_score,
     cited_chunks_resolved, confidence_score
   Returns: cosmos_checkpoint_id (stored in workflow state)

   NOTE: Prompt Flow does not checkpoint to Redis or provide native suspend/resume.
   Cosmos DB is the durable checkpoint. The Agent thread is treated as volatile.

3. Sends notification via Service Bus → downstream notification service
   Queue: human-review-notifications
   Payload: { application_id, reviewer_id (or null), lob, reason, cosmos_checkpoint_id }

4. Current Agent Service Run completes (does not hang).
   The application status is set to "pending_human_review" in Azure SQL.
   The API returns this status to polling clients immediately.

5. Reviewer accesses the **reviewer portal** (`frontend/index.html`).
   The portal calls `GET /v1/applications` to list pending cases and
   `GET /v1/applications/{id}/assessment` to load the full assessment view:
   AI recommendation, confidence score, risk scores, rule results, and
   resolved policy citations.
   Reviewer submits decision: POST /v1/applications/{id}/review
     body: { reviewer_decision, reviewer_notes }

6. API handler retrieves cosmos_checkpoint_id from Azure SQL status record.
   Loads UnderwritingWorkflowState from Cosmos DB by checkpoint ID.
   Updates state: reviewer_id, reviewer_decision, reviewer_notes, review_completed_at.

7. API handler initiates a NEW Agent Service Run on the same thread_id.
   The new run receives the updated state as input.
   output_formatter writes the final assessment to Azure SQL.

8. output_formatter record includes:
   - AI partial recommendation (from Synthesizer)
   - Human reviewer's authoritative decision
   - human_override flag if reviewer overrode the AI
   - Full audit trail (AI reasoning + reviewer notes)
```

**Why this pattern:** Agent Service threads persist conversation history but do not provide a native blocking-wait on external input. Representing suspend/resume as two distinct runs against the same thread — with Cosmos DB as the bridge — is the correct pattern for human-in-the-loop workflows in Agent Service. The thread context allows the second run to see the full prior workflow history.

**Human override tracking:** Override rate > 20% in a rolling 24-hour window triggers an Azure Monitor alert to the ML team. This is the most reliable signal for silent model quality degradation.

**Escalation handler:** If no reviewer acts within 24 hours, an Azure Monitor scheduled query rule fires. The escalation handler:
1. Queries Cosmos DB for pending reviews older than 24 hours
2. Publishes an escalation message to Service Bus `human-review-escalations` queue
3. Notification service routes to senior_underwriter via portal alert and email
4. Cosmos DB review record is updated: `assigned_reviewer_id = senior_underwriter_id`

**State transitions:**
```
reviewer_decision_submitted → output_formatter (via new Agent Service Run on same thread)
reviewer_timeout (24h) → escalation_handler → reassign to senior_underwriter
```

---

### 3.8 System Workflow Nodes

These are not autonomous AI agents — they are deterministic processing steps orchestrated by the Agent Service after ComplianceBot or HumanReviewBot completes. They run as custom function tools or inline code within the orchestrating agent run.

**Synthesizer node:**
- Invokes Azure OpenAI GPT-4o (via `azure-openai-underwriting` Connection)
- Input: retrieved_chunks (top-8), applicant profile, rule_results, composite_risk_score
- Output: recommendation, confidence_score, reasoning_narrative, cited_chunk_ids (IDs only)
- The LLM outputs chunk IDs — never citation strings. The output_formatter resolves them.
- Fallback: if GPT-4o returns 429 or 5xx after 1 retry, rule-based fallback synthesizer produces a minimal recommendation from rule_results alone. Always triggers human review.

**output_formatter node:**
- Resolves cited_chunk_ids → full citation strings via Azure SQL JOIN against index metadata
- Citation format: `[{document_name}, §{section_heading}, effective {effective_date}, p.{page_number}]`
- Writes final assessment MERGE INTO Azure SQL (idempotent on re-processing)
- Appends final audit event to Cosmos DB audit-events container
- Exports assessment snapshot to Blob Storage audit container (WORM)

```sql
-- Idempotent final write — Azure SQL T-SQL syntax
MERGE INTO assessments AS target
USING (VALUES (
    @id, @application_id, @run_id, @recommendation,
    @confidence_score, @underwriting_class, @status
)) AS source (
    id, application_id, run_id, recommendation,
    confidence_score, underwriting_class, status
)
ON target.application_id = source.application_id
WHEN MATCHED THEN
    UPDATE SET
        recommendation = source.recommendation,
        confidence_score = source.confidence_score,
        status = source.status
WHEN NOT MATCHED THEN
    INSERT (id, application_id, run_id, recommendation, confidence_score, underwriting_class, status)
    VALUES (source.id, source.application_id, source.run_id, source.recommendation,
            source.confidence_score, source.underwriting_class, source.status);
```

**error_handler node:**
- Classifies exceptions into named categories: `database_unavailable`, `external_api_unavailable`, `llm_unavailable`, `validation_failed`, `ofac_hit`, `stoli_terminal`, `unknown`
- Persists partial state to Azure SQL `failure_node`, `failure_reason`, `partial_results` columns
- Maximum iteration guard: if `iteration_count >= MAX_WORKFLOW_ITERATIONS` (default 3), routes to terminal
- Raw exceptions are never persisted — classified strings only

---

### 3.9 Complete Workflow Graph

```
DocIntakeBot [Agent run 1]
    │
    ├─ [ofac_hit / schema_invalid] → error_handler → terminate
    │
    ▼
PolicyReviewBot [Agent run 2 — Azure AI Search native hybrid, SearchMode.ANY]
    │
    ├─ [search_unavailable] → set retrieval_degraded=True, continue
    │
    ▼
RiskScoringBot [Agent run 3 — asyncio.gather, all 5 tools concurrently]
    │
    ├─ [ofac_unavailable] → error_handler → terminate
    ├─ [partial_tool_failures] → continue (risk_flags populated)
    │
    ▼
ComplianceBot [Agent run 4 — deterministic rules, no LLM]
    │
    ├─ [blocker_rules_failed] → output_formatter (decline) → terminate
    │
    ▼
Synthesizer [system node — GPT-4o via Azure OpenAI Connection]
    │
    ├─ [api_unavailable after 1 retry] → fallback_synthesizer (rule-based) → HumanReviewBot
    │
    ▼
output_formatter [system node — resolves citations, MERGE INTO Azure SQL]
    │
    └─ [human_review_required] → HumanReviewBot [Agent run 5]
                                      │
                                      └─ persist to Cosmos DB
                                         complete current run
                                         await external reviewer action
                                         resume via new Agent run on same thread
```

**Maximum iteration guard:**
```python
if state["iteration_count"] >= MAX_WORKFLOW_ITERATIONS:  # default: 3
    return "error_handler"   # terminal
```

---

## 4. Data Layer

### 4.1 Azure Blob Storage — Document Repository

**Two containers:**

| Container | Contents | Access Pattern | Retention |
|-----------|----------|----------------|-----------|
| `documents` | Raw policy PDF, DOCX, TXT | Write-once on ingest; read by Document Intelligence | 7 years |
| `audit` | Immutable decision records, assessment exports | Write-once, read-rarely | 7 years (NAIC WORM) |

**Immutability:** The `audit` container has an Azure Blob Storage immutability policy (WORM, Compliance mode, 7-year retention). Once written, audit records cannot be modified or deleted even by subscription admins.

**Access control — valid Azure built-in roles only:**

| Service | Container | Azure Built-in Role |
|---------|-----------|-------------------|
| `document-ingestion` MI | `documents` | `Storage Blob Data Contributor` |
| `document-ingestion` MI | `audit` | `Storage Blob Data Contributor` |
| `underwriting-agent` MI | `documents` | `Storage Blob Data Reader` |

No service holds `Storage Blob Data Owner`. There is no Azure built-in role named `Storage Blob Data Writer` — this role does not exist.

**Ingestion trigger:** Blob upload → Azure Event Grid → Service Bus queue `document-ingestion-queue`.

---

### 4.2 Azure Document Intelligence — Document Parsing

Azure Document Intelligence (formerly Form Recognizer) provides managed OCR and layout extraction.

**Why Document Intelligence over pdfplumber / python-docx:**
- Handles scanned documents (OCR) and digitally-born PDFs with the same API
- Extracts table structure and layout elements across multi-column policy documents
- Preserves logical reading order; returns paragraph-level bounding boxes + section headings

**Ingestion pipeline:**
```
Blob Storage upload
    │
    ▼
Document Intelligence Layout API (async, returns markdown-structured text with headings)
    │
    ▼
Section-aware chunker (RecursiveCharacterTextSplitter)
  ├── Chunk size: 400 tokens (tiktoken cl100k_base)
  ├── Overlap: 50 tokens
  ├── Separators: ["\n## ", "\n### ", "\n\n", "\n", ". ", " "]
  └── Minimum chunk: 50 tokens (sub-minimum fragments discarded)
    │
    ▼
Embed (Azure OpenAI text-embedding-3-small via Connection, batch_size=100)
    │
    ▼
Upsert to Azure AI Search index
(MERGE semantics — upload or merge documents by key field)
```

**Why 400-token chunks:** Insurance clauses reference each other densely. At 512+ tokens, a chunk embeds too much context, reducing retrieval precision. At 256 tokens, individual clauses fragment. 400 tokens is the validated sweet spot for legal/regulatory documents.

---

### 4.3 Azure AI Search — Policy Knowledge Index

Azure AI Search is the retrieval backbone for PolicyReviewBot. It handles both vector and keyword search natively, eliminating a separate full-text search infrastructure.

**Index schema:**

```json
{
  "name": "policy-chunks",
  "fields": [
    { "name": "id",               "type": "Edm.String",               "key": true,     "filterable": true },
    { "name": "document_id",      "type": "Edm.String",               "filterable": true },
    { "name": "chunk_index",      "type": "Edm.Int32",                "sortable": true },
    { "name": "content",          "type": "Edm.String",               "searchable": true, "analyzer": "en.lucene" },
    { "name": "embedding",        "type": "Collection(Edm.Single)",   "dimensions": 1536, "vectorSearchProfile": "hnsw-cosine" },
    { "name": "document_name",    "type": "Edm.String",               "filterable": true, "facetable": true },
    { "name": "line_of_business", "type": "Edm.String",               "filterable": true, "facetable": true },
    { "name": "policy_version",   "type": "Edm.String",               "filterable": true },
    { "name": "effective_date",   "type": "Edm.DateTimeOffset",       "filterable": true, "sortable": true },
    { "name": "section_heading",  "type": "Edm.String",               "filterable": true },
    { "name": "page_number",      "type": "Edm.Int32" },
    { "name": "is_active",        "type": "Edm.Boolean",              "filterable": true }
  ],
  "vectorSearch": {
    "algorithms": [{ "name": "hnsw-config", "kind": "hnsw", "parameters": { "m": 16, "efConstruction": 64, "metric": "cosine" } }],
    "profiles": [{ "name": "hnsw-cosine", "algorithm": "hnsw-config" }]
  },
  "semantic": {
    "configurations": [{ "name": "policy-semantic", "prioritizedFields": { "contentFields": [{ "fieldName": "content" }] } }]
  }
}
```

**Native hybrid search (single API call, built-in RRF):**

```python
# Single call — Azure AI Search runs vector + BM25 internally, fuses with built-in RRF
results = await search_client.search(
    search_text=query_text,
    vector_queries=[VectorizedQuery(
        vector=query_embedding,        # from Azure OpenAI Connection
        k_nearest_neighbors=20,
        fields="embedding"
    )],
    filter=f"line_of_business eq '{lob}' and is_active eq true",
    search_mode=SearchMode.ANY,        # OR semantics: preserves recall for multi-term queries
    query_language="en-us",
    top=8                              # Azure AI Search returns RRF-fused top-8 directly
)
# No manual Python RRF code required — the service handles fusion
top_8_chunks = [r for r in results]
```

**Why native hybrid over two separate calls:** Azure AI Search's hybrid search runs both legs in a single server-side request with optimized internal RRF fusion. Two separate asyncio.gather calls require manual RRF Python code and two network round trips. The native approach reduces latency, eliminates custom fusion code, and uses the platform's optimized implementation.

**Why `SearchMode.ANY` (not `SearchMode.ALL`):** `ALL` requires every query term to appear in the document (AND semantics). Multi-term retrieval queries against legal documents would produce zero results for terms absent from any individual chunk. `ANY` (OR semantics, the Azure AI Search default) preserves recall; the vector leg provides semantic precision.

**Why Azure AI Search over standalone vector database:** Integrated BM25 eliminates a separate PostgreSQL FTS query. Managed HNSW index with no manual `CREATE INDEX` operations. SOC 2 Type II, ISO 27001, HIPAA BAA available — single compliance boundary for retrieval. Native Azure OpenAI Connection for integrated vectorization.

---

### 4.4 Azure SQL Database — Application and Assessment Records

**Azure SQL Hyperscale** (production) / General Purpose (dev/staging) stores all transactional application data. Azure SQL is the single relational database for this platform — there is no PostgreSQL in this architecture.

**Schema (T-SQL):**

```sql
-- Insurance applications
CREATE TABLE underwriting_applications (
    id                UNIQUEIDENTIFIER PRIMARY KEY DEFAULT NEWID(),
    trace_id          VARCHAR(64)     NOT NULL,
    applicant_data    NVARCHAR(MAX)   NOT NULL,   -- JSON: ApplicantProfile
    coverage_request  NVARCHAR(MAX)   NOT NULL,   -- JSON: CoverageRequest
    line_of_business  VARCHAR(50)     NOT NULL,
    submitted_by      VARCHAR(256)    NOT NULL,   -- Entra ID UPN
    submitted_at      DATETIMEOFFSET  NOT NULL DEFAULT GETUTCDATE(),
    status            VARCHAR(30)     NOT NULL DEFAULT 'queued'
);

-- Final assessment records
CREATE TABLE assessments (
    id                     UNIQUEIDENTIFIER PRIMARY KEY DEFAULT NEWID(),
    application_id         UNIQUEIDENTIFIER NOT NULL REFERENCES underwriting_applications(id),
    run_id                 VARCHAR(64)      NOT NULL,
    thread_id              VARCHAR(128),             -- Agent Service thread ID
    recommendation         VARCHAR(20),              -- approve | decline | refer
    confidence_score       DECIMAL(5,4),
    underwriting_class     VARCHAR(50),
    table_rating           VARCHAR(20),
    flat_extra_per_thousand DECIMAL(10,2),
    reasoning_narrative    NVARCHAR(MAX),
    cited_chunk_ids        NVARCHAR(MAX),            -- JSON array of chunk IDs
    cited_chunks_resolved  NVARCHAR(MAX),            -- JSON array of full citation objects
    rule_results           NVARCHAR(MAX),            -- JSON: ComplianceBot output
    risk_scores            NVARCHAR(MAX),            -- JSON: RiskScoringBot output
    human_review_required  BIT              NOT NULL DEFAULT 0,
    human_override         BIT              NOT NULL DEFAULT 0,
    reviewer_id            VARCHAR(256),
    reviewer_decision      VARCHAR(20),
    reviewer_notes         NVARCHAR(MAX),
    cosmos_checkpoint_id   VARCHAR(256),             -- Cosmos DB state reference for resume
    status                 VARCHAR(30)      NOT NULL,
    failure_node           VARCHAR(100),
    failure_reason         VARCHAR(200),
    partial_results        NVARCHAR(MAX),            -- Preserved on failure for audit
    audit_trail            NVARCHAR(MAX),            -- JSON array of timestamped events
    created_at             DATETIMEOFFSET   NOT NULL DEFAULT GETUTCDATE(),
    completed_at           DATETIMEOFFSET
);

-- JSON_VALUE indexes for frequently filtered columns
CREATE INDEX idx_assessments_lob
    ON assessments (status, created_at DESC);

CREATE INDEX idx_assessments_application
    ON assessments (application_id, status);
```

**Why Azure SQL (not Cosmos DB) for assessments:** Assessment records require ACID consistency on the final write — all fields or none. They need GROUP BY queries for reporting (override rates by LOB, table rating distribution). Cosmos DB's eventual consistency model is inappropriate for the authoritative record of a regulated decision.

**Connection pool (pyodbc driver for Azure SQL):**
```python
# SQLAlchemy with Azure SQL — mssql+pyodbc driver
engine = create_async_engine(
    "mssql+aioodbc:///?odbc_connect=...",
    pool_pre_ping=True,     # validates connection before use
    pool_recycle=1800,      # recycle connections every 30 minutes
    pool_size=10,
    max_overflow=5
)
```

---

### 4.5 Cosmos DB — Human Review Queue and Audit Event Log

**Two containers:**

| Container | Partition Key | Use |
|-----------|---------------|-----|
| `human-review-queue` | `/reviewer_id` | HumanReviewBot state, pending assignments, completions |
| `audit-events` | `/application_id` | Append-only event stream per application |

**Why `/reviewer_id` as the partition key for `human-review-queue`:** The primary access pattern is "fetch all pending cases assigned to reviewer X." Partitioning by `/reviewer_id` makes this a single-partition read — the most efficient Cosmos DB query. Partitioning by `/line_of_business` (the prior design) would scatter one reviewer's queue across multiple partitions, requiring an expensive cross-partition fan-out query for every reviewer dashboard load.

Unassigned cases use a synthetic partition key `"unassigned"` until assigned to a reviewer.

**Why Cosmos DB for human review state:**
- Review queue items are semi-structured and schema-evolves (reviewer specialty, risk tolerance tags grow over time). Cosmos DB's schemaless model handles this without Azure SQL schema migrations.
- Serverless tier is cost-efficient for the sparse write pattern (one document per review).
- Multi-region write capability provides the HA profile for non-transactional review state.

**Why Cosmos DB for audit events:**
- Write-heavy, read-rarely, naturally partitioned by `application_id`
- Append semantics — documents are immutable once written
- Serverless tier: cost scales to zero between audit requests, unlike Azure SQL always-on compute

**Why Azure SQL rows are mutable by default:** SQL rows can be updated or deleted by privileged accounts. Audit events stored in Cosmos DB with a backup policy and Blob Storage export to WORM enforce immutability at the infrastructure level.

---

### 4.6 Azure Databricks — Analytics and Feature Engineering

**Used for batch purposes only — not real-time inference:**

**1. Historical underwriting analytics:**
- Reads assessment records from Azure SQL
- Computes: approval rates by LOB, table rating distribution, human override rate trends
- Outputs summary tables to Azure ML for model training inputs

**2. Golden dataset generation:**
- Exports historical labeled cases for the evaluation dataset
- PII masking applied before export: `applicant.ssn`, `applicant.dob`, `applicant.address` are tokenized using Azure Key Vault-backed format-preserving encryption

**3. Embedding drift detection:**
- Re-embeds a sample of policy chunks periodically
- Compares cosine similarity distribution to baseline
- Alerts when drift exceeds threshold — signals that the embedding model has changed and the index needs re-ingestion

---

### 4.7 Private Endpoint Subnet Strategy

The VNet design includes a dedicated private endpoint subnet to avoid exhausting the AKS node subnet and to isolate private endpoint DNS resolution:

```
VNet: 10.0.0.0/16
├── public           (10.0.1.0/24) — Application Gateway (public subnet required by AGIC)
├── aks-nodes        (10.0.2.0/24) — AKS node VMs + pods (private, NAT Gateway for egress)
├── data             (10.0.3.0/24) — Azure SQL, Azure Cache for Redis (no internet route)
└── private-endpoints (10.0.4.0/24) — Private endpoints for Azure OpenAI, Azure AI Search,
                                        Cosmos DB, Key Vault, Service Bus, Blob Storage, ACR
```

Each private endpoint consumes one IP address from the subnet. Private DNS zones are linked to the VNet for name resolution within the cluster. AKS pods resolve Azure service FQDNs (e.g., `underwriting-aoai.openai.azure.com`) to private IP addresses — no public internet egress required for LLM inference or search.

---

## 5. AI Layer

### 5.1 Azure OpenAI — Model Endpoints

All LLM and embedding calls go through **Azure OpenAI** via AI Foundry Connections. No API key appears in application code.

**Why Azure OpenAI (not public OpenAI API):**
- Operates under Microsoft's enterprise DPA — same compliance boundary as the Azure subscription
- Data submitted is not used for model training by default
- Accessible via private endpoint — no public internet egress from AKS pods
- Separate quota pool per deployment — underwriting capacity not shared with other tools
- Content filtering is configurable per deployment (see below)

**Deployed models:**

| Deployment Name | Model | Use | Quota Tier |
|-----------------|-------|-----|-----------|
| `gpt4o-underwriting` | GPT-4o | Synthesis, faithfulness evaluation | PTU (provisioned throughput) |
| `embedding-underwriting` | text-embedding-3-small | Policy chunk embedding, query embedding | Standard (pay-per-token) |
| `gpt4o-mini-eval` | GPT-4o-mini | LLM-as-judge faithfulness evaluator in CI | Standard |

**Why PTU for the synthesis deployment:** The underwriting workflow has predictable, bursty throughput — submissions spike at 9–11am and 2–4pm. PTU guarantees consistent latency at a fixed hourly cost. Standard pay-per-token would be cheaper at low utilization but unpredictable at peak — unacceptable for a p95 ≤ 45s SLA.

**PTU and 429 behavior:** PTU deployments return 429s when instantaneous requests exceed the provisioned capacity window — not the same as Standard tier rate limiting. If PTU 429s occur systematically, the correct response is to increase PTU allocation, not rely on a circuit breaker. A circuit breaker is appropriate for transient 5xx errors (model endpoint unavailability). For 429s under a correctly sized PTU, the circuit breaker should activate latency-based backpressure (request queuing when p95 latency > 10s) rather than treating 429s like transient failures.

**Why text-embedding-3-small (not text-embedding-3-large):**
- $0.02 per 1M tokens — 200K-chunk corpus costs ~$1.60 to embed
- 1536 dimensions — fits Azure AI Search HNSW without excessive memory overhead
- Matryoshka dimension reduction supported (compressible to 256 dims if needed)
- Single Azure OpenAI endpoint — one Connection, one DPA, one API key rotation policy

**Azure OpenAI Content Filtering — configuration required:**
Azure OpenAI applies content filtering by default (hate, self-harm, sexual, violence categories). The synthesis deployment (`gpt4o-underwriting`) processes medical terminology from MIB coded history and Rx Check data — clinical descriptions of conditions (e.g., "suicidal ideation in psychiatric history") may trigger false-positive content filter blocks in the default configuration.

Required: Request a custom content filter configuration for the `gpt4o-underwriting` deployment through the Azure OpenAI Studio or via API:
- Set clinical/medical context exception for the synthesis deployment
- Keep default filters active for the evaluation deployment (`gpt4o-mini-eval`)
- Document the exception in the platform's security review as a justified configuration

---

### 5.2 Azure AI Foundry Model Catalog

Models available within the Foundry workspace beyond GPT-4o:

| Model | Potential Use |
|-------|--------------|
| Phi-4 | Fine-tuned model for low-complexity cases (term life, standard approval) — deployable on-cluster, lower cost |
| Mistral Large | Alternative synthesis model for A/B evaluation in the eval harness |
| Cohere Rerank | Cross-encoder reranking as an optional third pass after native hybrid RRF |
| Azure AI Content Safety | PII detection before Application Insights trace export |

**Foundry workspace integration:** All model deployments, evaluations, and fine-tuning jobs are managed within the AI Foundry Project. The Connections layer abstracts the endpoint — switching from GPT-4o to Phi-4 for eligible cases is a Connection configuration change, not a code change.

---

### 5.3 Prompt Flow — Evaluation and Deterministic Flows

**What Prompt Flow is used for in this platform:**
- Running deterministic evaluation flows against the golden dataset in CI
- Document ingestion flow (linear: parse → chunk → embed → index)
- Visual representation of workflow topology for stakeholder walkthroughs

**What Prompt Flow is NOT used for:**
- The stateful underwriting workflow (handled by Agent Service)
- Human-in-the-loop suspend/resume (no native primitive; handled by Cosmos DB + Agent threads)
- Workflow checkpointing (Prompt Flow does not checkpoint to Redis or any external store natively)

**Prompt Flow validates flow connectivity, not type safety.** Prompt Flow confirms that node input/output ports are wired up correctly at flow submission time. It does not perform compile-time type checking of Python node function signatures. Type safety is enforced by:
- `mypy` in strict mode on all node functions
- Pydantic validators on all inter-node data contracts
- These tools run in the `app-ci.yml` pipeline before any Prompt Flow execution

**Prompt Flow deployment for CI evaluation:**
```
# CI evaluation run (not production serving)
promptflow run \
  --flow evals/underwriting-eval-flow \
  --data evals/datasets/golden_cases.json \
  --column-mapping application_id='${data.input.application_id}' \
  --environment-variables AZURE_OPENAI_CONNECTION=azure-openai-underwriting
```

Results are submitted to Azure ML experiment tracking as evaluation runs — not to LangSmith.

---

### 5.4 Evaluation Framework

**Two evaluation modes:**

#### Offline Evaluation (CI Gate)

Runs on every pull request that touches agent code. Blocks merge on threshold failure.

```
PR opened → app-ci.yml
    │
    ├─ ruff lint → mypy → pytest unit → pytest integration
    │
    └─ Prompt Flow evaluation job (Azure ML compute):
           dataset: evals/datasets/golden_cases.json (50 cases, all 6 LOBs)
           flow: evals/underwriting-eval-flow
           evaluators: [recommendation_accuracy, faithfulness, rule_coverage,
                        citation_precision, p95_latency]
           results → Azure ML experiment: ci-underwriting-evals
                   → Application Insights custom events (CI trace)
```

**Golden dataset composition:**
- 50 labeled cases, all six LOBs, distribution: 40% approve / 30% decline / 30% refer
- Required edge cases: OFAC hit, STOLI decline, Table 4 referral, blocker rule failure, low-confidence synthesis, retrieval degradation

#### Online Evaluation (Production Monitoring)

Continuous sampling of production traces. Does not block merges — triggers alerts.

| Signal | Source | Alert Threshold |
|--------|--------|----------------|
| Recommendation accuracy (vs human override labels) | Azure SQL `human_override` flag + Azure Monitor | < 85% rolling 1h |
| Human override rate | Azure SQL daily query | > 20% in 24h |
| p95 end-to-end latency | Application Insights | > 45s |
| Faithfulness (LLM-as-judge sample, 5% of production runs) | Azure ML online evaluation job | < 0.75 |

**Tracing in production:** All Agent Service runs emit telemetry to **Azure Monitor Application Insights** — not LangSmith. Each run produces spans with: input state, output state, tool calls, token usage, latency. Prompt Flow evaluation runs produce experiment records in Azure ML. No LangChain or LangSmith dependency exists in this platform.

#### Evaluator Thresholds

| Evaluator | Measures | Pass Threshold | CI Behavior |
|-----------|----------|----------------|-------------|
| `recommendation_accuracy` | Exact match on `recommendation` | ≥ 90% | Block merge |
| `faithfulness` | LLM-as-judge: narrative grounded in retrieved chunks | ≥ 0.80 | Block merge |
| `rule_coverage` | All `rules_that_must_pass` in output | 100% | Block merge |
| `citation_precision` | % of cited chunks relevant to decision | ≥ 0.75 | Warning only |
| `p95_latency` | 95th percentile end-to-end | ≤ 45s | Warning only |

---

### 5.5 Fine-Tuning and Post-Training Optimization

Fine-tuning is deferred to v2. At launch the system achieves ≥ 90% accuracy via retrieval-augmented prompting. Fine-tuning triggers:
- Golden dataset grows to ≥ 500 cases (current: 50)
- Systematic retrieval failures show recurring insurance jargon gaps
- Token cost optimization becomes a business requirement

**Post-training options via Azure AI Foundry:**
- **Distillation:** GPT-4o outputs as teacher labels → train Phi-4 for low-complexity cases
- **DPO from override signals:** Human override decisions exported as preference pairs
- **LoRA adapters:** Fine-tune attention layers on insurance terminology — cheaper than full fine-tune

**Azure ML training pipeline:**
- Jobs submitted to Azure ML managed GPU compute (auto-scale)
- Model artifacts registered in Azure ML model registry with version tag + eval metrics
- Promotion gate: model must pass the same golden dataset CI evaluation before production

---

## 6. Governance Layer

### 6.1 Responsible AI — Evaluation-Time Analysis

Azure AI Foundry's Responsible AI dashboard is an **evaluation-time analysis tool** — it analyzes a model snapshot or evaluation dataset, not live inference traffic. It is run as part of the model release review process, not as a real-time production monitor.

**When the RAI dashboard is run:**
- On every model release (before promotion from staging to prod)
- Quarterly as a standing governance review
- Whenever the human override rate alert triggers a deeper quality investigation

**Dimensions analyzed at evaluation time:**

**Fairness:**
- Recommendation distribution by applicant demographic group (age band, gender — where legally permitted)
- Table rating distribution across demographic groups — disparate impact detection
- If approval rate disparity across protected classes exceeds statistical thresholds, the model update is blocked

**Groundedness:**
- Faithfulness evaluator scores: does the reasoning narrative make claims supported by retrieved chunks?
- Groundedness below 0.80 blocks the model release (same threshold as CI gate)

**Explainability:**
- Every assessment produces: retrieved policy chunks (verbatim), per-rule evaluation results, composite risk score breakdown, confidence score
- Citations are resolver-produced, not LLM-generated — no hallucinated citations

**Content Safety:**
- Azure AI Content Safety scans synthesis outputs before writing to the assessment record
- Blocks PII generated by the LLM (SSN patterns, verbatim address repetition)
- Custom blocklist for insurance-specific sensitive terms

**For real-time production fairness monitoring:** Azure Monitor custom metrics track recommendation distribution by LOB and risk band over rolling 24-hour windows. A skew alert fires if approval rate for any LOB deviates > 15% from the 30-day baseline.

---

### 6.2 Auditability

Every application generates an immutable audit trail in Cosmos DB `audit-events` and exported to Blob Storage `audit` container (WORM, 7-year).

**Audit event schema:**
```json
[
  { "event": "application_submitted",  "timestamp": "...", "user_id": "entra-sub-xxxx", "application_id": "uuid", "thread_id": "uuid" },
  { "event": "ofac_cleared",           "timestamp": "...", "node": "DocIntakeBot",     "duration_ms": 234 },
  { "event": "policy_chunks_retrieved","timestamp": "...", "node": "PolicyReviewBot",  "chunks_retrieved": 8, "retrieval_degraded": false, "search_type": "native_hybrid_rrf" },
  { "event": "risk_scoring_completed", "timestamp": "...", "node": "RiskScoringBot",   "composite_risk_score": 42.5, "tools_unavailable": [] },
  { "event": "rules_evaluated",        "timestamp": "...", "node": "ComplianceBot",    "rules_evaluated": 18, "blocker_rules_failed": false, "refer_rules_triggered": 0 },
  { "event": "synthesis_completed",    "timestamp": "...", "node": "Synthesizer",      "recommendation": "approve", "confidence_score": 0.91, "model": "gpt-4o", "prompt_tokens": 4812 },
  { "event": "assessment_written",     "timestamp": "...", "node": "output_formatter", "assessment_id": "uuid", "cited_chunks": 3 }
]
```

**Raw exceptions never stored.** `failure_reason` is always a classified string: `database_unavailable`, `external_api_unavailable`, `llm_unavailable`, `validation_failed`, `ofac_hit`, `stoli_terminal`, `unknown`.

---

### 6.3 Azure Entra ID — Identity

```
Underwriter → Okta (IdP) → Entra ID (federated external IdP)
                                │
                           Entra ID issues JWT (RS256)
                                │
                     underwriting-api validates JWT:
                       ├─ JWKS endpoint: Entra ID JWKS URI
                       ├─ Audience: api://underwriting
                       ├─ Algorithm: RS256
                       └─ JWKS cached in Azure Cache for Redis (TTL: 1h)
```

**Platform service identities:** Each AKS workload runs as a **User-Assigned Managed Identity** federated via AKS Workload Identity. The Federated Identity Credential links each Managed Identity to an exact Kubernetes ServiceAccount (namespace + name):

```
Subject: system:serviceaccount:underwriting:underwriting-agent
Identity: underwriting-agent-mi → Key Vault Secrets User + Storage Blob Data Reader
```

**Why User-Assigned (not System-Assigned) Managed Identity:** System-Assigned identities scope to the AKS node — a compromised pod could assume permissions of all other pods on that node. User-Assigned + Workload Identity scopes to the pod level.

---

### 6.4 RBAC

**Application RBAC (FastAPI `Depends` per route — not middleware):**

| Role | Who | Allowed Operations |
|------|-----|-------------------|
| `underwriter` | Line underwriters | Submit, poll, view own assessments |
| `senior_underwriter` | Senior underwriters | All underwriter ops + override decisions, view all |
| `compliance_officer` | Compliance team | Read-only, audit trail export |
| `platform_admin` | MLOps team | Admin endpoints, eval trigger, document ingestion |

**Azure RBAC (infrastructure — valid built-in roles only):**

| Principal | Scope | Azure Built-in Role |
|-----------|-------|---------------------|
| `underwriting-api` MI | Key Vault | Key Vault Secrets User |
| `underwriting-agent` MI | Key Vault | Key Vault Secrets User |
| `underwriting-agent` MI | Blob `documents` | Storage Blob Data Reader |
| `document-ingestion` MI | Key Vault | Key Vault Secrets User |
| `document-ingestion` MI | Blob `documents` + `audit` | Storage Blob Data Contributor |
| `external-secrets-operator` MI | Key Vault (env prefix) | Key Vault Secrets User |
| `agic` MI | Application Gateway resource | Contributor |
| GitHub Actions SP (staging) | Resource Group | Contributor (non-prod) |
| GitHub Actions SP (prod) | Resource Group | Contributor (prod, manual approval) |

---

### 6.5 PII Handling

**PII fields:** SSN, date of birth, full address.

**Masking at three boundaries:**
1. **Before Application Insights / Azure ML trace export:** Custom callback redacts `applicant.ssn`, `applicant.dob`, `applicant.address` before any span leaves the application process.
2. **Before Databricks analytics export:** Format-preserving encryption (Azure Key Vault-backed) tokenizes PII. Tokens preserve statistical properties (age bands, region) without raw values.
3. **In structured logs:** Logs contain `application_id` UUID only — never name, SSN, or DOB. Log queries join against the secure store when raw data is needed for investigation.

---

## 7. Infrastructure Layer

### 7.1 Traffic Routing: Front Door → Application Gateway → AKS

```
Internet
    │
    ▼
Azure Front Door (global CDN + WAF, anycast routing to nearest PoP)
    │  WAF: OWASP 3.2 rule set, DDoS Protection (L3/L4 network layer)
    │  TLS terminates at Front Door PoP
    │  Front Door → Application Gateway: HTTPS re-encryption (end-to-end TLS)
    │  Protocol: HTTPS with Application Gateway's certificate
    │
    ▼
Azure Application Gateway (WAF_v2 SKU, regional, per-environment)
    │  WAF: OWASP 3.2 rule set (L7 inspection at regional level)
    │  Receives HTTPS from Front Door — SSL offload applies to AKS backend only
    │  Managed by: AGIC (Application Gateway Ingress Controller)
    │
    ▼
Kubernetes Ingress (ingressClassName: azure/application-gateway)
    │
    ├─ /v1/*    → underwriting-api Service :8000 → Pods (HPA: 2–10)
    └─ /health  → underwriting-api Service :8000 (AGIC health probe target)
```

**TLS chain — full explanation:**
1. **Front Door → Client:** TLS terminates at the Front Door PoP. Client sees Front Door's managed certificate.
2. **Front Door → Application Gateway:** Front Door re-encrypts traffic to the Application Gateway using a separate TLS connection. The Application Gateway must have a certificate (Azure-managed or imported) for this backend HTTPS connection. Traffic is encrypted on the Azure backbone — no plaintext hop between Front Door and App Gateway.
3. **Application Gateway → AKS pods:** SSL offload at App Gateway. AKS pods receive plain HTTP from the Application Gateway's backend pool. This is the standard AGIC pattern and is acceptable — traffic never leaves the VNet at this hop.

**Why two WAF layers (Front Door + Application Gateway):**
- Front Door WAF provides global DDoS protection and blocks L7 attacks at the CDN edge — reducing traffic volume before it reaches the regional resource
- Application Gateway WAF provides AGIC-managed regional enforcement with AKS-aware health probe integration
- Trade-off: dual WAF adds processing cost and requires rule synchronization between both policies. Duplicate WAF rules should be avoided to prevent false-positive rate doubling. Use Front Door WAF for bot management and geo-restrictions; use Application Gateway WAF for request size limits and region-specific rule sets.

**Internal service communication (ClusterIP — not reachable from internet):**
```
underwriting-api  → Azure Cache for Redis (JWKS cache + task queue)
underwriting-api  → Azure Service Bus Premium (task queue publish)
underwriting-agent → Azure AI Search (private endpoint in 10.0.4.0/24)
underwriting-agent → Azure OpenAI (private endpoint in 10.0.4.0/24)
underwriting-agent → Azure SQL (private endpoint in 10.0.4.0/24)
underwriting-agent → mock-services :8003 (dev/staging only)
document-ingestion → Blob Storage (Workload Identity, private endpoint)
```

---

### 7.2 Azure Kubernetes Service (AKS)

**Cluster configuration:**

| Property | Value |
|----------|-------|
| Kubernetes version | 1.30 |
| OIDC issuer | Enabled (required for Workload Identity) |
| Workload Identity add-on | Enabled |
| AGIC add-on | Enabled |
| Azure Monitor Container Insights | Enabled |
| Node OS | Azure Linux (formerly CBL-Mariner) |
| Upgrade policy | Automatic patch; manual minor with PDB protection |

**Node pools:**

| Pool | VM SKU | Count | Role |
|------|--------|-------|------|
| `system` | Standard_D2s_v3 | 2 (fixed) | AKS system pods, AGIC, cert-manager, ESO, Reloader |
| `application` | Standard_D4s_v3 | 2–6 (autoscale) | underwriting-api, underwriting-agent, document-ingestion |

**Zone redundancy:** Both node pools span availability zones 1, 2, 3. Azure SQL Hyperscale has zone-redundant replicas. Redis Premium tier has replication enabled.

**Service-level Kubernetes configuration:**

| Service | Replicas | Scale Trigger | PDB | terminationGracePeriod |
|---------|----------|--------------|-----|------------------------|
| `underwriting-api` | 2–10 | CPU 70% (HPA) | maxUnavailable: 1 | 30s |
| `underwriting-agent` | 2–4 | Service Bus queue depth (KEDA) | maxUnavailable: 1 | 120s |
| `document-ingestion` | 1–3 | Service Bus queue depth (KEDA) | maxUnavailable: 1 | 60s |

**KEDA — Service Bus scaler (not Redis):**

The `underwriting-agent` consumes from Azure Service Bus Premium queue `underwriting-task-queue`. KEDA uses the Azure Service Bus scaler to match replica count to queue depth:

```yaml
apiVersion: keda.sh/v1alpha1
kind: ScaledObject
metadata:
  name: underwriting-agent-scaler
  namespace: underwriting
spec:
  scaleTargetRef:
    name: underwriting-agent
  minReplicaCount: 2
  maxReplicaCount: 4
  triggers:
    - type: azure-servicebus
      metadata:
        queueName: underwriting-task-queue
        namespace: underwriting-{env}-sb
        messageCount: "5"       # scale up when more than 5 messages per replica
      authenticationRef:
        name: keda-servicebus-auth  # uses Workload Identity, no connection string
```

**Why Service Bus scaler (not Redis):** The production task queue is Azure Service Bus Premium. KEDA scaling on Redis queue depth would read zero (or stale) depth if the authoritative queue is Service Bus. Scaling on Redis would under-provision the agent during actual Service Bus backlog buildup. KEDA's Service Bus scaler reads the actual queue message count directly.

---

### 7.3 Azure Service Bus Premium — Reliable Task Queue

**Why Premium tier (not Standard):**
- **Zone redundancy:** Service Bus Standard tier has no zone redundancy guarantees — an AZ failure can take down a Standard namespace. **Service Bus Premium is zone-redundant by default** — message delivery continues across AZ failures.
- **Geo-disaster recovery:** Premium tier provides active geo-redundancy via the Service Bus Geo-Disaster Recovery pairing feature. Standard tier has no equivalent.
- **VNET integration:** Premium tier supports VNET service endpoints and private link — required for the private endpoint subnet strategy in this architecture. Standard tier is a shared multi-tenant service with no private networking.
- **Larger message size:** Premium supports up to 100MB messages; Standard is limited to 256KB.

**Two queues:**

| Queue | Publisher | Consumer | Message Type |
|-------|-----------|----------|-------------|
| `document-ingestion-queue` | Event Grid (Blob upload) | `document-ingestion` service | Document ingestion task |
| `underwriting-task-queue` | `underwriting-api` (POST /v1/applications) | `underwriting-agent` | Assessment task |

**Queue configuration:**

| Property | Value | Why |
|----------|-------|-----|
| Lock duration | 5 minutes | Maximum single-assessment time; lock prevents redelivery during processing |
| Max delivery count | 3 | After 3 failures, message moves to DLQ |
| DLQ alert | Azure Monitor alert: DLQ depth > 0 | Any dead-lettered message requires investigation |

**Idempotent processing:** Service Bus provides at-least-once delivery — the same message may be delivered more than once if a pod crashes mid-processing. The output_formatter uses `MERGE INTO` (T-SQL) for idempotent assessment writes, ensuring duplicate deliveries do not create duplicate records.

---

### 7.4 Azure Key Vault — Secrets Management

**Secret naming — double-dash convention (Key Vault does not support `/` in names):**

| Secret Name | Contents |
|-------------|----------|
| `redis--url` | Azure Cache for Redis (`rediss://host:6380`) |
| `okta--domain` | Okta / Entra ID tenant URL |
| `okta--audience` | JWT audience claim |

**Secrets that do NOT exist in Key Vault (by design — zero static credentials):**

- **Azure SQL credential:** `Authentication=ActiveDirectoryMsi` in the aioodbc driver. No SQL password, no connection string credential, no `database--url` secret. The `mi-underwriting-agent` Managed Identity is granted `db_datareader` and `db_datawriter` at provisioning time. There is nothing to rotate.
- **Azure OpenAI API key:** All Azure OpenAI calls authenticate via Managed Identity through the AI Foundry `azure-openai-underwriting` Connection. No API key is stored or needed.
- **Service Bus connection string:** All Service Bus access uses Managed Identity RBAC (`Azure Service Bus Data Sender` / `Data Receiver` roles). No connection string exists in Key Vault or application code. KEDA's `TriggerAuthentication` uses the same Workload Identity mechanism.

A Key Vault that holds only `redis--url` and Okta configuration is the correct and expected state for this platform.

**Rotation chain:**

```
1. Azure Key Vault receives a new secret version.
   IMPORTANT: Key Vault does not rotate secrets autonomously for custom credentials
   (API keys, Azure SQL passwords). An Azure Automation Runbook or Azure Function
   (timer-triggered, 30-day schedule) must be built, deployed, and maintained to:
     a. Generate or retrieve the new credential from the upstream service
     b. Write it to Key Vault as a new secret version
     c. Allow the prior version to remain accessible during a configurable overlap window
   This Runbook is a platform operational component, not a built-in Key Vault capability.

2. External Secrets Operator polls Key Vault every 60 seconds (Workload Identity auth).
   Detects new SecretVersionId → updates Kubernetes Secret object.

3. stakater/Reloader watches Kubernetes Secrets.
   Detects Secret update → rolling restart of annotated Deployments.
   Annotation: secret.reloader.stakater.com/reload: "underwriting-secrets"

4. New pods start with new credential from updated Kubernetes Secret.

5. Connection pool recycles stale connections within the recycle interval:
   pool_pre_ping=True  — validates connection before use
   pool_recycle=1800   — recycles connections every 30 minutes (Azure SQL managed sessions)
```

**Soft delete + purge protection:** Both enabled, 90-day retention. Prevents accidental credential deletion from causing an outage.

---

### 7.5 Application Insights — Distributed Tracing

Azure Monitor Application Insights is the distributed tracing and telemetry backend for all services.

**Instrumented signals:**

| Signal | Source | Application Insights Feature |
|--------|--------|------------------------------|
| HTTP request traces | underwriting-api FastAPI middleware | Requests table |
| Dependency calls | Azure AI Search, Azure OpenAI, Azure SQL, Cosmos DB | Dependencies table |
| Agent Service run spans | AI Foundry built-in telemetry | Custom events |
| Queue processing duration | underwriting-agent consumer | Custom metrics |
| Exception traces | All services | Exceptions table |

**Trace correlation:** `trace_id` is generated at the Front Door entry point (W3C `traceparent` format) and propagated via `X-Trace-ID` HTTP header through the API, Service Bus message payload, and agent worker. Every Application Insights span carries this `trace_id` — enabling end-to-end reconstruction of an assessment across service boundaries.

---

### 7.6 Azure Monitor — Infrastructure Observability

**Container Insights alerts:**

| Alert | Threshold | Severity |
|-------|-----------|---------|
| AKS node CPU | > 80% sustained 5m | Warning |
| AKS node memory | > 85% | Warning |
| Azure SQL storage | > 80% | Critical |
| Service Bus DLQ depth | > 0 | Critical |
| Redis memory usage | > 75% | Warning |

**Log Analytics Workspace:** All service logs (structured JSON, via Fluent Bit DaemonSet) shipped to Log Analytics. Kusto queries enable cross-service log correlation by `application_id`.

**Prometheus metrics (in-cluster):** All services expose `/metrics` endpoints scraped by Prometheus Operator every 15 seconds. Standard metric set (`underwriting_` prefix):

| Metric | Type | Labels |
|--------|------|--------|
| `underwriting_assessments_total` | Counter | `status`, `recommendation`, `lob` |
| `underwriting_workflow_node_duration_seconds` | Histogram | `node`, `status` |
| `underwriting_llm_token_usage_total` | Counter | `model`, `token_type` |
| `underwriting_external_api_call_duration_seconds` | Histogram | `api`, `status_code` |
| `underwriting_human_review_queue_depth` | Gauge | `lob` |
| `underwriting_rag_retrieval_duration_seconds` | Histogram | `search_type` |
| `underwriting_rag_chunks_retrieved` | Histogram | `lob` |
| `underwriting_document_ingestion_total` | Counter | `status`, `lob` |

Histogram buckets: `[0.1, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0, 60.0]`

**Operations dashboard (`frontend/dashboard.html`):** The platform ships a pre-built operations dashboard served from `frontend/dashboard.html`. It calls `GET /v1/stats` (the `DashboardStats` endpoint) and renders:
- KPI cards: total assessments today, pending human review count, completed today, average confidence score
- Approval / decline / refer distribution (donut or bar chart)
- LOB breakdown table (per `LobStat`: total, approved, declined, referred, pending)
- Auto-refresh every 30 seconds; manual refresh button
- Case table with status filter, LOB filter, and pagination

The `GET /v1/stats` endpoint aggregates from Azure SQL — no separate analytics database required at current throughput.

**Structured JSON log schema (every service, every log line):**
```json
{
  "timestamp":      "2025-01-15T10:30:00.123Z",
  "level":          "INFO",
  "service":        "underwriting-agent",
  "version":        "1.2.3",
  "environment":    "production",
  "trace_id":       "4bf92f3577b34da6a3ce929d0e0e4736",
  "thread_id":      "agent-thread-uuid-or-null",
  "application_id": "uuid-or-null",
  "user_id":        "entra-sub-or-null",
  "node":           "RiskScoringBot-or-null",
  "event":          "external_api_call_completed",
  "duration_ms":    234,
  "message":        "MIB coded history retrieved"
}
```

---

## 8. MLOps Layer

### 8.1 Azure Machine Learning Workspace

The Azure ML workspace (within each AI Foundry Project) manages:
- Evaluation experiment runs (golden dataset CI gate)
- Model registration (fine-tuned models — not Azure OpenAI deployments, which are managed separately)
- Training compute (GPU cluster for fine-tuning jobs)
- Online evaluation sampling jobs

**Workspace per AI Foundry Project:**

| Environment | AI Foundry Project | Azure ML Workspace | Purpose |
|-------------|--------------------|--------------------|---------|
| dev | `underwriting-dev` | `underwriting-ml-dev` | Experimentation |
| staging | `underwriting-staging` | `underwriting-ml-staging` | Pre-prod eval gate |
| prod | `underwriting-prod` | `underwriting-ml-prod` | Online monitoring, fine-tuning |

Note: Azure OpenAI model deployments (GPT-4o, text-embedding-3-small) are registered in the Azure OpenAI resource and referenced via AI Foundry Connections — they are not registered in the Azure ML model registry. The Azure ML model registry is used for custom fine-tuned models only.

---

### 8.2 Model Lifecycle

```
Research (Azure ML experiments, dev Project)
    │
    ▼
Offline Evaluation (CI gate — Prompt Flow eval on golden dataset, 50 cases)
    │  accuracy ≥ 90%, faithfulness ≥ 0.80, rule_coverage = 100%
    │  Results: Azure ML experiment ci-underwriting-evals
    │
    ▼
Model Registration (Azure ML model registry — custom models only)
    Version tag + eval metrics as metadata
    │
    ▼
Staging Deploy (helm upgrade → AKS staging namespace)
    │
    ▼
Post-Deploy Evaluation (full-mode eval on staging, real Azure AI Search, real Azure SQL)
    │  Same thresholds + p95_latency ≤ 45s
    │
    ▼
Manual Approval (GitHub Environment protection rule — senior ML engineer sign-off)
    │
    ▼
Production Deploy — Argo Rollouts progressive delivery:
    │  Step 1: 10% of traffic routed to new version (Argo Rollout weight)
    │  Step 2: Pause 10 minutes — monitor Application Insights error rate + latency
    │  Step 3: 50% traffic if step 2 passes
    │  Step 4: Pause 10 minutes — same monitors
    │  Step 5: 100% traffic (full cutover)
    │  Automatic rollback if error rate > 1% or latency p95 > 45s during any pause
    │
    ▼
Online Monitoring (Azure ML online evaluation, Azure Monitor human override rate)
```

**Canary delivery via Argo Rollouts:**
Standard `helm upgrade` performs a rolling update (pods replaced sequentially) — it does not provide percentage-based traffic splitting. True canary (10% / 50% / 100%) requires a traffic management layer:

```yaml
apiVersion: argoproj.io/v1alpha1
kind: Rollout
metadata:
  name: underwriting-agent
  namespace: underwriting
spec:
  replicas: 4
  strategy:
    canary:
      steps:
        - setWeight: 10
        - pause: { duration: 10m }
        - setWeight: 50
        - pause: { duration: 10m }
        - setWeight: 100
      analysis:
        templates:
          - templateName: latency-and-error-rate
        startingStep: 1
  selector:
    matchLabels:
      app: underwriting-agent
```

Argo Rollouts is installed as a cluster add-on (`kubectl apply -f argo-rollouts-install.yaml`). Helm charts use `Rollout` kind instead of `Deployment` for the `underwriting-agent` service only (API uses standard rolling update — simpler workload).

**Rollback:** If post-deploy eval fails or online monitoring alerts within 24h, `kubectl argo rollouts undo underwriting-agent` is executed automatically by the CD pipeline.

---

### 8.3 CI/CD Pipeline Structure

**Pipeline separation:**

| Pipeline | File | Trigger | Cloud |
|----------|------|---------|-------|
| App CI | `app-ci.yml` | Every PR touching `services/`, `shared/`, `evals/` | None |
| App Deploy | `app-deploy-azure.yml` | Merge to `main` (staging), tag `v*` (prod) | Azure |
| Infra Plan | `infra-plan-azure.yml` | PR touching `infra/terraform-azure/` | Azure |
| Infra Apply | `infra-apply-azure.yml` | Merge to `main`, manual approval for prod | Azure |

**App CI (cloud-agnostic):**
```
ruff lint → mypy (strict) → pytest unit → pytest integration → docker build verify
```

**App Deploy:**
```
azure/login (OIDC Federated Identity Credential)
→ az acr login → docker push to ACR
→ helm upgrade underwriting-api
→ kubectl argo rollouts apply underwriting-agent  (Argo Rollout for progressive delivery)
→ helm upgrade document-ingestion
→ Azure ML evaluation job (staging eval gate)
→ [if eval fails] kubectl argo rollouts undo → exit 1
→ [if eval passes] tag image as stable → notify
```

**No static credentials:** GitHub Actions uses OIDC Federated Identity Credentials scoped to `repo:{org}/{repo}:environment:{env}`.

**Terraform module structure (`infra/terraform-azure/modules/`):**

| Module | Manages |
|--------|---------|
| `network` | VNet (10.0.0.0/16), 4 subnets (public/aks-nodes/data/private-endpoints), NSGs, NAT Gateway |
| `aks` | AKS cluster, node pools, OIDC issuer, AGIC add-on, Container Insights, Argo Rollouts add-on |
| `security` | User-Assigned Managed Identities, Federated Identity Credentials per ServiceAccount |
| `data` | Azure SQL Hyperscale, Azure Cache for Redis Premium, Blob Storage, ACR Premium, Service Bus Premium |
| `ai` | Azure AI Search (Standard tier, 2 replicas), private endpoints for Azure OpenAI + AI Search + Cosmos DB |

**Per-environment Terraform state in Azure Storage Account containers — not Terraform workspaces.** Separate containers enforce per-environment RBAC: the prod-apply Service Principal holds `Storage Blob Data Contributor` only on the `prod` container.

---

## 9. Reliability — HA, DR, RTO, RPO

### 9.1 High Availability Design

| Component | HA Design |
|-----------|-----------|
| AKS nodes | Spread across zones 1, 2, 3 (`--zones 1 2 3`) |
| Azure SQL Hyperscale | Zone-redundant replicas; automatic failover |
| Azure Cache for Redis (Premium) | Zone-redundant with geo-replication; primary East US, replica West US |
| Azure Service Bus **Premium** | Zone-redundant by default on Premium tier |
| Azure AI Search | 2 replicas (Standard tier); query replicas provide read HA |
| Azure OpenAI | Regional endpoint; PTU provides consistent throughput under load |
| Front Door | Globally distributed PoPs; automatic failover if regional endpoint unhealthy |
| Cosmos DB | Multi-region write enabled; primary East US, secondary West US |

**Pod Disruption Budgets:** `maxUnavailable: 1` on all three application services.

---

### 9.2 Disaster Recovery

**RPO (Recovery Point Objective):** ≤ 1 hour.
- Azure SQL automated backups: every 5–12 minutes (full/differential/log)
- Azure Cache for Redis (Premium): hourly RDB snapshots + geo-replication (lag < 1 minute)
- Azure AI Search index: re-buildable from Blob Storage documents + Azure SQL metadata
- Cosmos DB: continuous backup with 7-day point-in-time restore; geo-redundant writes

**RTO (Recovery Time Objective):** ≤ 4 hours for full platform recovery from regional failure.

**DR scenario — Azure East US region failure:**

```
Step 1 (0–15 min): Front Door detects East US Application Gateway unhealthy.
                   Reroutes traffic to West US secondary region.
                   underwriting-api returns 503 with Retry-After header.

Step 2 (15–60 min): Azure SQL active geo-replication promotes West US replica to primary.
                    Data lag from East US: < 5 minutes (within RPO).
                    Connection string update in Key Vault (West US vault failover).

Step 3 (60–120 min): AKS cluster in West US provisioned via Terraform
                     (infra-apply-azure.yml with West US tfvars).
                     Helm charts deployed from ACR (geo-replicated, Premium tier).
                     Argo Rollouts controller installed and rollouts applied.

Step 4 (120–240 min): Azure AI Search index rebuilt from Blob Storage
                      (document-ingestion processes all active documents via Service Bus).
                      Validation: Prompt Flow golden dataset eval run against West US stack.

Step 5: Front Door backend pool updated to West US Application Gateway.
        Traffic restored. Monitoring switches to West US Application Insights workspace.
```

**What is not lost in a regional failure:**
- All submitted application records (Azure SQL geo-replication, lag < 5 minutes)
- All policy documents (Blob Storage GRS geo-replication)
- All audit records (Blob Storage WORM GRS)
- Human review queue (Cosmos DB multi-region write, near-zero lag)
- In-flight assessments in Service Bus Premium (zone-redundant within region; geo-recovery pairing available)

**What may be lost (within RPO):**
- Assessments submitted in the 5 minutes before failover not yet committed to Azure SQL
- Agent Service threads in flight at the moment of failure (Service Bus re-delivers the message after lock expiry; output_formatter MERGE INTO is idempotent)

---

### 9.3 Fallback Mechanisms (Application Layer)

| Failure | Fallback |
|---------|---------|
| Azure OpenAI unavailable (5xx/timeout after 1 retry) | Rule-based fallback synthesizer; forces human review |
| Azure AI Search unavailable (after 2 retries) | `retrieval_degraded = True`; workflow continues; human review forced |
| Azure SQL write failure (after 2 retries) | Service Bus message lock expires; Service Bus re-delivers; MERGE INTO is idempotent on retry |
| Service Bus unreachable | API returns 503 with Retry-After; client retries at 30s interval |
| MIB / Rx Check / Health Profile unavailable | Partial risk score; flagged in narrative; human review if ≥ 2 tools unavailable |
| OFAC unavailable | Terminal — no fallback. Cannot proceed without sanctions screening. |

**Backpressure on Azure OpenAI PTU capacity:**
PTU 429s indicate that instantaneous request volume has exceeded the provisioned capacity window — not a transient service error. The correct response is request queuing with backpressure, not a simple circuit breaker:

```python
# PTU backpressure — queue requests when latency degrades
if llm_p95_latency_seconds > 10.0:          # latency signal, not 429 count
    await asyncio.sleep(2.0)                 # yield before retry
    if retry_count >= MAX_RETRIES:
        return fallback_synthesizer(state)   # rule-based fallback
```

For sustained 429s from PTU: increase PTU allocation (scale up the deployment). A circuit breaker that opens on 429s and delays new submissions is appropriate as a temporary measure only — the root cause is insufficient PTU capacity.

---

## 10. Platform Architecture Summary

### Platform Overview

The Azure AI Foundry Life Insurance Underwriting Platform automates the information work in individual life underwriting — policy retrieval, risk scoring, and rule validation — so that licensed underwriters focus on judgment rather than research.

The key architectural constraint is regulatory: underwriters retain final authority. The AI synthesizes a recommendation; the underwriter decides. That constraint shapes the entire system.

**Three layers:**
1. **Agent workforce** — five primary bots orchestrated by Azure AI Foundry Agent Service in a deterministic sequence; not a free-form loop. Plus three system nodes: Synthesizer, output_formatter, error_handler.
2. **Data layer** — Azure AI Search for native hybrid policy retrieval, Azure SQL Hyperscale for transactional records, Cosmos DB for human review state.
3. **Production discipline** — evaluation gate in CI, human override rate as the primary quality signal, Responsible AI dashboard for fairness analysis at model release time.

**Frontend layer** — the platform ships two UIs in `frontend/`:
- `index.html` — reviewer portal: lists pending cases (`GET /v1/applications`), displays full assessment view with AI recommendation and policy citations, and submits reviewer decisions (`POST /v1/applications/{id}/review`)
- `dashboard.html` — operations dashboard: KPI cards (total today, pending review, completed today, average confidence), approval/decline/refer distribution charts, and LOB breakdown sourced from `GET /v1/stats`

---

### Why Azure AI Foundry

The OpenAI API is a model endpoint. Azure AI Foundry is a platform — it adds the Agent Service for stateful multi-bot orchestration, the Connections layer for credential-free service access via Managed Identity, the evaluation harness integrated with Azure ML, the Responsible AI dashboard for model release governance, and Prompt Flow for deterministic evaluation flows.

In a regulated environment, all of that must exist within the same Azure compliance boundary — same DPA, same security perimeter, same incident response runbook. The Connections pattern is particularly important: no API key appears in flow code; every Azure OpenAI or AI Search call is authenticated via Managed Identity.

---

### Citation Integrity Design

The LLM never generates citation strings. PolicyReviewBot retrieves the top-8 policy chunks via Azure AI Search native hybrid search and writes their IDs into the workflow state. The LLM outputs chunk IDs, not formatted citations. The output_formatter node resolves those IDs to full citation strings by querying Azure SQL for chunk metadata: document name, section heading, effective date, page number. The LLM physically cannot produce a citation that was not in the retrieved set.

The reviewer portal (`frontend/index.html`) renders these resolved citations alongside the AI recommendation, allowing underwriters to verify each claim against its source document before submitting a review decision.

---

### Evaluation as a Deployment Gate

Every pull request that touches agent code triggers a Prompt Flow evaluation job on Azure ML compute. The job runs the full five-bot workflow against 50 labeled cases covering all six life insurance lines of business, including OFAC hits, STOLI declines, and table rating referrals. Evaluators measure recommendation accuracy (≥ 90%), faithfulness (≥ 0.80), and rule coverage (100%). All three must pass or the pull request cannot merge. Results are tracked as Azure ML experiments — this is a fully Azure-native evaluation pipeline using Application Insights for tracing, not LangSmith.

---

### Security Controls

Five controls govern the security posture in this regulated environment:

1. **No static credentials** — AKS Workload Identity federates each pod's ServiceAccount to a User-Assigned Managed Identity. GitHub Actions uses OIDC Federated Identity Credentials. Azure AI Foundry Connections authenticate to Azure OpenAI and AI Search via Managed Identity — no API keys in application code.
2. **Secrets rotation** — Azure Key Vault holds all secrets. External Secrets Operator syncs to Kubernetes Secrets every 60 seconds. stakater/Reloader performs rolling restarts on Secret updates. The rotation Automation Runbook is a platform operational component that must be built and maintained.
3. **PII masking** — SSN, DOB, and address are redacted before any span reaches Application Insights or Azure ML. Structured logs contain only the application_id UUID.
4. **Immutable audit trail** — every assessment produces a 7-year WORM-retained export in Blob Storage. Audit events are append-only in Cosmos DB.
5. **Responsible AI governance** — the RAI dashboard runs at every model release and reviews recommendation distribution across demographic groups for disparate impact.

---

### STOLI Risk Assessment

STOLI — Stranger-Originated Life Insurance — is a compliance risk specific to universal life products where a policy is arranged with the intent to transfer ownership to an investor with no insurable interest. RiskScoringBot calls a financial review service that checks for red flags: third-party premium financing, applications structured to maximize face amount relative to income, and transfer-intent patterns. The financial review returns a STOLI score from 0 to 100. ComplianceBot applies deterministic thresholds: score 70–89 forces a human refer, score ≥ 90 forces an automatic decline. These thresholds are applied in code — not by the LLM — and the score and threshold are recorded in the audit trail.

---

### Platform Improvement Roadmap

Three high-priority items pending implementation:

1. **Kubernetes NetworkPolicy** — currently pods in the underwriting namespace can reach each other unrestricted via ClusterIP. A compromised pod could use another pod's Managed Identity. NetworkPolicy restricts lateral movement to only the communication paths that are actually required.
2. **Key Vault rotation Automation Runbook** — the rotation chain is correctly specified, but the Azure Automation Runbook that initiates rotation for Redis credentials and Okta configuration must be built, tested, and monitored as a platform operational artifact.
3. **Azure AI Content Safety integration** — the synthesis pipeline currently uses a custom PII masking callback. Content Safety adds a managed detection layer for hallucinated PII patterns that the custom callback may miss.

---

## 11. Design Rationale: Why Azure AI Foundry

The platform uses Azure AI Foundry because it is the only platform that covers the full lifecycle of enterprise AI within a single governance boundary.

The typical enterprise AI build is stitched together: model from OpenAI, orchestration from a custom framework, evaluation from a script, observability from a third-party tool, compliance documentation written manually. Every seam is an audit risk and an integration cost.

Azure AI Foundry closes those seams. The Agent Service for stateful multi-bot orchestration, the Connections layer for zero-credential service access via Managed Identity, the evaluation harness integrated with Azure ML, the Responsible AI dashboard for release governance, and Prompt Flow for deterministic evaluation flows — these are one platform, one DPA, one security boundary.

For a life insurance carrier, this matters because every deployment decision has a regulatory dimension. When a compliance officer asks why a case was declined, the platform provides: the exact policy chunks retrieved from Azure AI Search, the rules that ComplianceBot evaluated deterministically, the confidence score the LLM assigned, and the full immutable audit trail from intake to output — all traceable within the same Foundry workspace.

The alternative — five best-of-breed tools from five vendors — requires five DPAs, five security reviews, and five incident response runbooks. In a regulated environment, that overhead is not a technology cost. It is a compliance liability.

Azure AI Foundry addresses the fundamental tension of enterprise AI: building at the speed of a startup while maintaining the governance of a regulated institution.

---

## 12. Appendix A — Architecture Corrections Applied

The following corrections were applied based on the Architecture Consistency Review conducted against v1.0 of this document.

### Critical Fixes

| ID | Issue | Fix | Reason |
|----|-------|-----|--------|
| C1 | LangGraph INTERRUPT node referenced in Prompt Flow orchestration context | Removed all LangGraph references. HumanReviewBot now uses Azure AI Foundry Agent Service thread management + Cosmos DB as external workflow state store. Explicitly states: Prompt Flow has no native suspend/resume primitive. | LangGraph (LangChain) and Prompt Flow (Azure AI Foundry) are incompatible runtimes. A Prompt Flow DAG cannot invoke a LangGraph INTERRUPT node. |
| C2 | PostgreSQL Flexible Server and Azure SQL used interchangeably throughout document | Standardized on **Azure SQL Hyperscale** as the single relational database. Removed all PostgreSQL references: connection strings, monitoring alerts, Terraform data module, DR section, HA table. | A platform cannot use two relational databases interchangeably. All SQL syntax is now T-SQL (MERGE INTO, NEWID(), NVARCHAR, DATETIMEOFFSET). |
| C3 | `Storage Blob Data Writer` referenced as an Azure RBAC role | Replaced with valid Azure built-in roles: `Storage Blob Data Reader` and `Storage Blob Data Contributor`. | `Storage Blob Data Writer` does not exist as an Azure built-in role. Any deployment implementing this role assignment would fail with role-not-found. |
| C4 | Service Bus Standard tier claimed as zone-redundant | Changed to **Service Bus Premium** throughout. Added explicit explanation of why Premium is required: zone redundancy, VNET integration, geo-disaster recovery, private link. | Service Bus Standard tier is a shared multi-tenant service with no availability zone guarantees. Zone redundancy is Premium-only. |
| C5 | KEDA scaler targeted Redis queue depth but production queue is Service Bus | KEDA ScaledObject now uses `azure-servicebus` trigger targeting `underwriting-task-queue`. Added KEDA YAML example with Workload Identity auth. | If the production task queue is Service Bus, KEDA must read Service Bus queue depth. A Redis scaler would read zero depth when the authoritative queue is Service Bus. |
| C6 | LangSmith (LangChain product) referenced as monitoring source | Replaced with **Azure Monitor Application Insights** for distributed tracing and **Azure ML experiment tracking** for evaluation results. Removed all LangSmith references. | LangSmith integrates with LangGraph/LangChain via `LANGCHAIN_TRACING_V2`. An Azure AI Foundry + Prompt Flow platform uses Application Insights and Prompt Flow's built-in telemetry. |
| C7 | Prompt Flow checkpoint to Redis described as a native capability | Removed all checkpoint-to-Redis claims. Added explicit statement: "Prompt Flow does not checkpoint to Redis or provide native suspend/resume." Cosmos DB is now the external durable state store with an explicit two-run Agent thread pattern. | Redis-backed checkpointing is a LangGraph capability (RedisSaver). Prompt Flow stores run history in workspace storage — not Redis. |

### Medium Fixes

| ID | Issue | Fix | Reason |
|----|-------|-----|--------|
| M1 | Azure AI Foundry Agent Service completely absent | Added Section 3.1 describing Agent Service: threads, runs, tool calling, multi-agent orchestration. Repositioned as the primary orchestration runtime; Prompt Flow repositioned as evaluation + deterministic flow support. | Azure AI Foundry Agent Service is the platform's multi-agent orchestration primitive. A blueprint titled "Agent Workforce" that omits it is incomplete. |
| M2 | "Five bots" claimed; 7–8 workflow nodes exist | Section 3.8 added: "System Workflow Nodes" — Synthesizer, output_formatter, error_handler described separately with full specifications. Architecture reference updated to "five primary bots plus three system nodes." | Synthesizer and output_formatter are substantive nodes with distinct responsibilities. Calling the system "five bots" when there are eight nodes was incomplete documentation. |
| M3 | Front Door + App Gateway double WAF and TLS chain unaddressed | Section 7.1 expanded: full TLS chain explanation (Front Door terminates from client; re-encrypts to App Gateway; App Gateway offloads to pods). Trade-off of dual WAF layer documented. WAF responsibilities divided: Front Door for DDoS/bot/geo; App Gateway for request-size/regional rules. | In a regulated environment, TLS chain between internal services must be explicitly documented. Double WAF without acknowledged trade-offs is an operational risk. |
| M4 | Manual two-call RRF implemented; Azure AI Search native hybrid search not used | Section 4.3 updated to use single `search_client.search()` call with both `search_text` and `vector_queries`. Azure AI Search applies built-in RRF server-side. Manual Python RRF code removed. | Azure AI Search native hybrid search eliminates manual RRF code, reduces two network round trips to one, and uses the platform's optimized fusion implementation. |
| M5 | `SearchMode.ALL` (AND semantics) used for retrieval | Changed to `SearchMode.ANY` (OR semantics, Azure AI Search default). Added explanation: `ALL` requires every query term in the document; multi-term legal queries would return zero results. | AND semantics eliminate recall for multi-term retrieval queries — the opposite of what a hybrid search system should do. |
| M6 | Canary deployment attributed to `helm upgrade` | Replaced with Argo Rollouts `Rollout` resource with explicit weight steps (10% / 50% / 100%), pause intervals, and analysis templates. Section 8.2 includes YAML example. | Standard `helm upgrade` performs rolling update (sequential pod replacement) — not percentage-based traffic splitting. True canary requires Argo Rollouts, Istio, or equivalent. |
| M7 | Prompt Flow "compile-time typed node validation" overstated | Section 5.3 corrected: "Prompt Flow validates flow connectivity at submission time." Type safety attributed to `mypy` (strict mode) and Pydantic validators on inter-node data contracts. | Prompt Flow validates that ports are wired up — not Python type signatures. Presenting connectivity validation as compile-time type checking is inaccurate. |
| M8 | Cosmos DB partition key `/line_of_business` for human review queue | Changed to `/reviewer_id`. Added explanation: primary access pattern is "all pending cases for reviewer X" — this is a single-partition read with `/reviewer_id`. Cross-partition fan-out for `/line_of_business` is the most expensive Cosmos DB query pattern. | Partitioning by LOB scatters one reviewer's queue across multiple partitions. Every reviewer dashboard load would require a cross-partition query. |
| M9 | Responsible AI dashboard described as a real-time production monitor | Repositioned as an evaluation-time analysis tool. Section 6.1 updated: "run at every model release and quarterly." Real-time fairness monitoring attributed to Azure Monitor custom metrics with rolling window skew alerts. | The RAI dashboard analyzes dataset snapshots. It is not a live inference monitor. Framing it as "integrated into every deployment" overstates what the tool does during production traffic. |

### Optional Fixes

| ID | Issue | Fix | Reason |
|----|-------|-----|--------|
| O1 | Azure AI Foundry Agent Service absent | Fully described in Section 3.1; repositioned as primary orchestration primitive. | Core platform capability for the agent workforce pattern. |
| O2 | AI Foundry Connections concept absent | Section 2.2 and Section 5.3 now describe Connections: named references to Azure services, authenticated via Managed Identity, referenced by name in flows and agents with no API key in code. | Connections are how AI Foundry enforces credential-free access to Azure services. |
| O3 | Hub vs Project distinction absent | Section 2.2 added: Hub (shared infrastructure, Connections, compute) vs Projects (per-environment scoped workspaces). | Per-environment isolation requires understanding this organizational model. |
| O4 | Azure OpenAI content filtering not addressed | Section 5.1 added: default content filters may block clinical terminology in synthesis. Requires custom filter configuration for the `gpt4o-underwriting` deployment. | Insurance workflows process medical terminology that triggers false-positive content filter blocks in default configuration. |
| O5 | Private endpoint subnet capacity not planned | Section 4.7 added: dedicated `private-endpoints` subnet (10.0.4.0/24) for all Azure service private endpoints. Terraform `ai` module added to manage AI Search + Azure OpenAI private endpoints. | Without a dedicated subnet, private endpoints consume IPs from the AKS node subnet, creating capacity risk. |
| O6 | `escalation_handler` referenced but never defined | Section 3.7 HumanReviewBot now includes a full escalation_handler description: 24-hour Azure Monitor scheduled query, Service Bus escalation queue, Cosmos DB reviewer reassignment. | Undefined node references in a state machine indicate an incomplete workflow specification. |
| O7 | Key Vault rotation described as a platform-native capability | Section 7.4 rotation chain updated: explicit statement that Key Vault does not rotate custom credentials autonomously. Azure Automation Runbook or Azure Function must be built and maintained. The Runbook is a platform operational component, not a built-in feature. | Presenting the rotation chain as "fully automated, zero manual steps" without acknowledging the operational work to build and maintain the rotation Runbook is inaccurate. |
| O8 | PTU circuit breaker based on 429 count | Section 9.3 updated: PTU 429s indicate capacity exhaustion, not transient failures. Backpressure on latency degradation (p95 > 10s) is the correct signal. Root cause of sustained PTU 429s is insufficient PTU allocation — fix is to scale the deployment, not to open a circuit breaker. | A circuit breaker on PTU 429s would delay all assessments during a legitimate capacity event rather than surfacing the capacity gap for remediation. |
| — | `INSERT ... ON CONFLICT` (PostgreSQL syntax) used with Azure SQL schema | All upsert operations now use T-SQL `MERGE INTO ... WHEN MATCHED / WHEN NOT MATCHED`. Example in Section 3.8 output_formatter node. | `INSERT ... ON CONFLICT` is a PostgreSQL extension. Azure SQL uses T-SQL `MERGE` statements. Code using the wrong syntax would fail at runtime against Azure SQL. |

---

*End of AzureFoundry_PLATFORM_BLUEPRINT.md*

---

> **Document status:** v2.0 — Architecture corrections applied
> **Platform:** Azure AI Foundry Life Insurance Underwriting Assistant
> **Classification:** Enterprise Architecture
