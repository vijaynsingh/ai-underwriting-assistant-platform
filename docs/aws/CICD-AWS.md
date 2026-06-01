# CI/CD — AI Underwriting Assistant Platform

Complete CI/CD strategy for the Life Insurance Underwriting Platform. All four pipeline files
described in this document are fully implemented in `.github/workflows/`.

---

## Table of Contents

1. [CI/CD Overview](#1-cicd-overview)
2. [Why CI/CD Is Different for AI Applications](#2-why-cicd-is-different-for-ai-applications)
3. [Application Pipeline](#3-application-pipeline)
4. [Infrastructure Pipeline](#4-infrastructure-pipeline)
5. [Evaluation Gate](#5-evaluation-gate)
6. [Deployment Flow to AWS](#6-deployment-flow-to-aws)
7. [Environment Promotion Strategy](#7-environment-promotion-strategy)
8. [Rollback Strategy](#8-rollback-strategy)
9. [Security in CI/CD](#9-security-in-cicd)
10. [Terraform vs Helm Boundary](#10-terraform-vs-helm-boundary)
11. [Local Developer Workflow](#11-local-developer-workflow)
12. [Observability After Deployment](#12-observability-after-deployment)
13. [Failure Scenarios](#13-failure-scenarios)
14. [Interview Answer](#14-interview-answer)

---

## 1. CI/CD Overview

### Four Pipelines, Two Concerns

The system has four GitHub Actions workflows split across two orthogonal concerns:

| File | Trigger | Purpose |
|---|---|---|
| `app-ci.yml` | PR or push to `main` touching `services/`, `shared/`, `evals/` | Validate application code quality |
| `app-deploy-aws.yml` | Merge to `main` or tag `v*` | Build images, deploy to EKS, run eval gate |
| `infra-plan-aws.yml` | PR touching `infra/terraform-aws/` | Show infra change plan to reviewers |
| `infra-apply-aws.yml` | Merge to `main` or `workflow_dispatch` | Apply Terraform changes to AWS |

Application and infrastructure pipelines are **completely separate**. A code change never
triggers a Terraform apply, and a Terraform change never triggers an image build.

### Core Design Principles

- **Code quality gates run on every PR** — failing lint, type errors, or failing unit tests
  block merge before any image is ever built.
- **AI quality gates run on every staging deploy** — the LangSmith eval suite must pass
  before a staging deployment is considered stable enough to promote to production.
- **No static AWS credentials anywhere** — GitHub OIDC federation exchanges short-lived
  tokens for AWS access; the CI environment is as credential-minimal as the runtime pods.
- **Rollback is automatic for Helm failures** — the deploy job failure triggers an
  unconditional `helm rollback` job without human intervention.
- **Prod always requires human approval** — GitHub Environments protection rules enforce
  this at the platform level, not just in YAML logic.

---

## 2. Why CI/CD Is Different for AI Applications

### Traditional Tests Are Not Enough

In a conventional service, passing unit and integration tests means the service behaves
correctly. For an LLM-powered service, a valid code change can:

- Modify the prompt or retrieved context, shifting the LLM's output distribution
- Change retrieval ranking, causing different policy chunks to reach the synthesizer
- Update model version or temperature, producing systematically different recommendations

All of these changes can pass every unit test — the code is syntactically correct and the
API contracts are satisfied — while changing 15–20% of underwriting recommendations. That
is a compliance and quality failure that only shows up when you run labeled inputs through
the full workflow and compare outputs to ground truth.

### LLM Behavior Can Regress Without Code Failing

The underwriting platform has a 50-case golden dataset covering all six life insurance lines
of business (term_life, whole_life, ul, iul, gul, vul) with known-correct labels for
recommendation, confidence floor, required rules, and required citations.

Running this dataset through the full workflow after every staging deploy catches:
- Prompt regressions (LLM starts declining cases it previously approved)
- Retrieval regressions (wrong chunks reaching the synthesizer)
- Rule engine regressions (rules passing that should fail)
- Structural regressions (output schema missing required fields)

### Evals Are Deploy Gates, Not Optional Reports

The post-deploy eval job in `app-deploy-aws.yml` exits with code 1 when any blocking evaluator
fails. GitHub Actions propagates this exit code and fails the workflow. The pipeline does
not continue; no prod promotion can happen from a staging deployment that failed evals.

This is not a reporting step. It is a hard gate.

### LangSmith Provides Regression Visibility Over Time

Every post-deploy eval run pushes results to a named LangSmith experiment under the project
`staging-underwriting-evals`. The CI pipeline (`app-ci.yml`) does not run evals — only
the staging post-deploy job does. Because results are stored historically, a reviewer can
open LangSmith and see whether recommendation accuracy has been trending toward the threshold
before it actually fails — giving early warning before a deployment blocks.

---

## 3. Application Pipeline

### Pipeline Files

```
.github/workflows/app-ci.yml      Runs on every PR and push to main
.github/workflows/app-deploy-aws.yml  Runs on merge to main or tag v*
```

### Trigger Path Filters

Both pipelines use `paths:` filters so they only run when application code changes:

```yaml
paths:
  - "services/**"
  - "shared/**"
  - "evals/**"
```

A change to `infra/terraform-aws/` does not trigger the app pipeline; a change to `services/`
does not trigger the infra pipeline. This prevents irrelevant runs and reduces cost.

### PR Validation — `app-ci.yml`

Jobs run in dependency order: `lint` → `unit-tests` → (`integration-tests` + `build` in parallel).

```
checkout
→ setup Python 3.12 + install uv
→ install shared/ and all service packages
→ ruff lint (check)
→ ruff format (--check)
→ mypy (shared/, underwriting-api, underwriting-agent, document-ingestion)
→ unit tests (matrix: shared, underwriting-api, underwriting-agent, document-ingestion)
   └── pytest tests/unit/ --cov=src --cov-fail-under=80
→ [parallel]
   ├── integration tests (docker-compose stack: postgres, redis, mock-services)
   │   └── pytest tests/integration/ --timeout=60
   └── build Docker images (build only, no push; cache to GitHub Actions cache)
```

**Why each stage exists:**

| Stage | Why |
|---|---|
| `ruff lint` | Enforces code style and catches common errors (unused imports, undefined names). Line length 100, rules E/F/I/UP/B/SIM. Failing this early saves the rest of the pipeline. |
| `ruff format --check` | Consistent formatting across all contributors. `ruff` replaces black + isort in a single pass. |
| `mypy` | Static type checking in strict mode. Catches type mismatches at the API boundary (e.g., `Optional[str]` passed to a `str` parameter) before they reach runtime. |
| `unit tests` | Run in a 4-service matrix — each service is tested in isolation with no external dependencies. Minimum 80% coverage gate on `src/` business logic. |
| `integration tests` | Spin up real postgres (with pgvector extension) + redis + mock-services via docker-compose. Run Alembic migrations. Tests verify the full request path including DB writes and queue enqueue. `EMBEDDING_PROVIDER=fake` avoids real OpenAI calls. |
| `build images` | Verifies Dockerfiles are syntactically correct and all `COPY` paths exist. Catches packaging errors before the deploy pipeline. No ECR push on PRs — no AWS credentials required for CI. |

**Concurrency guard:**

```yaml
concurrency:
  group: app-ci-${{ github.ref }}
  cancel-in-progress: true
```

If a developer pushes two commits quickly, the first run is cancelled when the second
starts. This prevents queued runs from consuming runner minutes on stale code.

**Integration test constraint:** The integration test job is skipped for draft PRs
(`if: github.event_name == 'push' || !github.event.pull_request.draft`). Draft PRs only
run lint and unit tests, reducing feedback time for work-in-progress branches.

### Merge/Tag Deployment — `app-deploy-aws.yml`

Triggered when a commit lands on `main` (→ staging) or a tag matching `v*` is pushed
(→ prod).

```
setup (determine environment + image_tag = github.sha)
→ push-images (ECR)
   ├── build and push underwriting-api     → ECR:sha + ECR:latest
   ├── build and push underwriting-agent   → ECR:sha + ECR:latest
   └── build and push document-ingestion   → ECR:sha + ECR:latest
→ deploy (Helm)
   ├── aws eks update-kubeconfig
   ├── helm upgrade --install underwriting-api   (--values helm/values/{env}.yaml --set image.tag={sha})
   ├── helm upgrade --install underwriting-agent
   └── helm upgrade --install document-ingestion
→ post-deploy-evals  [staging only]
   └── python evals/run_evals.py --mode full --subset all --langsmith
       (exit 1 if any blocking evaluator fails → blocks prod promotion)
→ rollback  [triggers only if deploy job fails]
   ├── helm rollback underwriting-api
   ├── helm rollback underwriting-agent
   └── helm rollback document-ingestion
```

**Why `image_tag = github.sha`:** The SHA is immutable and unique. Using it as the image
tag means every deployment is pinned to an exact commit. Rolling back means re-deploying
a prior SHA — there is no ambiguity about what code is running.

**Why `--wait --timeout 5m` on Helm:** Helm waits for all pods to reach `Ready` state
before the step completes. If a pod crashloops (bad config, missing secret, OOM), Helm
returns non-zero and the rollback job fires. Without `--wait`, Helm returns 0 immediately
after submitting the manifest, and a broken deploy appears to succeed.

**Why post-deploy evals only on staging:** Staging is the final gate before production.
Running the full 50-case eval suite against a real deployed environment verifies that the
service functions end-to-end after the Helm deploy, not just in a docker-compose test
harness. Production deploys are promoted from tagged images that have already passed this
gate on staging.

---

## 4. Infrastructure Pipeline

### Pipeline Files

```
.github/workflows/infra-plan-aws.yml   Runs on PR touching infra/terraform-aws/
.github/workflows/infra-apply-aws.yml  Runs on merge to main or workflow_dispatch
```

### PR Validation — `infra-plan-aws.yml`

Runs against `dev` and `staging` environments in parallel (matrix):

```
checkout
→ configure AWS credentials (OIDC) → role: github-actions-infra-plan
→ terraform fmt -check -recursive
→ terraform init
   -backend-config bucket={TF_STATE_BUCKET}
   -backend-config key={environment}/underwriting-platform.tfstate
   -backend-config dynamodb_table=terraform-state-locks
→ terraform validate
→ terraform plan -var-file=environments/{env}.tfvars -out=tfplan
→ post plan output as PR comment (via github-script)
   ✅ Plan succeeded / ❌ Plan failed
   Full plan output (truncated to 60,000 chars for GitHub comment limit)
→ fail job if plan failed
```

The `prod` environment is excluded from the PR plan matrix — `infra-plan-aws.yml` has no
`workflow_dispatch` trigger. A production plan runs automatically as a pre-flight
verification step inside `infra-apply-aws.yml`, immediately before the apply, when triggered
via `workflow_dispatch --environment prod`. This prevents accidental exposure of production
resource details in PR comments on a shared repository.

**Why post the plan as a PR comment:** Reviewers can see exactly what AWS resources will
be created, modified, or destroyed before approving the merge. A `~ 3 to modify` line on
an RDS instance is immediately visible without anyone having to run Terraform locally.

### Apply — `infra-apply-aws.yml`

```
push to main (auto)
or workflow_dispatch (manual, any environment including prod)
→ configure AWS credentials (OIDC)
   → role: github-actions-infra-apply-{environment}
   (separate scoped role per environment)
→ terraform init (same backend config as plan)
→ terraform plan -var-file=environments/{env}.tfvars -out=tfplan
   (pre-apply verification — ensures no drift between plan and apply)
→ terraform apply tfplan
→ capture outputs (cluster_name, s3_documents_bucket, kubeconfig_command)
→ aws ssm put-parameter /underwriting/{env}/cluster-name
   (makes cluster name discoverable by app-deploy without hardcoding in GitHub Secrets)
→ GitHub Step Summary: cluster name, bucket name, kubeconfig command
```

**Dev applies automatically** on merge to `main`. When triggered by a push (not
`workflow_dispatch`), `github.event.inputs.environment` is empty and `TARGET_ENV` defaults
to `'dev'`. **Staging and production require a manual `workflow_dispatch`** with an explicit
`environment` input. **Production additionally requires a reviewer approval** — the `prod`
job uses the GitHub `environment: prod` setting; GitHub Environments protection rules
enforce required reviewers before any AWS API calls are made. This is a platform-level
gate, not a YAML `if:` condition that can be bypassed.

### Why Infra Pipeline Is Separate

1. **Different risk profiles.** An app deployment that fails can be rolled back in 30
   seconds with `helm rollback`. A Terraform apply that destroys an RDS instance requires a
   restore from backup. These need different approval gates and reviewers.

2. **Different cadence.** Application code ships multiple times a day. Infrastructure
   changes (VPC, EKS node groups, RDS instance class) ship once a week or less. Coupling
   them adds noise to both pipelines.

3. **Different credentials.** The app deploy role needs ECR write and EKS update. The
   infra apply role needs full Terraform permissions including IAM and VPC. Separation
   enforces least privilege — the app pipeline never touches infrastructure.

4. **Separate state files.** Each environment has its own Terraform state key in S3
   (`dev/underwriting-platform.tfstate`, `staging/...`, `prod/...`). DynamoDB locking
   prevents concurrent applies. The infra pipeline is the only authorized writer to these
   state files.

---

## 5. Evaluation Gate

### The Golden Dataset

**File:** `evals/datasets/golden_cases.json`

- 50 labeled cases covering all six life insurance lines of business
- Distribution: 40% approve, 30% decline, 30% refer
- Edge cases included: OFAC hits, STOLI risk declines, table rating referrals, low-confidence
  syntheses, blocker rule failures, missing medical history
- Each case specifies: `expected.recommendation`, `expected.confidence_min`,
  `expected.rules_that_must_pass`, `expected.rules_that_must_fail`,
  `expected.sections_that_must_be_cited`

### Dataset Subsets

The eval runner supports three subsets to balance speed vs. coverage at different pipeline stages:

| Subset | Cases | When Used | Purpose |
|---|---|---|---|
| `smoke` | 10 | Local dev (`python evals/run_evals.py`) | Sanity check — 2 representative cases per LOB |
| `ci` | 25 | Local pre-push validation | Broader coverage — 5 cases per LOB, representative distribution |
| `all` | 50 | Post-deploy staging gate (automated) | Full coverage including all edge cases |

> **Note:** The CI pipeline (`app-ci.yml`) does not run evals automatically. The `smoke`
> and `ci` subsets are for local developer use. Only `--subset all` runs in the pipeline,
> inside `app-deploy-aws.yml`'s `post-deploy-evals` job after a staging Helm deploy.

The post-deploy eval job in `app-deploy-aws.yml` runs `--subset all` — every case, every time.

### Evaluators and Thresholds

Thresholds are defined in `evals/config.py` and match the CLAUDE.md contract:

| Evaluator | Threshold | Blocking | What It Catches |
|---|---|---|---|
| `recommendation_accuracy` | ≥ 90% | **Yes** | LLM recommending approve when expected is decline (or vice versa) |
| `faithfulness` | ≥ 0.80 | **Yes** | LLM making claims not grounded in the retrieved policy chunks (hallucination) |
| `rule_coverage` | 100% | **Yes** | A required rule absent from the output — compliance gap |
| `human_review_routing` | ≥ 90% | **Yes** | Cases that should go to human review not being routed there |
| `structured_output_validity` | 100% | **Yes** | Output schema missing required fields — API contract violation |
| `citation_precision` | ≥ 75% | No (warning) | Cited chunks not relevant to the decision — noise, not wrong |
| `p95_latency_seconds` | ≤ 45 s | No (warning) | Performance degradation — worth investigating, not blocking |
| `risk_band_accuracy` | ≥ 80% | No (warning) | Composite risk score in wrong band — directional quality signal |

**Why the blocking/warning split:** Accuracy, faithfulness, rule coverage, routing, and
structural validity failing means the system is producing wrong answers that could result
in incorrect insurance decisions. These must not deploy. Citation precision and latency
failing means quality is degraded but the system is not actively producing wrong answers —
worth fixing, but not a production emergency.

### How the Gate Works in CI

The eval runner exits with code 1 when any blocking evaluator fails. GitHub Actions
propagates this as a job failure:

```python
# evals/run_evals.py (simplified)
all_passed, _ = check_thresholds(agg, config.thresholds, latency_results)
sys.exit(0 if all_passed else 1)
```

No explicit threshold-checking logic is needed in the YAML — the exit code is the signal.

### LangSmith Experiment Tracking

When `--langsmith` is passed (as in the post-deploy job), every case result is pushed to
LangSmith as a named experiment under `staging-underwriting-evals`. Each experiment is
tagged with `lob`, `recommendation`, `workflow_version`, and `environment`. Reviewers can
compare experiment results across deploys to see whether accuracy is trending toward a
threshold before it fails.

---

## 6. Deployment Flow to AWS

### Application Deployment Flow

```mermaid
flowchart TD
    A[Developer opens PR] --> B[app-ci: lint + mypy]
    B --> C[app-ci: unit tests\n4 services in matrix]
    C --> D[app-ci: integration tests\ndocker-compose stack]
    C --> E[app-ci: Docker build\nbuild only, no push]
    D --> F{PR approved\n+ CI green?}
    E --> F
    F -- No --> G[Block merge]
    F -- Yes --> H[Merge to main]
    H --> I[app-deploy: setup\ndetermine env = staging]
    I --> J[app-deploy: push-images\nBuild + push to ECR\nimage tag = github.sha]
    J --> K[app-deploy: deploy\nhelm upgrade --install\n3 services]
    K --> L{Helm --wait\nsucceeded?}
    L -- No --> M[rollback job fires\nhelm rollback all 3 services]
    L -- Yes --> N[post-deploy-evals\nrun_evals.py --mode full\n--subset all --langsmith]
    N --> O{All blocking\nevaluators pass?}
    O -- No --> P[Eval gate fails\nNo prod promotion\nInvestigate in LangSmith]
    O -- Yes --> Q[Staging deploy stable\nTag v* to promote to prod]
    Q --> R[app-deploy: setup\ndetermine env = prod]
    R --> S[GitHub Environments\nManual approval required]
    S --> T[app-deploy: push-images → deploy\nprod cluster]
    T --> U[Production live]
```

### Infrastructure Deployment Flow

```mermaid
flowchart TD
    A[Engineer opens infra PR] --> B[infra-plan: terraform fmt check]
    B --> C[infra-plan: terraform validate]
    C --> D[infra-plan: terraform plan\ndev + staging in matrix]
    D --> E[Post plan as PR comment\n✅ or ❌ per environment]
    E --> F{PR approved?}
    F -- No --> G[Block merge]
    F -- Yes --> H[Merge to main]
    H --> I[infra-apply: terraform init]
    I --> J[infra-apply: terraform plan\npre-apply verification]
    J --> K[infra-apply: terraform apply\ndev auto on push to main]
    K --> L[Capture outputs\ncluster_name → SSM]
    L --> M[Dev infra updated\nEKS / RDS / Redis / ALB]
    M --> N{Need staging or\nprod apply?}
    N -- Yes --> O[workflow_dispatch\nenvironment = staging or prod]
    O --> P{environment = prod?}
    P -- Yes --> Q[GitHub Environments\nManual approval required]
    P -- No --> S[infra-apply: apply staging]
    Q --> R[infra-apply: apply prod]
    S --> T[Staging infra updated]
    R --> U[Production infra updated]
```

---

## 7. Environment Promotion Strategy

### Environments and Triggers

| Environment | App Deploy Trigger | Infra Deploy Trigger | Approval Required | Eval Subset | Rollback Strategy |
|---|---|---|---|---|---|
| `local` | `docker compose up` | N/A | None | `smoke` (manual) | `docker compose down && up` |
| `dev` | Manual `workflow_dispatch` only | Push to `main` (auto) | None | Not run automatically | Re-run pipeline |
| `staging` | Merge to `main` (auto) | `workflow_dispatch` (manual) | None | `all` (50 cases, blocking) | `helm rollback` (automatic on Helm failure) |
| `prod` | Tag `v*` | `workflow_dispatch` (manual) | **Yes — GitHub Environments** | Not re-run (promoted from staging) | `helm rollback` or `helm upgrade --set image.tag={prior-sha}` |

### Promotion Path

```
local → docker-compose stack, no AWS
  │
  ▼
dev → deployed manually or on infra changes; used for infrastructure testing
  │
  ▼
staging → auto-deployed on every merge to main; full eval gate required
  │  (eval gate passes)
  ▼
prod → deployed on tag v*; requires human approval in GitHub Environments
```

**Why dev app deploys are manual-only:** The `dev` environment is primarily used for
infrastructure validation — testing new Terraform modules, node group configurations, or
network changes. It does not receive every application commit automatically; engineers
trigger `workflow_dispatch` when they need an application deployment there. This avoids
flooding a shared dev environment with every code change that merges to main. The infra
pipeline *does* auto-apply to dev on every merge to main that touches `infra/terraform-aws/`.

**Why staging uses `all` eval subset and not `ci`:** The `ci` subset (25 cases) is
balanced for speed on PRs. The `all` subset (50 cases) includes all edge cases — OFAC
hits, STOLI risk declines, table rating boundary cases — that are underrepresented in the
smaller subset. The post-deploy staging gate is the last automated quality check before
production, so it runs every case.

**Why prod does not re-run evals:** Production deploys are promoted from staging image
tags that have already passed the full eval suite. Re-running evals against production
would make the deployment slower and would run the eval workflow against live production
traffic with real API keys. The bet is: if staging passed with the same image, production
will behave identically.

---

## 8. Rollback Strategy

### Helm Rollback (Application)

Helm maintains a release history. Each `helm upgrade` creates a new revision. Rolling back
redeploys the prior revision — including the prior image tag and prior ConfigMap values.

**Automatic rollback on deploy failure:**

The `rollback` job in `app-deploy-aws.yml` fires whenever the `deploy` job fails:

```yaml
rollback:
  needs: [setup, deploy]
  if: failure() && needs.deploy.result == 'failure'
  steps:
    - helm rollback underwriting-api --namespace underwriting
    - helm rollback underwriting-agent --namespace underwriting
    - helm rollback document-ingestion --namespace underwriting
```

This covers pod crashloops, OOMKilled pods, and failed readiness probes — any condition
that causes `helm upgrade --wait` to return non-zero.

**Manual rollback to a specific image tag:**

```bash
# Roll back to a specific commit SHA
helm upgrade underwriting-api helm/charts/underwriting-api \
  --namespace underwriting \
  --values helm/values/aws-prod.yaml \
  --set image.tag={prior-sha} \
  --wait
```

### Rollback on Eval Gate Failure

If post-deploy evals fail on staging, the Helm deploy itself succeeded — the pods are
running the new code. The eval failure means the new code produces wrong answers on the
golden dataset.

Recovery options:
1. Investigate the LangSmith experiment to identify which evaluator failed and on which
   cases.
2. If caused by a prompt or retrieval change, revert the specific commit and re-deploy.
3. If the threshold itself was too tight (false positive), adjust `evals/config.py` with
   a separate PR after human review.
4. In an emergency, manually roll back the Helm release to the prior revision.

There is no automatic Helm rollback on eval failure — the pods are running correctly; the
quality issue needs investigation before action. An automatic rollback on eval failure
would create a loop if the root cause is not fixed.

### Terraform Rollback Considerations

Terraform does not have a native rollback command. Recovery options in order of preference:

1. **Re-run Terraform with previous code:** Revert the infra PR and merge. The next
   `infra-apply` run will compute the diff back to the prior state and apply it.

2. **Use state from S3 versioning:** If state is corrupted, restore a prior version of the
   `.tfstate` file from S3 (versioning is enabled with Object Lock). Then run `terraform
   apply` from the restored state.

3. **Targeted destroy + recreate:** For individual resources (e.g., a misconfigured
   security group), use `terraform destroy -target` followed by `terraform apply -target`.

**Terraform applies are designed to be forward-only.** The separation of plan and apply
pipelines, combined with required reviewers on the `prod` environment, means destructive
changes are reviewed before they land. The rollback story for infrastructure is deliberate
reversion, not an automated undo.

### Database Migration Rollback Policy

Alembic migrations are applied during the integration test setup in CI (`alembic upgrade
head` via docker-compose). For staging and production deployments, migrations run before
the new application pods replace the old ones — keeping schema and code in sync.

Policy:
- Every migration must have a corresponding `downgrade()` function.
- Destructive migrations (dropping columns, dropping tables) require a two-phase approach:
  1. Phase 1: mark column as deprecated in application code, deploy, verify no writes
  2. Phase 2: drop column in a separate migration, deploy
- If a migration must be rolled back, `alembic downgrade -1` is the recovery path.
- Data migrations (backfills) must be idempotent — safe to run twice.

---

## 9. Security in CI/CD

### GitHub OIDC Federation — No Static AWS Keys

The pipeline never stores AWS access keys as GitHub Secrets. Instead:

1. GitHub issues a short-lived OIDC token to the Actions runner for the current job.
2. The runner calls `sts:AssumeRoleWithWebIdentity`, presenting the OIDC token.
3. AWS STS validates the token against the cluster's OIDC provider and returns temporary
   credentials (15-minute TTL by default).
4. The job uses these credentials for ECR push, EKS update, or Terraform apply.

When the job ends, the credentials expire. If a runner is compromised, the credentials
it holds are short-lived and cannot be reused after the job completes.

```yaml
# In every job that needs AWS access:
permissions:
  id-token: write   # Allows GitHub to mint the OIDC token
  contents: read

steps:
  - uses: aws-actions/configure-aws-credentials@v4
    with:
      role-to-assume: arn:aws:iam::ACCOUNT_ID:role/github-actions-app-deploy
      aws-region: us-east-1
```

### Least Privilege Deploy Roles

Four IAM roles, each scoped to exactly what it needs:

| Role | Used By | Permissions |
|---|---|---|
| `github-actions-app-deploy` | `app-deploy-aws.yml` | ECR `BatchCheckLayerAvailability`, `PutImage`, `InitiateLayerUpload`; EKS `DescribeCluster`; SSM `GetParameter` (for cluster name) |
| `github-actions-infra-plan` | `infra-plan-aws.yml` | Terraform read-only: `ec2:Describe*`, `eks:Describe*`, `rds:Describe*`; S3 state bucket read; DynamoDB lock acquire/release |
| `github-actions-infra-apply-dev` | `infra-apply-aws.yml` (dev) | Full Terraform permissions scoped to `dev`-prefixed resources |
| `github-actions-infra-apply-prod` | `infra-apply-aws.yml` (prod) | Full Terraform permissions scoped to `prod`-prefixed resources; requires separate manual approval |

Trust policies are scoped to repository + branch:

```json
{
  "Condition": {
    "StringEquals": {
      "token.actions.githubusercontent.com:sub":
        "repo:your-org/ai-underwriting-platform:ref:refs/heads/main"
    }
  }
}
```

A PR branch cannot assume these roles. Only `main` and tagged pushes can trigger the
deploy role assumption.

### Application Secrets Never Touch CI

Application secrets (database credentials, OpenAI API key, LangSmith key) are stored in AWS
Secrets Manager. They are pulled into pods at runtime via External Secrets Operator →
Kubernetes Secret → pod environment variable. The CI pipeline never sees these values.
GitHub Secrets for the pipeline contain only:

- `AWS_ACCOUNT_ID` (not a credential — used to construct ARNs and ECR URLs)
- `TF_STATE_BUCKET` (S3 bucket name — not a credential)
- `LANGSMITH_API_KEY` (needed by the eval job to push experiment results)
- `OPENAI_API_KEY` (needed by the faithfulness LLM-as-judge evaluator and full-mode evals in CI)
- `API_SERVICE_ROLE_ARN`, `AGENT_SERVICE_ROLE_ARN`, `INGESTION_SERVICE_ROLE_ARN` (IAM role ARNs for IRSA annotation in Helm values)
- `ACM_CERT_ARN`, `API_HOSTNAME`, `STAGING_API_URL` (infra identifiers, not credentials)

### Secrets Not Printed in Logs

GitHub Actions automatically redacts values stored in Secrets from log output. The OIDC
token itself is never logged. Terraform outputs are captured to `GITHUB_OUTPUT` (not
printed to the log) except for explicitly selected non-sensitive values (cluster name,
bucket name).

---

## 10. Terraform vs Helm Boundary

### What Terraform Owns

Terraform provisions and manages all **AWS infrastructure** — resources that exist
independently of which application version is running:

- **Network:** VPC, subnets (public/private/isolated), route tables, NAT gateways, security groups
- **EKS:** Cluster control plane, node groups (system: m6i.large; application: m6i.xlarge), OIDC provider
- **RDS:** PostgreSQL 16 instance, subnet group, parameter group, Secrets Manager rotation
- **ElastiCache:** Redis cluster, subnet group
- **IAM:** IRSA roles for each service account, GitHub Actions deploy roles, trust policies
- **S3:** Documents bucket, audit bucket — with versioning, KMS encryption, and Object Lock
- **ECR:** Container registries for all four service images
- **ALB Controller prerequisites:** IAM policy for the AWS Load Balancer Controller

**Terraform does not deploy application code.** It provisions the platform that application
code runs on.

### What Helm Owns

Helm packages and deploys all **Kubernetes workloads** — resources that change with every
application release:

- **Deployments:** Pod specs, resource requests/limits, environment variable references
- **Services:** ClusterIP services for intra-cluster routing
- **Ingress:** ALB Ingress resource with path rules and annotations (cert ARN, target type)
- **ConfigMaps:** Non-secret application configuration
- **HorizontalPodAutoscalers:** CPU-based scaling rules (2–10 replicas for underwriting-api)
- **ServiceAccounts:** K8s service accounts annotated with IRSA role ARNs

### Why This Separation Matters

1. **Lifecycle alignment.** Infrastructure changes happen infrequently and require careful
   review. Application deployments happen many times a day and must be fast. Mixing them
   in a single deployment unit makes both slower and riskier.

2. **Rollback semantics.** `helm rollback` is a 30-second operation that reverts to the
   prior Kubernetes workload state. Terraform has no equivalent rollback — it is
   forward-only. If both infra and app were in one Helm chart, you couldn't roll back
   without also needing Terraform to undo infra changes.

3. **Credential separation.** The Helm deploy role needs EKS access. The Terraform apply
   role needs IAM, VPC, and RDS access. Keeping them separate enforces least privilege.

4. **Drift detection.** Terraform state tracks the expected state of AWS resources.
   Kubernetes workloads are tracked by Helm release history. Running `terraform plan`
   shows infrastructure drift; `helm diff` shows workload drift. If both lived in the same
   tool, you'd lose one or the other visibility.

5. **The ordering invariant.** Terraform must run before Helm. The EKS cluster, IAM roles,
   and ECR registries must exist before Helm can deploy workloads. The pipeline enforces
   this: infra pipeline creates the cluster; app pipeline deploys to it.

---

## 11. Local Developer Workflow

### Full Stack in One Command

```bash
docker compose up -d
```

Starts: postgres (with pgvector extension), redis, mock-services (MIB, Rx Check, OFAC,
Financial Review, Life History mocks on port 8003), underwriting-api (port 8000),
underwriting-agent (port 8001), document-ingestion (port 8002), prometheus, grafana.

No AWS credentials required. No Okta connection required (dev auth bypass active when
`ENVIRONMENT=local`).

### Running Tests Locally

```bash
# Unit tests (any service)
cd services/underwriting-api
uv run pytest tests/unit/ -v

# Integration tests (requires docker-compose stack running)
uv run pytest tests/integration/ -v --timeout=60

# All services at once (matches CI matrix)
for svc in shared services/underwriting-api services/underwriting-agent services/document-ingestion; do
  cd $svc && uv run pytest tests/unit/ -v && cd -
done
```

### Running Smoke Evals Locally

```bash
# Default: fake runner, smoke subset (10 cases), no real services needed
python evals/run_evals.py

# Specific LOB
python evals/run_evals.py --lob term_life

# Full suite in fake mode
python evals/run_evals.py --subset all

# Single case by ID
python evals/run_evals.py --case-id case-01
```

The `fake` mode uses a deterministic mock runner — no real LangGraph workflow, no database,
no LLM calls. It is fast (~2 seconds for 50 cases) and suitable for verifying eval
infrastructure changes without needing a running stack.

### Frontend Demo Tool

Open `frontend/index.html` via a local HTTP server (required for CORS to work with
the running API):

```bash
python -m http.server 3000 --directory frontend
# then open http://localhost:3000/index.html in a browser
```

`CORSMiddleware` is already active in `underwriting-api/main.py` when `ENVIRONMENT=local`.
Use the pre-filled sample applications to submit and watch results poll in.

### Before Pushing

```bash
# Lint + format check
uv run ruff check services/ shared/
uv run ruff format --check services/ shared/

# Type check
uv run mypy services/underwriting-api/src/
uv run mypy services/underwriting-agent/src/

# Smoke evals
python evals/run_evals.py --subset smoke

# Check logs for structured JSON
docker compose logs underwriting-api | head -20 | python -m json.tool
```

---

## 12. Observability After Deployment

### Health and Readiness Probes

Before declaring a deploy successful, Kubernetes checks both probes on every pod:

- **Liveness (`/health`):** Returns 200 when the process is running. If it fails, K8s
  restarts the pod. Helm `--wait` keeps the release pending until all pods pass liveness.

- **Readiness (`/ready`):** Returns 200 when both the database and Redis are reachable.
  Returns 503 when either is unreachable. K8s removes non-ready pods from Service
  endpoints — traffic stops routing to them until they recover. This prevents a healthy-
  looking pod from receiving requests while its dependencies are down.

### Prometheus / Grafana

After a successful deploy, the underwriting dashboard in Grafana (`localhost:3001` local,
`/grafana` via ALB in AWS) shows:

- `underwriting_assessments_total` by `status` and `lob` — verifies the new version is
  processing requests
- `underwriting_workflow_node_duration_seconds` — shows if any node latency regressed
- `underwriting_llm_token_usage_total` — verifies LLM calls are happening (not being
  short-circuited by an error path)
- `underwriting_human_review_queue_depth` — ensures routing behavior did not shift

A deploy that causes zero assessments to complete within 5 minutes of traffic is a signal
to investigate, even if all pods are `Ready`.

### LangSmith Traces

In staging and production, every LangGraph workflow execution is traced in LangSmith under
`staging-underwriting-agent` or `prod-underwriting-agent`. After a deploy:

1. Submit a test application via the API or frontend.
2. Open LangSmith and find the run by `application_id`.
3. Inspect: which chunks were retrieved, what the synthesizer received, what was output,
   which nodes ran and how long each took.

LangSmith is the primary tool for debugging incorrect recommendations. Prometheus shows
_that_ something went wrong; LangSmith shows _why_.

### Correlation IDs and Log Querying

Every request is assigned a `trace_id` by `CorrelationMiddleware` and returned in the
`X-Correlation-ID` response header. The `trace_id`, `run_id`, and `application_id` appear
on every log line in every service.

To trace a single assessment end-to-end across all three services:

```bash
# In Loki (or grep on local docker-compose logs):
{service=~"underwriting-.*"} | json | application_id = "uuid-here"

# On local docker-compose:
docker compose logs --follow | grep '"application_id":"uuid-here"' | jq .
```

### Post-Deploy Smoke Verification

After any production deploy, run a manual smoke check:

```bash
# Health check
curl https://api.underwriting.example.com/health

# Readiness check (DB + Redis)
curl https://api.underwriting.example.com/ready

# Submit a test application (dev role via X-Dev-User is not available in prod)
# Use a real JWT from Okta for prod smoke testing
```

---

## 13. Failure Scenarios

| Failure | What It Means | Where to Check | How to Recover |
|---|---|---|---|
| **Ruff lint failure** | Code style violation or static error (unused import, undefined name) | CI log, `ruff check` output | Fix the violation locally: `uv run ruff check --fix` then review and push |
| **mypy failure** | Type error in application code | CI log, mypy output with file + line | Fix the type annotation; use `# type: ignore[code]` only as last resort |
| **Unit test failure** | Business logic regression in a specific service | CI log, pytest output with test name and assertion | Run `pytest -v {failing_test}` locally; fix the regression |
| **Integration test failure** | Request path broken with real postgres/redis/mock-services | CI log, pytest output; also `docker compose logs` if reproducing locally | Reproduce locally with `docker compose up -d`; inspect logs with `jq` |
| **Docker build failure** | Dockerfile error, missing file, bad `COPY` path | CI log, buildx output | Fix the Dockerfile; check that all `COPY` source paths exist in the build context |
| **Helm deploy failure** | Pod crashloop, OOM, missing secret, readiness probe failing | `kubectl get pods -n underwriting`; `kubectl describe pod {pod-name}`; `kubectl logs {pod-name}` | Automatic `helm rollback` fires; investigate pod describe for `CrashLoopBackOff` reason |
| **Pod crashloop after deploy** | Bad config, missing env var, application error at startup | `kubectl logs {pod-name} --previous`; structured log output | Check `ENVIRONMENT` and secret mapping; verify `ExternalSecret` synced; check `kubectl get externalsecrets` |
| **Eval gate failure** | Recommendation accuracy, faithfulness, rule coverage, routing, or structural output below threshold | LangSmith experiment in `staging-underwriting-evals`; eval runner JSON output | Identify which evaluator and which cases failed; check LangSmith trace for root cause (prompt change, retrieval change, model change) |
| **Terraform plan drift** | Actual AWS resources differ from state (manual change, drift) | `terraform plan` output in infra-plan CI; `+ resource` blocks indicate unexpected additions | For expected drift: accept with `terraform apply`. For unexpected drift: investigate who changed the resource manually; import or restore |
| **Terraform apply failure** | AWS API error, quota exceeded, IAM permission missing | `infra-apply` CI log; terraform output with error; AWS CloudTrail for permission errors | Fix the root cause (quota request, IAM policy update); re-run `workflow_dispatch` for the environment |
| **ALB not provisioned after Ingress created** | AWS Load Balancer Controller not installed or misconfigured | `kubectl describe ingress underwriting-api -n underwriting`; check controller logs in `kube-system` | Verify `aws-load-balancer-controller` pod is running; check IRSA role binding; check subnet tags (`kubernetes.io/role/elb=1`) |
| **External secrets not syncing** | Secrets Manager credential changed; IRSA binding broken | `kubectl get externalsecrets -n underwriting`; `kubectl describe externalsecret {name}` | Check ESO pod logs; verify ServiceAccount IRSA annotation matches IAM role ARN; check trust policy |

---

## 14. Interview Answer

### 60-Second Answer

> "We have two separate pipelines: one for application code, one for Terraform
> infrastructure. The app pipeline runs on every PR — ruff lint, mypy type checking, unit
> tests in a matrix across four services, then integration tests against a real
> docker-compose stack. When a PR merges to main, the deploy pipeline builds Docker images
> tagged with the git SHA, pushes to ECR, and deploys to staging via Helm. After the Helm
> deploy succeeds, it runs our LangSmith evaluation suite — 50 labeled underwriting cases
> — and blocks promotion to production if accuracy drops below 90% or if the faithfulness
> or rule coverage evaluators fail. Production deploys require a separate manual approval
> in GitHub Environments. OIDC federation is used throughout — no static AWS keys anywhere,
> and Helm rollback fires automatically if a deploy fails."

### 2-Minute Answer

> "The core design decision was to treat AI quality evaluation as a first-class deploy
> gate, not an optional reporting step.
>
> On the code quality side, the PR pipeline runs ruff for linting and formatting, mypy
> for strict type checking, and pytest in a matrix — unit tests with 80% coverage gate, then
> integration tests against a real docker-compose stack with postgres plus pgvector and
> redis. Docker images are built on PRs to catch packaging errors early, but not pushed —
> we don't need AWS credentials for PR validation.
>
> On deployment, we use the commit SHA as the image tag for immutability, push to ECR, and
> deploy with Helm upgrade using --wait so we know exactly when pods are ready or failing.
> If Helm fails, an automatic rollback job runs.
>
> The differentiator is the post-deploy eval gate. After staging deploys, we run
> evals/run_evals.py against all 50 golden cases. The exit code from that script is what
> GitHub Actions uses to determine success. If recommendation accuracy is below 90%, or
> faithfulness below 0.80, or any required rule is missing from the output, the eval
> runner exits 1, the CI job fails, and we cannot promote to production.
>
> For infrastructure, Terraform is completely separate from Helm. Terraform owns VPC, EKS,
> RDS, and IAM. Helm owns deployments, services, ingress, and HPAs. Infra PRs get a plan
> posted as a comment; dev applies automatically on merge to main, staging and production
> both require a manual workflow dispatch, and production additionally requires a reviewer
> approval in GitHub Environments. And throughout all of this, we use GitHub OIDC federation —
> the pipeline exchanges a short-lived GitHub-issued token for temporary AWS credentials
> with a 15-minute TTL. No AWS access keys stored anywhere."

### Follow-Up Questions and Answers

---

**Q: Why separate app and infra pipelines?**

> Three reasons. First, different cadence — app code ships multiple times a day, Terraform
> ships once a week. Coupling them would make each pipeline noisier and slower. Second,
> different risk profiles — a failed app deploy rolls back in 30 seconds with `helm
> rollback`; a failed Terraform apply that destroys an RDS instance requires a backup
> restore. They need different approval gates and reviewers. Third, different credentials
> — the Helm deploy role needs ECR and EKS access; the Terraform apply role needs IAM and
> VPC. Separation enforces least privilege at the pipeline level.

---

**Q: Why an eval gate? Why not just rely on tests?**

> Because LLM behavior can regress without any code failing. If I change a prompt, or
> the retrieval ranking shifts because a policy document was updated, or the model version
> changes — all unit tests still pass because the API contract is satisfied. But the model
> might now recommend "refer" for a case it previously approved. The only way to catch that
> is to run labeled inputs through the full workflow and compare outputs to ground truth.
> That's what the golden dataset and the eval runner do. The blocking evaluators —
> accuracy, faithfulness, rule coverage — are what I'd have to explain to a compliance
> officer if they asked why the system started producing wrong answers after a deploy.

---

**Q: Why Helm rollback instead of GitOps (ArgoCD/Flux)?**

> Helm rollback is simpler for this team and this deployment pattern. The primary
> requirement was: if a deploy fails, the prior state must be restored automatically
> without human intervention. `helm rollback` does that in one command — it redeploys the
> prior chart revision including the prior image tag and ConfigMap values. ArgoCD would
> provide continuous reconciliation and drift detection, which are valuable at larger scale.
> For this platform with three services and infrequent deploys, the operational complexity
> of running ArgoCD doesn't earn its weight. If the team grew and we needed multi-cluster
> GitOps, that's the right next step.

---

**Q: Why GitHub OIDC? Why not store access keys as secrets?**

> Static access keys have an indefinite lifetime until manually rotated. If a key leaks —
> from a log, from a misconfigured secret, from a compromised runner — the attacker has
> persistent access. OIDC federation gives the pipeline credentials that expire in 15
> minutes. After the job ends, there's nothing to steal. It also removes key rotation
> as a maintenance burden — there are no keys to rotate. And the trust policy for each
> role is scoped to a specific GitHub repository and branch, so a fork or a PR branch
> cannot assume the deploy role. It's the right default for any new pipeline.

---

**Q: How do you handle a failed model eval regression? What's the recovery path?**

> The eval runner pushes every case result to LangSmith, so the first step is to open
> the LangSmith experiment for the failing staging deploy and look at which cases failed
> and which evaluator failed. Accuracy failure means the wrong recommendation is being
> made — I'd look at which LOBs and which scenarios are affected. Faithfulness failure
> means the LLM is making claims not grounded in the retrieved chunks — I'd look at the
> synthesizer node's input and output in the trace to see if the retrieval quality dropped
> or the prompt changed.
>
> Recovery is specific to root cause: if it's a prompt regression, revert the prompt
> change. If it's a retrieval regression, check whether the policy document corpus was
> updated. If it's a model version change, evaluate whether the new model requires prompt
> tuning. We don't automatically roll back on eval failure because the pods are running
> correctly — it's a quality problem, not a stability problem, and it needs investigation
> before action.

---

**Q: How do you promote from staging to production?**

> Staging deploys happen automatically on every merge to main. If the post-deploy eval
> gate passes, the staging deployment is considered stable. To promote to production, an
> engineer pushes a version tag (`v1.2.3`). The `app-deploy-aws.yml` pipeline detects the
> `v*` tag pattern, sets the target environment to `prod`, and attempts to deploy the same
> image SHA that was already tested on staging. The `prod` GitHub Environment has required
> reviewers configured, so the deploy job pauses and waits for a human to approve it before
> any AWS API calls are made. After approval, Helm deploys to the production EKS cluster
> with the same values file and the same image tag that passed staging evals. We don't
> re-run evals against production because that would mean sending the full golden dataset
> through live production infrastructure with real API keys.
