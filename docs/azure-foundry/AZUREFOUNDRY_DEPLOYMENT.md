# AZUREFOUNDRY_DEPLOYMENT.md
# Deployment Architecture — Azure AI Foundry Life Insurance Underwriting Platform
### AI Solution Architect Reference · Operational Track

> **Source of truth:** AZUREFOUNDRY_PLATFORM_BLUEPRINT.md · AZUREFOUNDRY_DESIGN.md · AZUREFOUNDRY_INFRASTRUCTURE.md
> **Audience:** AI Directors, Solution Architects, Infrastructure Leads, Production Operations
> **Purpose:** Deployment flow reference for architecture reviews, customer engagements, and operational discussions

---

## 1. Deployment Philosophy

The platform treats deployment as a quality gate, not an operational ceremony. Three principles govern every release:

**Evaluation before promotion.** No build is promoted from staging to production unless it passes all three block-merge evaluators — recommendation accuracy ≥ 90%, faithfulness ≥ 0.80, rule coverage = 100% — against 50 labeled golden cases. An evaluation run that does not pass does not ship. The evaluation gate is not optional.

**Progressive delivery for stateful workloads.** The `underwriting-agent` (queue consumer, stateful Agent Service workflow) deploys via Argo Rollouts blue/green with analysis templates and automated rollback. Stateless services (`underwriting-api`, `document-ingestion`) use standard Kubernetes rolling updates. The deployment mechanism matches the workload's statefulness.

**Zero manual credential handling.** No deployment step requires a human to touch a secret. GitHub Actions authenticates to Azure via OIDC federated identity. Pods authenticate via Workload Identity. Azure SQL authenticates via Managed Identity direct auth (`Authentication=ActiveDirectoryMsi`). No credential appears in a pipeline variable or a Kubernetes manifest.

---

## 2. Environment Strategy

Four environments span two tiers — experimentation and production-path. Each environment maps to a dedicated Azure AI Foundry **Project** scoped under one shared **Hub**.

```
AI Foundry Hub: underwriting-hub (shared across all environments)
    ├── Connections (Managed Identity auth — shared)
    │   ├── azure-openai-underwriting    (Azure OpenAI GPT-4o PTU)
    │   └── azure-ai-search-underwriting (Azure AI Search — Standard)
    │
    ├── Project: underwriting-dev        → experimentation, prompt engineering
    ├── Project: underwriting-qa         → integration testing, regression baselines
    ├── Project: underwriting-staging    → CI evaluation gate, pre-prod validation
    └── Project: underwriting-prod       → production, online monitoring
```

### Environment Definitions

| Environment | Purpose | Deployment Trigger | Approval Required |
|-------------|---------|-------------------|-------------------|
| `dev` | Prompt engineering, feature work, agent experimentation | PR branch push | None |
| `qa` | Integration tests, golden dataset runs, regression baselines | Merge to `develop` | None |
| `staging` | Pre-production evaluation gate, load testing, UAT | Merge to `main` | None (auto) |
| `prod` | Live carrier traffic, regulated decision-making | Git tag `v*` or manual workflow dispatch | Senior engineer approval (GitHub Environment protection rule) |

### Per-Environment Isolation

Each environment has its own:
- AKS cluster (`underwriting-aks-{env}`) and node pools
- Azure SQL Hyperscale instance (separate data — no shared database across envs)
- Azure AI Search index (`policy-chunks-{env}`)
- Cosmos DB accounts (`underwriting-review-{env}`, `underwriting-audit-{env}`)
- Service Bus namespace (`underwriting-{env}-sb`)
- Key Vault (`underwriting-kv-{env}`)
- Application Insights workspace

Dev and QA environments use **Standard tier** OpenAI (pay-per-token). Staging and Production use **PTU** (Provisioned Throughput Units) — consistent latency at a fixed hourly cost.

---

## 3. AKS Deployment Flow

Application workloads are packaged as Helm charts and deployed to AKS. The deployment sequence is:

