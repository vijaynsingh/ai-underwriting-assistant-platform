# AZUREFOUNDRY_CICD.md
# CI/CD Architecture — Azure AI Foundry Life Insurance Underwriting Platform
### AI Solution Architect Reference · Operational Track

> **Source of truth:** AZUREFOUNDRY_PLATFORM_BLUEPRINT.md · AZUREFOUNDRY_DESIGN.md · AZUREFOUNDRY_INFRASTRUCTURE.md
> **Audience:** AI Directors, Solution Architects, DevOps Engineers, Platform Operations
> **Purpose:** CI/CD design reference for architecture reviews, customer engagements, and operational discussions

---

## 1. CI/CD Philosophy

The CI/CD system enforces three commitments that cannot be bypassed by any pipeline operator or deployment engineer:

**Quality gates are blocking, not advisory.** Three evaluators — recommendation accuracy ≥ 90%, faithfulness ≥ 0.80, rule coverage = 100% — block every merge touching agent code. The evaluation gate is not a soft signal. No one has a bypass; the evaluation must pass.

**No stored credentials anywhere in the pipeline.** GitHub Actions authenticates to Azure via OIDC Federated Identity Credentials. No Azure client secret or service account key appears as a GitHub repository or environment secret. The CI system that builds regulated AI outputs must itself be credential-free.

**Infrastructure and application deployments are separated pipelines with separated RBAC.** The pipeline that deploys application code cannot modify Terraform-managed infrastructure. The pipeline that runs Terraform apply cannot push Docker images or update Helm releases. Principle of least privilege applies to the CI system itself.

---

## 2. GitHub Actions CI/CD Flow

The platform uses GitHub Actions as the primary CI/CD orchestrator for all CI, application deployment, and infrastructure deployment pipelines.

### Pipeline Inventory

| Pipeline | Trigger | Target Environment |
|----------|---------|-------------------|
| `app-ci.yml` | PR to any branch touching `services/` | CI only (no deploy) |
| `app-deploy-azure.yml` | Merge to `main` (staging); git tag `v*` (prod) | Staging → Prod |
| `infra-plan-azure.yml` | PR touching `infra/terraform-azure/` | Plan only (no apply) |
| `infra-apply-azure.yml` | Merge to `main` (auto: dev/staging); manual dispatch (prod) | Dev / QA / Staging / Prod |
| `eval-golden.yml` | Manual dispatch or scheduled weekly | Staging (standing eval run) |
| `dr-validate.yml` | Scheduled monthly | West US DR stack |

### Pipeline Dependency Chain

```
Developer push to feature branch
        │
        ▼
app-ci.yml (PR gate)
    ├── Lint (ruff)
    ├── Type check (mypy --strict)
    ├── Unit tests (pytest tests/unit/)
    ├── Integration tests (pytest tests/integration/ — real DB, mock APIs)
    ├── Docker build (validate only — no push on PR)
    └── AI Evaluation gate (Prompt Flow on Azure ML)
           ├── recommendation_accuracy ≥ 90%  → Block merge on fail
           ├── faithfulness ≥ 0.80            → Block merge on fail
           └── rule_coverage = 100%            → Block merge on fail

        │ (merge to main)
        ▼
app-deploy-azure.yml (staging deploy)
    ├── Docker build + push to ACR Premium
    ├── Trivy image scan (HIGH/CRITICAL = abort)
    ├── Helm upgrade → staging AKS cluster
    ├── Argo Rollouts (underwriting-agent)
    ├── Smoke test suite against staging endpoint
    └── Load test (100 concurrent, p95 ≤ 45s)

        │ (git tag v* or manual dispatch)
        ▼
app-deploy-azure.yml (prod deploy)
    ├── GitHub Environment gate: senior engineer approval required
    ├── Docker image promoted from ACR staging tag → prod tag
    ├── RAI Dashboard evaluation (staging data → prod gate)
    ├── Content Safety profile validation
    ├── Helm upgrade → prod AKS cluster
    ├── Argo Rollouts (blue/green with analysis templates)
    └── Override rate monitoring (30-minute observation window)
```

---

## 3. OIDC Federation

No Azure credential is stored as a GitHub secret. Every pipeline job authenticates to Azure via OIDC Federated Identity Credentials issued by GitHub Actions.

### Federation Configuration

```yaml
# .github/workflows/app-deploy-azure.yml (staging)
permissions:
  id-token: write    # Required — allows GitHub to request OIDC token
  contents: read

jobs:
  deploy-staging:
    environment: staging   # GitHub Environment — triggers protection rules
    steps:
      - uses: azure/login@v2
        with:
          client-id: ${{ vars.AZURE_CLIENT_ID_STAGING }}
          tenant-id: ${{ vars.AZURE_TENANT_ID }}
          subscription-id: ${{ vars.AZURE_SUBSCRIPTION_ID }}
          # No client-secret parameter — OIDC token exchange only
```

### Service Principal Scope Matrix

| Service Principal | GitHub Environment | Azure RBAC | Permitted Actions |
|------------------|-------------------|------------|------------------|
| `github-actions-ci` | (none — PR trigger) | ACR Pull; AKS Read | Image validation, cluster health check |
| `github-actions-staging` | `staging` | ACR Push; AKS cluster-admin (staging) | Image push, Helm upgrade, Argo Rollouts |
| `github-actions-prod` | `production` (approval required) | ACR Push; AKS cluster-admin (prod) | Image push, Helm upgrade, Argo Rollouts |
| `github-actions-infra-staging` | `infra-staging` | Resource Group Contributor (staging) | Terraform plan + apply (staging infra) |
| `github-actions-infra-prod` | `infra-prod` (approval required) | Resource Group Contributor (prod) | Terraform apply (prod infra — manual dispatch only) |

**Federated Identity Credential scoping:** Each Service Principal's Federated Identity Credential is scoped to the specific GitHub repository, specific environment name, and (for branch-triggered jobs) specific branch. A token issued for `environment:staging` cannot be used to assume `github-actions-prod`. Over-broad trust policies (e.g., `repo:org/*:*`) are rejected at provisioning time.

---

## 4. ACR Image Flow

Container images are built once, scanned, and promoted — never rebuilt per environment.

```
Build (app-ci.yml, on merge to main)
    │
    ▼
docker build (multi-stage)
    Stage 1: builder — python:3.12-slim, uv sync --frozen
    Stage 2: runtime — gcr.io/distroless/python3 (no shell, no package manager)
    Tag: {service}:{git-sha}  (e.g., underwriting-agent:a1b2c3d4)

    │
    ▼
ACR Push (acr-{env}.azurecr.io, private endpoint)
    Image pushed to staging ACR as: {service}:{git-sha}
    SBOM attestation appended (syft + cosign)

    │
    ▼
Trivy Scan (CRITICAL/HIGH = abort)
    Scan image layers for CVEs
    Scan Python dependency graph (uv.lock)
    Results: GitHub Security tab + Azure Defender for Containers

    │
    ▼
Staging deployment
    values-staging.yaml: image.tag = {git-sha}
    Helm upgrade reads from staging ACR endpoint

    │ (on prod promotion)
    ▼
Image promotion (no rebuild)
    az acr import --source staging-acr/{service}:{git-sha} \
                  --image {service}:{git-sha} \
                  --name prod-acr
    Same image digest — same binary that passed staging evaluation
    values-prod.yaml: image.tag = {git-sha}
```

**Why no rebuild for prod:** Rebuilding from source for each environment introduces risk that environment-specific toolchain differences produce a different binary. Image promotion guarantees the binary that passed the staging evaluation gate is exactly what runs in production — same layers, same digest, same SBOM.

**ACR Premium geo-replication:** ACR Premium replicates images to the West US region automatically. DR deployment pulls from the West US ACR replica without requiring East US availability.

---

## 5. Terraform / Bicep Deployment Flow

Infrastructure-as-code uses Terraform. Bicep is not used — Terraform provides state management, drift detection, and the module reuse model required across four environments with per-environment RBAC enforcement on the state backend.

### Plan and Apply Separation

```
PR touching infra/terraform-azure/
    │
    ▼
infra-plan-azure.yml
    ├── terraform fmt --check (formatting gate)
    ├── terraform validate
    ├── terraform plan -var-file={env}.tfvars
    └── Plan output posted as PR comment (reviewer sees exactly what changes)

    │ (merge to main)
    ▼
infra-apply-azure.yml (dev/QA/staging — automatic)
    ├── terraform apply -var-file={env}.tfvars -auto-approve
    └── Outputs written to Azure SSM Parameter Store (cluster endpoint, resource IDs)

    │ (prod — manual dispatch only)
    ▼
infra-apply-azure.yml (prod — manual dispatch)
    ├── GitHub Environment gate: platform lead approval
    ├── terraform plan output displayed for final confirmation
    ├── Human confirms in workflow prompt
    └── terraform apply -var-file=prod.tfvars
```