```
1. Docker image built and pushed to ACR Premium
   • Tag: {service}:{git-sha}
   • Multi-stage build: builder (uv sync --frozen) → runtime (distroless)
   • Image scan: Trivy (HIGH/CRITICAL = block)

2. Helm upgrade --install
   • Values file: values-{env}.yaml (controls image tag, replica counts, resource limits, env-specific config)
   • Namespace: underwriting (created by Terraform at cluster provision)
   • Atomic: --atomic --timeout 10m (auto-rollback on failure)

3. Deployment ordering (respects dependency chain)
   Step 1 → underwriting-api        (stateless — rolling update)
             Includes: frontend/index.html (reviewer portal)
                       frontend/dashboard.html (operations dashboard)
                       frontend/favicon.svg
             These static files are embedded in the underwriting-api Docker image
             at build time and served by FastAPI's StaticFiles mount on the /app path.
   Step 2 → underwriting-agent      (stateful — Argo Rollouts blue/green)
   Step 3 → document-ingestion      (stateless — rolling update)

4. Post-deploy health checks
   • Readiness probes: /health endpoint on each service
   • KEDA ScaledObject: verify azure-servicebus trigger bound
   • Service Bus queue: verify consumer is active
   • Frontend smoke test: GET /app/dashboard.html → 200 OK
   • API smoke test: GET /v1/stats → 200 OK (confirms DB connectivity)
```

### Kubernetes Resources Per Service

| Service | Kind | Replicas | Scale Mechanism | Termination Grace |
|---------|------|----------|----------------|-------------------|
| `underwriting-api` | Deployment | 2–10 | HPA (CPU 70%) | 30s |
| `underwriting-agent` | Rollout (Argo) | 2–4 | KEDA (Service Bus queue depth) | 120s |
| `document-ingestion` | Deployment | 1–3 | KEDA (Service Bus queue depth) | 60s |

The 120-second termination grace on `underwriting-agent` is not arbitrary — an in-flight assessment can run up to 90 seconds. The `preStop` hook drains the current task to completion before the pod exits. Service Bus message lock duration (5 minutes) provides the outer bound.

---

## 4. Azure AI Foundry Deployment Flow

Agent definitions, thread stores, and evaluation experiments live within AI Foundry Projects. The deployment flow for AI-layer changes is separate from the Kubernetes application deployment:

```
1. Agent definition update
   • Agent YAML committed to infra/foundry/agents/{env}/
   • CI validates YAML schema against AI Foundry API contract
   • Deployed via Azure AI Foundry REST API (az ml agent create --file agent.yaml)
   • Applied to Project: underwriting-{env}

2. Connection verification (post-deploy)
   • azure-openai-underwriting Connection resolves (MI token exchange succeeds)
   • azure-ai-search-underwriting Connection resolves
   • If either fails, deployment rolls back (previous agent definition remains active)

3. Agent version tagging
   • Every Agent definition is versioned (semantic version in name field)
   • Production assessment records store the agent_version active at assessment time
   • Required for audit traceability — a future regulator must reconstruct which agent
     version produced which recommendation
```

**Hub/Project deployment contract:**
- Hub Connections are updated only by platform administrators — not by the app deployment pipeline.
- Project-scoped changes (Agent definitions, evaluation runs, model registry entries) are updated by the CI/CD pipeline scoped to that environment's Service Principal.
- A staging pipeline cannot update prod Project resources.

---

## 5. Prompt Flow Deployment

Prompt Flow is the **evaluation harness** — not the orchestration runtime. The underwriting workflow runs on Agent Service. Prompt Flow DAGs define the evaluation jobs that gate deployments.

```
Prompt Flow artifacts:
    evals/prompt_flow/
    ├── recommendation_accuracy.dag.yaml   (block-merge evaluator)
    ├── faithfulness_judge.dag.yaml        (block-merge evaluator)
    ├── rule_coverage_check.dag.yaml       (block-merge evaluator)
    ├── citation_precision.dag.yaml        (warning-only evaluator)
    └── p95_latency.dag.yaml               (warning-only evaluator)

Deployment of Prompt Flow evaluation flows:
    1. Flows committed to infra/foundry/flows/{env}/
    2. On merge to main: flows uploaded to Azure ML Workspace (underwriting-ml-{env})
    3. Registered as Run definitions in the Azure ML experiment: ci-underwriting-evals
    4. CI triggers a Run by name — not by file path — ensuring the registered version
       (not a local dev copy) is what executes in the evaluation gate
```