### State Backend Isolation

```
Azure Storage Account: underwriting-tfstate-{account_id}
    Container: dev/      → RBAC: github-actions-infra-dev only
    Container: qa/       → RBAC: github-actions-infra-staging only
    Container: staging/  → RBAC: github-actions-infra-staging only
    Container: prod/     → RBAC: github-actions-infra-prod only

Key: underwriting-platform.tfstate (per container)
Blob versioning: enabled (30-day soft delete)
State locking: Azure Blob lease (built-in — no separate DynamoDB needed on Azure)
```

No Terraform workspace is used. Separate state containers enforce per-environment RBAC. A staging pipeline cannot read or modify the production state file.

---

## 6. Application Deployment Pipeline

```yaml
# app-deploy-azure.yml (abbreviated)

name: Application Deploy — Azure

on:
  push:
    branches: [main]     # staging
  push:
    tags: ['v*']         # prod (manual or tag-triggered)
  workflow_dispatch:     # manual dispatch for prod

jobs:
  build-push:
    runs-on: ubuntu-latest
    environment: staging  # or production, based on trigger
    steps:
      - uses: azure/login@v2                       # OIDC — no stored credentials
      - name: Build and push to ACR
        run: |
          az acr build --registry $ACR_NAME \
            --image underwriting-agent:${{ github.sha }} \
            --file services/underwriting-agent/Dockerfile \
            services/underwriting-agent/
      - name: Trivy scan
        uses: aquasecurity/trivy-action@master
        with:
          image-ref: $ACR_NAME.azurecr.io/underwriting-agent:${{ github.sha }}
          exit-code: 1
          severity: CRITICAL,HIGH

  deploy-staging:
    needs: build-push
    environment: staging
    steps:
      - uses: azure/aks-set-context@v4
      - name: Helm upgrade — underwriting-api
        run: |
          helm upgrade --install underwriting-api charts/underwriting-api \
            --namespace underwriting \
            --values charts/underwriting-api/values-staging.yaml \
            --set image.tag=${{ github.sha }} \
            --atomic --timeout 10m
      - name: Argo Rollouts — underwriting-agent
        run: |
          helm upgrade --install underwriting-agent charts/underwriting-agent \
            --namespace underwriting \
            --values charts/underwriting-agent/values-staging.yaml \
            --set image.tag=${{ github.sha }} \
            --atomic --timeout 30m
          # Argo Rollouts controller manages the progressive delivery;
          # Helm sets the template — Rollout object controls the actual promotion

  smoke-test:
    needs: deploy-staging
    steps:
      - name: Run smoke suite
        run: pytest tests/smoke/ --env=staging --timeout=120
        # Smoke suite includes:
        # - GET /v1/stats → 200 OK (validates DB connectivity + DashboardStats schema)
        # - GET /app/dashboard.html → 200 OK (validates frontend file embedding)
        # - GET /app/index.html → 200 OK (validates reviewer portal serving)
        # - POST /v1/applications (submit) → 202 (validates queue publish)
        # - GET /v1/runs/{run_id} → terminal status within 60s (validates agent worker)

  load-test:
    needs: smoke-test
    steps:
      - name: k6 load test (100 concurrent, 5 min)
        run: k6 run tests/load/assessment_flow.js --env ENVIRONMENT=staging
```

---

## 7. AI Evaluation Pipeline

The evaluation pipeline is a first-class CI component — not a post-deploy check, not a manual QA step. It runs on every PR touching agent code and is the primary quality gate.

```
app-ci.yml — evaluation job

    1. Provision Azure ML compute (Standard_DS3_v2 cluster, 1–4 nodes)
       Reuse existing cluster if available (cold start: ~4 minutes)

    2. Submit Prompt Flow evaluation runs (parallel, one per evaluator):
       • recommendation_accuracy.dag.yaml
       • faithfulness_judge.dag.yaml
       • rule_coverage_check.dag.yaml

    3. Wait for completion (timeout: 30 minutes)

    4. Parse results:
       • recommendation_accuracy ≥ 0.90  → pass | FAIL (block merge)
       • faithfulness ≥ 0.80             → pass | FAIL (block merge)
       • rule_coverage = 1.00            → pass | FAIL (block merge)
       • citation_precision ≥ 0.75       → pass | WARN (warning annotation)
       • p95_latency ≤ 45s               → pass | WARN (warning annotation)

    5. Publish results:
       • Azure ML Experiment: ci-underwriting-evals
       • GitHub PR comment: evaluation scorecard table
       • GitHub Check: underwriting-eval (pass/fail)

    6. Failing evaluators annotate the PR with:
       • Which evaluator failed
       • Which test cases drove the failure (case_id list)
       • Score delta from last passing run
```