**Prompt Flow version control discipline:**
- Evaluation flow changes require a dedicated PR that includes updated expected outputs on the golden dataset.
- A PR that relaxes an evaluator threshold (e.g., accuracy threshold from 90% to 85%) requires senior architect approval before merge — this is an architecture governance boundary.

---

## 6. AI Search Index Deployment

The Azure AI Search `policy-chunks` index schema is versioned and managed as code. Index changes follow a zero-downtime deployment pattern:

```
Index deployment flow:

Case A — Schema-compatible update (add nullable field, update scoring profile)
    1. Apply schema update to existing index via Azure AI Search REST API
    2. No re-indexing required
    3. Verify index schema with az search index show

Case B — Breaking schema change (rename field, change embedding dimensions, new partition key)
    1. Create new index: policy-chunks-v{n+1}
    2. Run document-ingestion against new index (re-embed all active policy documents)
    3. Verify chunk count matches prior index
    4. Run golden dataset retrieval validation: top-8 chunks for all 50 test cases
       must include all required sections (≥ 90% coverage threshold)
    5. Update environment ConfigMap: AI_SEARCH_INDEX_NAME=policy-chunks-v{n+1}
    6. Rolling restart of underwriting-agent (Reloader handles on ConfigMap update)
    7. Monitor retrieval quality in Application Insights (10-minute observation window)
    8. Delete old index after 24-hour observation window passes cleanly

Pre-filter is always applied before ANN:
    line_of_business eq '{lob}' and is_active eq true
```

**Re-indexing during DR:** During a regional failover (East US → West US), the AI Search index in West US must be built from scratch. The DR runbook triggers `document-ingestion` against the West US index endpoint. Re-indexing all active policy documents is the longest step in the 4-hour RTO — 60 to 120 minutes at corpus scale.

---

## 7. Infrastructure Deployment

Infrastructure is managed via Terraform. Application deployments never modify infrastructure — these are separate pipelines with separate RBAC.

```
infra/terraform-azure/
├── main.tf              (root — composes modules)
├── backend.tf           (Azure Storage Account state per environment)
├── variables.tf
└── modules/
    ├── network/         (VNet, 4 subnets, NSGs, NAT Gateway)
    ├── aks/             (cluster, node pools, OIDC issuer, AGIC, KEDA, Argo Rollouts)
    ├── security/        (User-Assigned MIs, Federated Identity Credentials per ServiceAccount)
    ├── data/            (Azure SQL Hyperscale, Redis Premium, Blob Storage, ACR, Service Bus)
    └── ai/              (Azure AI Search, private endpoints for OpenAI + AI Search + Cosmos DB)
```

### Terraform State Isolation

One state file per environment, stored in an Azure Storage Account:

```
Storage Account: underwriting-tfstate-{account_id}
    Container: dev/     → underwriting-platform.tfstate
    Container: qa/      → underwriting-platform.tfstate
    Container: staging/ → underwriting-platform.tfstate
    Container: prod/    → underwriting-platform.tfstate
```

The prod Service Principal holds `Storage Blob Data Contributor` on `prod/` only. Staging pipeline cannot read or modify the production state file. Blob versioning and soft delete are enabled on the storage account.

### Infrastructure Change Governance

| Change Type | Process | Approval |
|-------------|---------|----------|
| New Terraform module or resource | PR → terraform plan comment → review | Senior architect approval |
| Node pool scaling limits | Terraform variable change → plan → review | Team review |
| Production infra apply | Manual workflow dispatch after PR merged to main | GitHub Environment approval + plan confirmation |
| Dev/QA infra apply | Automatic on merge to develop | None |

---

## 8. Blue/Green Rollout Strategy

The `underwriting-agent` service is a **queue consumer**, not an HTTP service. This shapes the deployment strategy:

**Why blue/green, not canary:**
Canary traffic splitting is an HTTP concept — route X% of requests to the new version. `underwriting-agent` receives messages from Service Bus, not HTTP traffic. There is no traffic percentage to split. The correct model is **blue/green deployment behavior** with analysis templates:

- Old pods (blue) drain their in-flight assessments to completion.
- New pods (green) begin consuming messages from the same Service Bus queue.
- Both cohorts run simultaneously during the transition window.
- Analysis templates monitor quality metrics on the green cohort during each pause.
- If quality thresholds hold, the blue cohort is retired. If not, rollback is automatic.

**Deployment sequence for `underwriting-agent`:**

```
Step 1: Argo Rollouts deploys new ReplicaSet (green)
        setWeight: 25 (25% of pods are new version)
        Old pods continue processing in-flight assessments

Step 2: Pause 10 minutes — first analysis window
        Application Insights error rate < 1%
        p95 assessment latency < 45 seconds
        If thresholds breach → automatic rollback to blue

Step 3: setWeight: 75 (75% new pods)
        Old pods continue draining

Step 4: Pause 10 minutes — second analysis window
        Same thresholds as Step 2

Step 5: setWeight: 100 (all new pods — blue fully retired)
        Pod drain completes; old ReplicaSet deleted
```

**Why `underwriting-api` and `document-ingestion` use rolling updates:**
Both services are stateless. A rolling update replaces pods sequentially — new pod becomes ready, old pod terminates. No assessment state is carried in the pod. Standard Kubernetes rolling update is safe and operationally simpler for stateless HTTP and stateless queue consumers.

---

## 9. Argo Rollouts Analysis Templates

Analysis templates define the quality gate that gates promotion between steps:

```yaml
# analysis/assessment-quality.yaml
apiVersion: argoproj.io/v1alpha1
kind: AnalysisTemplate
metadata:
  name: assessment-quality
  namespace: underwriting
spec:
  metrics:
    - name: error-rate
      interval: 2m
      successCondition: result[0] < 0.01
      failureLimit: 1
      provider:
        applicationInsights:
          query: |
            requests
            | where cloud_RoleName == "underwriting-agent"
            | summarize error_rate = countif(success == false) / count()
            | where error_rate < 0.01

    - name: p95-latency
      interval: 2m
      successCondition: result[0] < 45
      failureLimit: 1
      provider:
        applicationInsights:
          query: |
            customMetrics
            | where name == "underwriting_workflow_node_duration_seconds"
            | summarize percentile(value, 95)
            | where percentile_value < 45
```

**Automatic rollback:** If either `error-rate` or `p95-latency` breaches threshold during any analysis window, Argo Rollouts promotes the Rollout to `Degraded` state and automatically reverts to the prior stable ReplicaSet. No human action required.

**Manual rollback:** Available at any time via:
```
kubectl argo rollouts undo underwriting-agent -n underwriting
```

**Analysis runs against production data:** Analysis templates query Application Insights against actual production traffic — not synthetic tests. The quality gate is evaluated on real assessments processed by the new version.

---

## 10. Rollback Strategy

Rollback mechanisms exist at three layers — automated, semi-automated, and manual. The goal is that the majority of quality regressions are caught and rolled back automatically.

### Layer 1 — Automated (Argo Rollouts)

Triggered when analysis template thresholds breach during the Argo pause window.

- `underwriting-agent` reverts to prior stable ReplicaSet within ~2 minutes of threshold breach.
- Old pods are already running (they were draining, not yet retired).
- Service Bus continues delivering to the surviving old cohort.
- No assessment is lost — Service Bus at-least-once delivery redelivers any in-flight message after lock expiry (5 minutes).

### Layer 2 — Semi-automated (Helm)

For `underwriting-api` and `document-ingestion` rollback:

```
helm rollback underwriting-api 0 -n underwriting
helm rollback document-ingestion 0 -n underwriting
```

Helm maintains a release history. `0` rolls back to the previous revision. Kubernetes rolling update ensures at least one pod is always healthy during rollback.

### Layer 3 — Manual (kubectl / Terraform)

For infrastructure-level rollback (rare):

```
# AKS node pool scaling rollback
terraform apply -var node_min_count=2 -var node_max_count=6

# AI Foundry Agent definition rollback
az ml agent create --file infra/foundry/agents/prod/agent-v{n-1}.yaml
```

**What does not require rollback:**
- Azure SQL write failures: `MERGE INTO` is idempotent. Service Bus re-delivers. The assessment is reprocessed, not lost.
- KEDA scaling failures: KEDA reconnects to Service Bus automatically on restart.
- Key Vault secret rotation: Reloader performs rolling restart on the new version with the new credential — the Helm chart version does not change.

---

## 11. Secrets and Identity

### Runtime Identity (Pods)

Every pod uses AKS Workload Identity — no environment variable credentials, no mounted secrets containing API keys:

```
Pod startup sequence:
    1. K8s ServiceAccount projected token issued by AKS OIDC issuer
    2. Azure Workload Identity controller exchanges token for Entra ID access token
       (scoped to the pod's User-Assigned Managed Identity)
    3. Pod calls Azure services using Entra ID token:
       • Key Vault: read operational secrets (redis--url, okta--domain)
       • Azure OpenAI: inference calls (Cognitive Services OpenAI User role)
       • Azure AI Search: retrieval (Search Index Data Reader role)
       • Azure SQL: data access (db_datareader + db_datawriter, granted via
                                 CREATE USER FROM EXTERNAL PROVIDER at provisioning)
       • Cosmos DB: review state + audit events (Cosmos DB Built-in Data Contributor)
       • Service Bus: message publish/receive (Data Sender / Data Receiver roles)
```

### CI/CD Identity (GitHub Actions)

GitHub Actions authenticates to Azure via OIDC Federated Identity Credentials — no client secrets stored in GitHub:

| Pipeline | Service Principal | Permissions | Scope |
|----------|------------------|-------------|-------|
| `app-ci.yml` | `github-actions-ci` | ACR Push, AKS Read | Staging resource group |
| `app-deploy-azure.yml` (staging) | `github-actions-staging` | AKS cluster-admin, Helm, ACR Push | Staging resource group |
| `app-deploy-azure.yml` (prod) | `github-actions-prod` | AKS cluster-admin, Helm, ACR Push | Prod resource group (manual approval required) |
| `infra-apply-azure.yml` | `github-actions-infra` | Resource Group Contributor | Per-environment (separate principals) |

### Secret Rotation Chain

```
Step 1: Azure Automation Runbook (30-day schedule)
        Generates new credential → writes to Key Vault (East US + West US DR instance)

Step 2: External Secrets Operator (polls Key Vault every 60s via Workload Identity)
        Detects new SecretVersionId → updates K8s Secret object

Step 3: stakater/Reloader (watches K8s Secret objects)
        Detects Secret update → rolling restart of annotated Deployments

Step 4: Connection pool clears stale connections within recycle interval
        pool_pre_ping=True / pool_recycle=1800
```

**Azure SQL is exempt from this rotation chain.** `Authentication=ActiveDirectoryMsi` — there is no SQL password to rotate. The MI token is issued by Entra ID on each connection. Pool recycling forces token refresh before the 1-hour Entra ID access token expiry window.

---

## 12. Evaluation Gates Before Promotion

No environment promotion proceeds without a passing evaluation gate. Gates run at two promotion boundaries.

### Gate 1 — QA → Staging (CI Gate)

Triggered on every PR touching agent code (`services/underwriting-agent/**`). Runs in the `ci-underwriting-evals` Azure ML experiment against the `underwriting-staging` AI Foundry Project.

| Evaluator | Threshold | Behavior on Failure |
|-----------|-----------|---------------------|
| `recommendation_accuracy` | ≥ 90% | **Block merge** |
| `faithfulness` | ≥ 0.80 | **Block merge** |
| `rule_coverage` | = 100% | **Block merge** |
| `citation_precision` | ≥ 0.75 | Warning — investigation required |
| `p95_latency` | ≤ 45s | Warning — investigation required |

**Golden dataset:** 50 labeled cases. Distribution: 40% approve, 30% decline, 30% refer. All six LOBs. Required edge cases: OFAC hit, STOLI decline, Table 4 referral, blocker rule failure, low-confidence synthesis, retrieval degradation with human review trigger.

**Faithfulness judge:** GPT-4o-mini (`gpt4o-mini-eval` Standard tier deployment). Scores whether the reasoning narrative makes claims supported by the retrieved chunks. Primary hallucination control before deployment.

### Gate 2 — Staging → Prod (RAI Dashboard + Human Approval)

Triggered before any production promotion. Runs in `underwriting-ml-staging`:

1. **RAI Dashboard review:** Fairness (recommendation distribution by age band, gender), groundedness (faithfulness ≥ 0.80), explainability (all citations resolve correctly).
2. **Content Safety audit:** Verify custom content filter profile is active and correctly configured. ⚠️ Content Safety profile can silently reset on Azure platform updates — validate before every prod promotion.
3. **Load test validation:** 100 concurrent assessments against staging. p95 latency ≤ 45s at peak. KEDA scaling triggers within 30 seconds of queue depth reaching threshold.
4. **Senior architect sign-off:** GitHub Environment protection rule requires named reviewer approval before `app-deploy-azure.yml` runs against prod.

---

## 13. Human Approval Flow

Production deployments require explicit human approval at two points:

### Approval Point 1 — Staging → Prod Deployment

The `app-deploy-azure.yml` workflow has a GitHub Environment gate (`production`) requiring approval from a named senior engineer. The approval process:

```
1. Automated checks complete (evaluation gate, security scan, load test)
2. Deployment summary posted to PR:
   • Git SHA, image digests, evaluation scores, security scan summary
3. Senior engineer reviews summary and approves in GitHub Actions UI
4. Pipeline proceeds with OIDC authentication to prod Service Principal
5. Audit log: GitHub Actions run ID, approver identity, approval timestamp
```

Approvals are scoped to the deployment run that requested them — approving deployment A does not implicitly approve deployment B, even on the same day.

### Approval Point 2 — Infrastructure Changes to Prod

Terraform apply against the prod environment requires:

```
1. Terraform plan reviewed and commented on PR by infrastructure team
2. PR approved by at least one additional reviewer
3. Manual workflow dispatch of infra-apply-azure.yml with environment=prod
4. GitHub Environment gate: requires second approval from platform lead
5. Terraform apply output reviewed post-apply (no silent failures)
```

---

## 14. Disaster Recovery Deployment Strategy

The DR strategy assumes East US primary region failure. Full recovery target: RTO ≤ 4 hours.

```
T+0: East US failure detected
     Azure Front Door health probe → Application Gateway unhealthy
     Front Door reroutes to West US backend (15-minute automatic failover)
     underwriting-api returns 503 + Retry-After during failover window

T+15–60 min: Three parallel actions
    (a) Azure SQL: West US read replica promoted to primary
        az sql db replica set-primary
        Data lag from East US: < 5 minutes (within RPO)

    (b) Key Vault DR: underwriting-keyvault-dr (West US) already current
        Automation Runbook writes to both East and West KV on every rotation
        ESO in West US cluster reads from West US KV — no manual secret migration

    (c) Redis DR: West US geo-replica unlinked → promoted to standalone primary
        az redis geo-replication unlink --name underwriting-redis-westus
        redis--url updated in West US Key Vault → ESO propagates → rolling restart

T+60–120 min: West US AKS cluster provisioned via Terraform
    infra-apply-azure.yml with westus.tfvars
    Helm charts deployed from ACR Premium (geo-replicated — West US copy current)
    Argo Rollouts controller installed; rollout manifests applied

T+120–240 min: AI Search index rebuilt in West US
    document-ingestion processes all active policy documents
    Service Bus geo-DR failover namespace active for document-ingestion-queue
    Validation: Prompt Flow golden dataset eval against West US stack
    Must pass accuracy ≥ 90% before traffic switch

T+240 min: Front Door backend pool updated to West US Application Gateway
    Full traffic restored
    Monitoring switches to West US Application Insights workspace
```

### DR Deployment Decision Matrix

| Component | DR Action | Time |
|-----------|-----------|------|
| Azure Front Door | Automatic (health probe failover) | ~15 min |
| Azure SQL | az sql db replica set-primary | ~30 min |
| Azure Cache for Redis | geo-replication unlink + ESO propagate | ~30 min |
| Cosmos DB (review account) | Multi-region write — West US already primary | None |
| Cosmos DB (audit account) | Serverless, East US only — audit events may be delayed | N/A |
| Azure AI Search | Index rebuild from Blob Storage | 60–120 min |
| AKS cluster (West US) | Terraform apply + Helm deploy | 60–120 min |
| Blob Storage, ACR | GRS geo-replicated — no action required | N/A |
| Service Bus | Geo-DR pairing — West US namespace active | ~15 min |