### Evaluation Infrastructure Isolation

The evaluation pipeline runs against the `underwriting-staging` AI Foundry Project — not production. It uses:
- The staging Azure AI Search index (seeded with the same policy documents as production)
- A test Azure SQL instance with 50 seeded assessment schemas matching the golden dataset
- Mocked external APIs (MIB, Rx Check, OFAC) — evaluation correctness is tested against known responses, not live vendor data

This isolation ensures the evaluation gate is deterministic and reproducible. A flaky evaluation (due to live vendor API variance) is not an evaluation gate — it is a false signal. All non-determinism is controlled at the evaluation boundary.

---

## 8. Golden Dataset Validation

The golden dataset is the authoritative quality reference. It is versioned, schema-controlled, and updated through a governed process.

### Dataset Properties

```
Location: evals/datasets/golden_cases_v{n}.json
Format: JSON array of case objects
Current version: golden_cases_v1.json (increment n on breaking schema change)
```

| Property | Value |
|----------|-------|
| Total cases | 50 |
| Recommendation distribution | 40% approve, 30% decline, 30% refer |
| LOB coverage | All six (term_life, whole_life, ul, iul, gul, vul) |
| Required edge cases | OFAC hit, STOLI decline, Table 4 referral, blocker rule failure, low-confidence synthesis, retrieval degradation |

### Dataset Governance

Adding or modifying golden cases follows a separate PR process from code changes:

```
Dataset PR requirements:
    1. New case must include expected recommendation, confidence_min,
       rules_that_must_pass, rules_that_must_fail, sections_that_must_be_cited
    2. Expected outputs validated by running the current prod model version
       against the new case — manual review of output correctness
    3. Dataset version incremented if schema changes (new expected field)
    4. All 50 existing cases re-run to confirm no regression from case addition
    5. Senior architect approval required for any case that relaxes a threshold
```

**Dataset version in CI:** The evaluation pipeline pins the dataset version:
```yaml
- name: Run evaluations
  run: |
    promptflow run create \
      --file eval_config.yaml \
      --data evals/datasets/golden_cases_v1.json \
      ...
```

Changing the dataset version in `eval_config.yaml` is a tracked change requiring review — not an implicit update.

---

## 9. Content Safety Validation

Azure AI Content Safety is a distinct Azure service invoked on every production synthesis output. The CI/CD pipeline validates the Content Safety configuration before each production promotion.

### Content Safety CI Gate (staging → prod)

```
Content Safety validation job (pre-prod promotion):

    1. Retrieve current Content Safety blocklist configuration via Azure AI Content Safety REST API:
       GET https://{content-safety-endpoint}/contentsafety/text/blocklists?api-version=2024-02-15-preview
       (Authenticated via Managed Identity Bearer token — no API key required)
       Compare the returned blocklist names and terms against the committed baseline in
       evals/content_safety/blocklist_terms.txt (see "Content Safety Configuration as Code" below).

    2. Validate custom blocklist is active:
       • Insurance-sensitive terms blocklist: loaded
       • PII reconstruction patterns: active
       • Clinical terminology exceptions: active (prevents false positives
         on legitimate medical terms in risk narratives)

    4. Run Content Safety smoke tests:
       • 10 synthetic outputs containing PII reconstruction attempts → all blocked
       • 10 legitimate clinical narratives → none blocked (false positive check)

    5. FAIL gate if:
       • Profile configuration differs from baseline (platform may have reset it)
       • PII patterns not blocked
       • False positive rate > 0 on clinical terminology test set
```

⚠️ **Known operational risk:** Azure platform updates have silently reset Content Safety custom profiles. This gate exists specifically because of that incident. The profile is validated before every production promotion — not assumed to be current.

### Content Safety Configuration as Code

The following directory and files must be created before enabling the Content Safety gate in production. They are **not yet committed** to the repository:

```
evals/content_safety/               ← to be created
├── blocklist_terms.txt             (insurance-sensitive terms to load into the blocklist)
├── test_cases_should_block.json    (PII reconstruction patterns — expected: blocked)
└── test_cases_should_pass.json     (legitimate clinical narratives — expected: unblocked)
```

---

## 10. Prompt Versioning

Prompt templates used by the Synthesizer and evaluation judges are versioned and tracked in the repository. An untracked prompt change is a silent quality regression.

### Prompt Version Control

The following directory structure is the planned layout for prompt version control. These directories **do not yet exist** and must be created when implementing prompt versioning:

```
services/underwriting-agent/prompts/   ← to be created
├── synthesizer_v{n}.jinja2            (Synthesizer system prompt)
├── intake_validation_v{n}.jinja2      (DocIntakeBot schema validation prompt)
└── compliance_rationale_v{n}.jinja2   (ComplianceBot rationale template)

evals/prompts/                         ← to be created
├── faithfulness_judge_v{n}.jinja2     (evaluation judge prompt)
└── accuracy_judge_v{n}.jinja2         (recommendation accuracy judge)
```

### Prompt Change Governance

| Change Type | Required | Reason |
|-------------|----------|--------|
| Synthesizer prompt change | Full CI evaluation gate | Direct impact on recommendation quality |
| Faithfulness judge prompt change | Re-run all 50 golden cases, compare scores | Judge prompt change alters what "faithful" means — must validate threshold compatibility |
| Intake validation prompt change | Unit tests + OFAC/schema edge case re-run | Validation logic changes affect terminal conditions |
| Prompt version increment | Always (never edit-in-place) | Prior version preserved for rollback and audit — regulators may ask why an assessment from 6 months ago produced a specific output |

**Prompt version in assessment records:** When prompt versioning is implemented, every assessment record in Azure SQL should store the `synthesizer_prompt_version` field. This column is **not yet in the `assessments` table schema** — it must be added via migration when the prompts directory and versioning workflow are established. A future auditor will then be able to reproduce the exact synthesis context — retrieved chunks + prompt template version + model version — for any assessment.

---

## 11. Argo Rollouts Integration

Argo Rollouts is installed as an AKS cluster add-on (Helm chart in the `argo-rollouts` namespace). The `underwriting-agent` workload is defined as a `Rollout` resource, not a standard `Deployment`.

### Rollout Resource Structure

```yaml
apiVersion: argoproj.io/v1alpha1
kind: Rollout
metadata:
  name: underwriting-agent
  namespace: underwriting
spec:
  replicas: 4
  strategy:
    blueGreen:
      autoPromotionEnabled: false   # Manual promotion or analysis-gated
      scaleDownDelaySeconds: 120    # Allow old pods to drain in-flight assessments
      antiAffinity:
        preferredDuringSchedulingIgnoredDuringExecution:
          - weight: 1
            podAffinityTerm:
              labelSelector:
                matchLabels:
                  rollouts-pod-template-hash: <stable-hash>
              topologyKey: kubernetes.io/hostname
  analysis:
    templates:
      - templateName: assessment-quality
    startingStep: 1
    args:
      - name: service-name
        value: underwriting-agent
```

### KEDA + Argo Rollouts Interaction

KEDA scales the Rollout's active ReplicaSet. During a blue/green transition, KEDA targets the **stable** ReplicaSet (old version) and the **canary** ReplicaSet (new version) separately based on Argo Rollouts label selectors. Both ReplicaSets can scale independently based on Service Bus queue depth.

**Key configuration:** KEDA's `ScaledObject` references the Rollout name, not a Deployment name. Argo Rollouts creates and manages the underlying ReplicaSets — KEDA scales them.

---

## 12. Environment Approvals

GitHub Environments with protection rules enforce the promotion gates.

### Environment Configuration

| GitHub Environment | Protection Rules | Deployment Reviewers |
|-------------------|-----------------|---------------------|
| `staging` | No approvals required; branch restriction: `main` only | None |
| `production` | Required reviewers: senior engineer (named); deployment window: Mon–Thu 09:00–17:00 EST; branch restriction: `main` or `v*` tags only | Named senior engineer |
| `infra-staging` | No approvals required | None |
| `infra-prod` | Required reviewers: platform lead; deployment window: Tue–Thu 10:00–15:00 EST | Named platform lead |