**What is not lost (within RPO ≤ 1 hour):**
- All submitted assessment records (SQL geo-replication lag < 5 minutes)
- All policy documents and audit records (Blob GRS)
- Human review queue and reviewer decisions (Cosmos DB multi-region write)

**What may be delayed:**
- Assessments submitted in the 5 minutes before failover and not yet committed to Azure SQL. Service Bus re-delivers after lock expiry; MERGE INTO handles idempotently. No assessment is permanently lost.

---

## 15. What Went Wrong — Lessons Learned

These are not hypothetical risks. Each was discovered in pre-production validation and shaped a platform design principle.

---

### ⚠️ Lesson 1 — KEDA Read Redis, Production Queue Was Service Bus

**What happened:** KEDA's ScaledObject was configured to read Redis queue depth as the autoscaling trigger. The production task queue was Azure Service Bus Premium. During load testing, the Service Bus backlog accumulated to hundreds of messages while KEDA reported queue depth of zero. The autoscaler never triggered. Worker pods did not scale.

**How it was caught:** Load testing against the actual Service Bus endpoint, not a mock. The mismatch only manifests under real queue pressure.

**The fix:** One change — KEDA ScaledObject trigger type changed from `redis` to `azure-servicebus` with Workload Identity authentication. KEDA reads the authoritative queue directly.

**The principle:** Your autoscaling signal must read the authoritative system. A cached or derived signal (Redis as a proxy for Service Bus) will diverge under load in exactly the conditions where autoscaling matters most. This principle was added as a pre-production validation checklist item: verify that the KEDA trigger namespace and queue name resolve to the actual production queue, not a test proxy.

---

### ⚠️ Lesson 2 — Agent Service Thread State Does Not Survive Restarts

**What happened:** The initial human review design assumed Agent Service thread state was durable across service restarts. A human review window spans 24 to 48 hours — long enough for multiple pod restarts due to node scaling, maintenance, or updates. When a pod restarted during a simulated review window, the thread state was lost and the review case was orphaned.

**How it was caught:** Pre-production simulation of pod restart during an active review window with a 24-hour time-advance test.

**The fix:** Cosmos DB as a mandatory durable bridge. HumanReviewBot persists the full `UnderwritingWorkflowState` to the `human-review-queue` container at the start of every review window. Run 2 loads the Cosmos DB checkpoint — not the thread state — when the reviewer submits a decision.

**The principle:** Agent Service thread state is volatile. Treat it as an optimization (conversation history for the LLM context) not as a durability guarantee. The Cosmos DB checkpoint is the authoritative state — and it turned out to be the better design regardless, since the checkpoint document is also the compliance audit record for the review decision.

---

### ⚠️ Lesson 3 — Zero Static Credentials Claim Was Not Fully True

**What happened:** The platform architecture documented "zero static credentials" across all service connections. During the pre-production security review, authentication paths were mapped one by one against the claim. Azure SQL was connecting via a `database--url` Key Vault secret — a connection string with a SQL password. The "zero static credentials" claim was made six times in the architecture documents and was directly contradicted by the SQL authentication pattern.

**How it was caught:** Systematic per-service credential audit during the security review phase — not discovered during development.

**The fix:** `Authentication=ActiveDirectoryMsi` in the aioodbc driver connection string. The `mi-underwriting-agent` Managed Identity is granted `db_datareader` and `db_datawriter` via `CREATE USER FROM EXTERNAL PROVIDER; ALTER ROLE db_datareader ADD MEMBER` at provisioning time through Terraform. No SQL password exists anywhere in the platform.

**The principle:** An architectural claim requires verification at every integration boundary, not just at the design stage. The platform's security review process now includes a mandatory credential audit: enumerate every service-to-service call and verify the authentication mechanism against the zero-static-credentials claim before the pre-production security gate closes.

---

*End of AZUREFOUNDRY_DEPLOYMENT.md*
> **Document status:** v1.0 — Operational reference
> **Source files:** AZUREFOUNDRY_PLATFORM_BLUEPRINT.md · AZUREFOUNDRY_DESIGN.md · AZUREFOUNDRY_INFRASTRUCTURE.md