### Approval Audit Trail

GitHub captures:
- Approval requestor (pipeline actor)
- Approver (named reviewer identity)
- Approval timestamp
- Deployment run ID

This audit trail is accessible via GitHub API and is preserved for compliance review. The GitHub Actions run ID links to the specific image digest and evaluation scores that were reviewed at approval time.

---

## 13. Security Scanning

Security scanning runs at two points in the pipeline:

### Scan 1 — Image Scan (build stage)

```
Tool: Trivy (Aqua Security)
Scope: Container image layers + Python dependency graph (uv.lock)
Threshold: HIGH or CRITICAL CVE = abort pipeline
Results: GitHub Security tab (code scanning alerts)
         Azure Defender for Containers (in-cluster runtime)

Scan command:
    trivy image --exit-code 1 \
                --severity HIGH,CRITICAL \
                --format sarif \
                --output trivy-results.sarif \
                $ACR_NAME.azurecr.io/underwriting-agent:${{ github.sha }}
```

### Scan 2 — Infrastructure Scan (Terraform plan stage)

```
Tool: Checkov (Bridgecrew)
Scope: Terraform plan output (JSON)
Threshold: CRITICAL policy violations = abort (pipeline posts violations to PR)
Results: PR comment with violation detail

Relevant checks:
    • AKS cluster: OIDC issuer enabled, Workload Identity add-on enabled
    • Azure SQL: public network access disabled, TDE enabled
    • Key Vault: soft delete enabled, purge protection enabled
    • Storage Account (state backend): HTTPS only, public blob access disabled
    • NSG rules: no 0.0.0.0/0 inbound rules on aks-nodes or data subnets
```

### Runtime Security (Continuous)

Microsoft Defender for Containers runs as a DaemonSet on AKS nodes:
- Container behavior baseline (anomaly detection on syscall patterns)
- Kubernetes API audit (unusual privilege escalation, pod exec attempts)
- Alerts routed to Azure Monitor → on-call channel

---

## 14. Observability Validation

Every deployment includes a post-deploy observability health check. A deployment that disables observability is treated as a failed deployment.

### Observability Health Check (post-deploy)

```
Validation suite: tests/observability/health_check.py

Checks:
    1. Prometheus scraping active
       GET /metrics on each pod returns underwriting_ prefixed metrics
       Verify metric families present: underwriting_assessments_total,
       underwriting_workflow_node_duration_seconds, underwriting_llm_token_usage_total

    2. Structured log schema compliance
       Submit one test assessment → retrieve last 60s of logs from Log Analytics
       Validate JSON schema: timestamp, level, service, trace_id, application_id all present
       Validate no plaintext log lines

    3. Application Insights trace propagation
       Submit one test assessment with X-Trace-ID header
       Verify trace_id appears in Application Insights spans for:
           • underwriting-api (API request span)
           • underwriting-agent (agent workflow spans)
           • Azure AI Search dependency call
           • Azure OpenAI dependency call

    4. Alert rule health
       Confirm all production alert rules are active and not in suppressed state
       Critical alerts: DLQ depth > 0, AKS node CPU > 80%
       If any alert rule is disabled, post to deployment PR and block promotion

    5. Grafana dashboard data
       Verify underwriting_assessments_total counter has incremented (test case)
       Verify human_review_queue_depth gauge is queryable (returns 0 or current depth)
```

**Why observability validation is blocking:** A deployment that silently breaks metrics scraping or trace propagation creates an unobservable production system. In a regulated environment, an unobservable system is not an acceptable production state — it means audit events may be missing and incident response is degraded.

---

## 15. Deployment Rollback Process

Rollback is initiated differently depending on what failed and at what stage.

### Decision Tree

```
Failure detected
    │
    ├─ During Argo Rollouts analysis window?
    │   YES → Automatic rollback triggered by Argo (error_rate > 1% or p95 > 45s)
    │          No action required. Monitor rollback completion in Argo Rollouts UI.
    │
    ├─ After Argo completes, production quality signal degrades?
    │   (override rate > 20% in 24h rolling window — Azure Monitor alert)
    │   → kubectl argo rollouts undo underwriting-agent -n underwriting
    │     Opens new GitHub incident; ML team paged
    │
    ├─ Stateless service failure (underwriting-api, document-ingestion)?
    │   → helm rollback {service} 0 -n underwriting
    │     Previous release restored; rolling update replaces pods
    │
    ├─ AI Foundry Agent definition failed?
    │   → az ml agent create --file infra/foundry/agents/prod/agent-v{n-1}.yaml
    │     Previous agent version re-registered; no Kubernetes change required
    │
    ├─ Infrastructure change caused regression?
    │   → terraform apply -var-file=prod.tfvars (revert to prior state)
    │     Requires infra-prod GitHub Environment approval
    │
    └─ Azure SQL schema migration failed?
        → az sql db restore (point-in-time restore to pre-migration checkpoint)
          Requires DBA + platform lead approval
          Service Bus DLQ investigated — messages redelivered after restore
```

### Rollback Runbook (Argo Rollouts)

```bash
# Step 1: Verify current rollout state
kubectl argo rollouts status underwriting-agent -n underwriting

# Step 2: Initiate rollback
kubectl argo rollouts undo underwriting-agent -n underwriting

# Step 3: Monitor rollback progress
kubectl argo rollouts get rollout underwriting-agent -n underwriting --watch

# Step 4: Verify Service Bus consumption resumed on stable version
az servicebus queue show --name underwriting-task-queue \
  --namespace-name underwriting-prod-sb \
  --resource-group underwriting-prod-rg \
  --query "countDetails.activeMessageCount"

# Step 5: Post incident to GitHub issue + page ML team if quality-driven rollback
```

---

## 16. Operational Metrics

Production quality is monitored through four operational signals. All four are tracked in Azure Monitor with defined alert owners.

### Primary Quality Signals

| Signal | Measurement | Alert Threshold | Owner | Action |
|--------|-------------|----------------|-------|--------|
| Human override rate | % of AI recommendations overridden by licensed underwriters (rolling 24h) | > 20% | ML team (paged) | Investigate quality regression; consider rollback |
| Assessment error rate | % of assessments failing with `status=failed` in Azure SQL | > 1% sustained 5m | Platform SRE (alerted) | Investigate DLQ; check agent error logs |
| p95 assessment latency | 95th percentile end-to-end workflow duration | > 45s | Platform SRE (alerted) | Check OpenAI PTU utilization; KEDA scaling |
| DLQ depth | Service Bus dead-letter queue message count | > 0 (any message) | Platform SRE (critical) | Immediate investigation; messages are failed assessments |

### Secondary Quality Signals

| Signal | Measurement | Frequency | Action on Deviation |
|--------|-------------|-----------|---------------------|
| Faithfulness (production sample) | LLM-as-judge on 5% of production assessments | Rolling 1h | Alert if < 0.75 (lower than CI gate — trend signal only) |
| LOB approval rate drift | Approval rate per LOB vs 30-day baseline | Rolling 24h | Alert if any LOB deviates > 15% from baseline (fairness signal) |
| Document ingestion DLQ | document-ingestion-queue DLQ depth | Continuous | Alert on any message (ingestion failure may cause stale policy index) |
| Content Safety block rate | % of synthesis outputs blocked by Content Safety | Rolling 1h | Alert if > 1% (may indicate prompt injection or content profile misconfiguration) |

### Metric Source Reference

All metrics use the `underwriting_` Prometheus prefix and are visualized in the pre-deployed Grafana dashboard:

```
underwriting_assessments_total              (Counter: status, recommendation, lob)
underwriting_workflow_node_duration_seconds  (Histogram: node, status)
underwriting_llm_token_usage_total           (Counter: model, token_type)
underwriting_human_review_queue_depth        (Gauge: lob)
underwriting_external_api_call_duration_seconds (Histogram: api, status_code)
```

---

## 17. Common Deployment Failures and Mitigations

Failures observed in pre-production and early production operation. Documented to prevent recurrence.

---

### Failure 1 — KEDA Not Scaling (Service Bus Queue Builds)

**Symptom:** `underwriting-task-queue` message count grows; `underwriting-agent` pod count stays at minimum (2).

**Diagnosis:**
```bash
kubectl describe scaledobject underwriting-agent-scaler -n underwriting
kubectl logs -n keda -l app=keda-operator --tail=50
```

**Common causes:**
| Cause | Fix |
|-------|-----|
| KEDA `TriggerAuthentication` Workload Identity token expired or pod restarted | Restart KEDA operator pod: `kubectl rollout restart deployment/keda-operator -n keda` |
| Service Bus namespace name incorrect in ScaledObject | Compare ScaledObject spec with `az servicebus namespace show` output |
| Queue name mismatch (typo in manifest) | Verify `queueName` in ScaledObject matches actual queue name |
| KEDA reading wrong queue (e.g., a Redis trigger misconfiguration) | Verify trigger type is `azure-servicebus`, not `redis` — this was the exact pre-production failure ⚠️ |

---

### Failure 2 — Argo Rollouts Analysis Fails Immediately

**Symptom:** Rollout pauses at step 1; analysis template `assessment-quality` immediately reports failure.

**Diagnosis:**
```bash
kubectl argo rollouts get rollout underwriting-agent -n underwriting
kubectl describe analysisrun -n underwriting | grep -A 20 "Message:"
```

**Common causes:**
| Cause | Fix |
|-------|-----|
| New pods not yet processing any messages (analysis runs before queue warms) | Increase `initialDelay` in AnalysisTemplate (add `initialDelay: 3m`) |
| Application Insights query returns no data (workspace connectivity) | Verify App Insights connection string is correct in AnalysisTemplate |
| Error rate query returns null (no assessments processed yet) | Analysis template should handle null as 0 (`coalesce(result[0], 0) < 0.01`) |

---

### Failure 3 — Azure SQL Connection Failure After Rotation

**Symptom:** `underwriting-agent` pods return `database_unavailable` errors; Azure SQL is reachable but auth fails.

**Diagnosis:** This failure mode applies only to non-MI credential-based connections (e.g., Redis). Azure SQL uses `Authentication=ActiveDirectoryMsi` — there is no credential to rotate. If Azure SQL auth fails, the cause is always MI token expiry or misconfigured database role.

```bash
# Verify MI database role membership (connect via Azure portal query editor)
SELECT name, type_desc FROM sys.database_principals WHERE name LIKE 'mi-underwriting%'
```

**Common causes for Redis/Key Vault credential failures:**
| Cause | Fix |
|-------|-----|
| ESO not syncing (Key Vault connectivity issue) | Check ESO logs: `kubectl logs -n external-secrets -l app.kubernetes.io/name=external-secrets` |
| Reloader not triggering rolling restart | Verify `secret.reloader.stakater.com/reload` annotation on Deployment |
| Pool recycling not clearing stale connections | Force rolling restart: `kubectl rollout restart deployment/underwriting-agent -n underwriting` |

---

### Failure 4 — Content Safety Profile Silently Reset

**Symptom:** Content Safety block rate drops to 0%; PII reconstruction test cases pass through unblocked.

**Diagnosis:**
```bash
az cognitiveservices account show \
  --name underwriting-content-safety \
  --resource-group underwriting-prod-rg \
  --query "properties.customSubDomainName"
# Then retrieve profile via REST API and compare to profile_baseline.json
```

**Cause:** Azure platform update to the Content Safety service resets custom profiles. This is a known platform behavior. The pre-prod promotion Content Safety gate (Section 9 of this document) exists specifically to catch this before it reaches production.

**Fix:** Re-apply the blocklist configuration via Azure Content Safety REST API using the terms in `evals/content_safety/blocklist_terms.txt` (create this file if not yet committed — see Section 9). Re-run validation smoke tests. Document incident and platform update timing for compliance audit trail.

---

### Failure 5 — Evaluation Gate Flaky (Non-Deterministic Failures)

**Symptom:** CI evaluation fails for recommendation_accuracy or faithfulness on different cases each run; no consistent pattern.

**Diagnosis:** Non-determinism indicates the evaluation is hitting live data paths that should be mocked.

**Common causes:**
| Cause | Fix |
|-------|-----|
| Evaluation hitting staging Azure OpenAI with temperature > 0 | Synthesizer evaluation flow must set `temperature=0` — reproducible outputs |
| External API mocks returning variable responses | Verify mock-services is pinned to deterministic response fixtures |
| Golden dataset connection to wrong index (cross-env contamination) | Verify `AI_SEARCH_INDEX_NAME` in evaluation job points to `policy-chunks-qa` not `policy-chunks-staging` |

---

*End of AZUREFOUNDRY_CICD.md*
> **Document status:** v1.0 — Operational reference
> **Source files:** AZUREFOUNDRY_PLATFORM_BLUEPRINT.md · AZUREFOUNDRY_DESIGN.md · AZUREFOUNDRY_INFRASTRUCTURE.md
