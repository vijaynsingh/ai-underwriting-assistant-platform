# CICD-AZURE.md — Life Insurance Underwriter Assistant Platform

> Azure CI/CD pipeline guide. The CI pipeline (`app-ci.yml`) is shared with the AWS track —
> it has no cloud dependency. The deploy and infra pipelines are Azure-specific.
> See [CICD-AWS.md](CICD-AWS.md) for the AWS equivalent.

---

## 1. Pipeline Overview

```
.github/workflows/
  app-ci.yml              ← shared: lint, type-check, unit tests, integration tests, image build
  app-deploy-azure.yml    ← Azure: ACR push, AKS Helm deploy, post-deploy eval gate
  infra-plan-azure.yml    ← Azure: Terraform plan on PRs touching infra/terraform-azure/
  infra-apply-azure.yml   ← Azure: Terraform apply on merge to main
```

| Pipeline | Trigger | Cloud | Scope |
|---|---|---|---|
| `app-ci.yml` | Every PR touching `services/`, `shared/`, `evals/` | None | Lint, test, build |
| `app-deploy-azure.yml` | Merge to `main` or tag `v*` | Azure | ACR push, AKS deploy, evals |
| `infra-plan-azure.yml` | PR touching `infra/terraform-azure/` | Azure | Terraform plan as PR comment |
| `infra-apply-azure.yml` | Merge to `main` or `workflow_dispatch` | Azure | Terraform apply |

**Key principle:** `app-ci.yml` is cloud-agnostic. A pull request is tested once, images are
built once, and then promoted to either AWS or Azure (or both) by their respective deploy
pipelines. No code change is required to target a different cloud.

---

## 2. Authentication: GitHub OIDC → Azure

No static credentials are stored. GitHub Actions exchanges an OIDC token for an Azure AD
access token via a Federated Identity Credential on an Azure Service Principal.

```yaml
# Required in every Azure pipeline job
permissions:
  id-token: write   # allows GitHub to issue the OIDC token
  contents: read

steps:
  - uses: azure/login@v2
    with:
      client-id:       ${{ secrets.AZURE_CLIENT_ID_STAGING }}
      tenant-id:       ${{ secrets.AZURE_TENANT_ID }}
      subscription-id: ${{ secrets.AZURE_SUBSCRIPTION_ID }}
```

**Why OIDC over client secret:**
- No credentials to rotate, leak, or accidentally commit
- Tokens are short-lived (60 minutes) and scoped to the specific job
- The same model used for IRSA on AWS — consistent security posture across both clouds

**Required GitHub Secrets:**

| Secret | Scope | Notes |
|---|---|---|
| `AZURE_CLIENT_ID_DEV` | dev environment | Service Principal for dev infra |
| `AZURE_CLIENT_ID_STAGING` | staging environment | Service Principal for staging |
| `AZURE_CLIENT_ID_PROD` | prod environment | Service Principal for prod |
| `AZURE_TENANT_ID` | all environments | Shared Azure AD tenant |
| `AZURE_SUBSCRIPTION_ID` | all environments | Azure subscription |
| `ACR_LOGIN_SERVER` | deploy jobs | e.g., `underwritingstaging.azurecr.io` |
| `AKS_CLUSTER_NAME_STAGING` | staging deploy | AKS cluster name |
| `AKS_RESOURCE_GROUP_STAGING` | staging deploy | Resource group containing AKS |
| `AZURE_TF_STATE_STORAGE_ACCOUNT` | infra jobs | Storage account holding Terraform state |
| `OPENAI_API_KEY` | eval jobs | LLM-as-judge faithfulness evaluator |
| `LANGSMITH_API_KEY` | eval + deploy | Experiment tracking |

---

## 3. App CI Pipeline — `app-ci.yml` (Shared, unchanged)

The CI pipeline is identical to the AWS track. It has no cloud dependency — it builds
Docker images and runs tests but does not push to any registry.

**Steps:**
```
ruff lint → mypy type-check → pytest unit → pytest integration → docker build (all services)
```

**Integration tests** use a local PostgreSQL + pgvector container (via `docker compose -f
docker-compose.test.yml up -d`). No Azure or AWS credentials required.

See [CICD-AWS.md](CICD-AWS.md) Section 3 for the full CI pipeline walkthrough — it is
identical for the Azure track.

---

## 4. App Deploy Pipeline — `app-deploy-azure.yml`

**Triggers:**
- Push to `main` (deploys to staging automatically)
- Tag matching `v*` (deploys to prod, requires GitHub Environment approval)

**Full pipeline:**

```
┌─────────────────────────────────────────────────────────┐
│              app-deploy-azure.yml                       │
│                                                         │
│  1. build-and-push                                      │
│     ├─ docker build (3 services)                        │
│     ├─ az acr login                                     │
│     └─ docker push to ACR (tags: sha + latest/version) │
│                                                         │
│  2. deploy-staging  (on push to main)                   │
│     ├─ az aks get-credentials                           │
│     ├─ helm upgrade --install underwriting-api          │
│     ├─ helm upgrade --install underwriting-agent        │
│     ├─ helm upgrade --install document-ingestion        │
│     └─ kubectl rollout status (wait for Ready)          │
│                                                         │
│  3. post-deploy-evals  (after deploy-staging)           │
│     ├─ python evals/run_evals.py --mode full            │
│     ├─ if eval fails → helm rollback (all 3 services)  │
│     └─ exit 1 (blocks prod promotion)                   │
│                                                         │
│  4. deploy-prod  (on tag v*, requires approval)         │
│     ├─ GitHub Environment: prod (manual approval gate)  │
│     ├─ helm upgrade --install (prod values)             │
│     └─ kubectl rollout status                           │
└─────────────────────────────────────────────────────────┘
```

**Workflow file (abbreviated):**

```yaml
name: app-deploy-azure

on:
  push:
    branches: [main]
    paths: ["services/**", "shared/**", "helm/**", "evals/**"]
  push:
    tags: ["v*"]

permissions:
  id-token: write
  contents: read

jobs:
  build-and-push:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - uses: azure/login@v2
        with:
          client-id:       ${{ secrets.AZURE_CLIENT_ID_STAGING }}
          tenant-id:       ${{ secrets.AZURE_TENANT_ID }}
          subscription-id: ${{ secrets.AZURE_SUBSCRIPTION_ID }}

      - name: Log in to ACR
        run: az acr login --name ${{ secrets.ACR_LOGIN_SERVER }}

      - name: Build and push images
        run: |
          IMAGE_TAG="${{ github.sha }}"
          for SERVICE in underwriting-api underwriting-agent document-ingestion; do
            docker build -t ${{ secrets.ACR_LOGIN_SERVER }}/${SERVICE}:${IMAGE_TAG} \
              -f services/${SERVICE}/Dockerfile services/${SERVICE}
            docker push ${{ secrets.ACR_LOGIN_SERVER }}/${SERVICE}:${IMAGE_TAG}
          done

  deploy-staging:
    needs: build-and-push
    runs-on: ubuntu-latest
    environment: staging
    steps:
      - uses: azure/login@v2
        with:
          client-id:       ${{ secrets.AZURE_CLIENT_ID_STAGING }}
          tenant-id:       ${{ secrets.AZURE_TENANT_ID }}
          subscription-id: ${{ secrets.AZURE_SUBSCRIPTION_ID }}

      - name: Get AKS credentials
        run: |
          az aks get-credentials \
            --resource-group ${{ secrets.AKS_RESOURCE_GROUP_STAGING }} \
            --name ${{ secrets.AKS_CLUSTER_NAME_STAGING }} \
            --overwrite-existing

      - name: Helm deploy
        run: |
          IMAGE_TAG="${{ github.sha }}"
          for SERVICE in underwriting-api underwriting-agent document-ingestion; do
            helm upgrade --install "$SERVICE" helm/charts/$SERVICE \
              --namespace underwriting \
              --create-namespace \
              --values helm/values/azure-staging.yaml \
              --set image.tag="${IMAGE_TAG}" \
              --wait \
              --timeout 5m
          done

  post-deploy-evals:
    needs: deploy-staging
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v3
      - run: uv sync --frozen
        working-directory: evals
      - name: Run evaluation suite
        env:
          OPENAI_API_KEY:    ${{ secrets.OPENAI_API_KEY }}
          LANGSMITH_API_KEY: ${{ secrets.LANGSMITH_API_KEY }}
          TEST_DATABASE_URL: ${{ secrets.TEST_DATABASE_URL_STAGING }}
        run: |
          python evals/run_evals.py --mode full --subset all --langsmith
      - name: Rollback on eval failure
        if: failure()
        run: |
          az aks get-credentials \
            --resource-group ${{ secrets.AKS_RESOURCE_GROUP_STAGING }} \
            --name ${{ secrets.AKS_CLUSTER_NAME_STAGING }}
          for SERVICE in underwriting-api underwriting-agent document-ingestion; do
            helm rollback "$SERVICE" --namespace underwriting
          done

  deploy-prod:
    needs: post-deploy-evals
    if: startsWith(github.ref, 'refs/tags/v')
    runs-on: ubuntu-latest
    environment: prod   # GitHub Environment with required reviewers = manual approval gate
    steps:
      - uses: azure/login@v2
        with:
          client-id:       ${{ secrets.AZURE_CLIENT_ID_PROD }}
          tenant-id:       ${{ secrets.AZURE_TENANT_ID }}
          subscription-id: ${{ secrets.AZURE_SUBSCRIPTION_ID }}
      - name: Get AKS credentials (prod)
        run: |
          az aks get-credentials \
            --resource-group ${{ secrets.AKS_RESOURCE_GROUP_PROD }} \
            --name ${{ secrets.AKS_CLUSTER_NAME_PROD }}
      - name: Helm deploy (prod)
        run: |
          IMAGE_TAG="${{ github.ref_name }}"
          for SERVICE in underwriting-api underwriting-agent document-ingestion; do
            helm upgrade --install "$SERVICE" helm/charts/$SERVICE \
              --namespace underwriting \
              --values helm/values/azure-prod.yaml \
              --set image.tag="${IMAGE_TAG}" \
              --wait \
              --timeout 5m
          done
```

---

## 5. Evaluation Gate

The evaluation gate is identical to the AWS track. The `post-deploy-evals` job:
1. Runs the full 50-case golden dataset against the live staging deployment
2. Reports results to LangSmith project `staging-underwriting-agent`
3. Fails the pipeline if any blocking evaluator is below threshold

| Evaluator | Threshold | CI Behavior |
|---|---|---|
| `recommendation_accuracy` | ≥ 90% | Block (triggers rollback) |
| `faithfulness` | ≥ 0.80 | Block (triggers rollback) |
| `rule_coverage` | 100% | Block (triggers rollback) |
| `citation_precision` | ≥ 0.75 | Warning only |
| `p95_latency` | ≤ 45 s | Warning only |

**Rollback on eval failure:** Helm rollback reverts all three services to their previous
revision. This is identical in both clouds — Helm's release model is cloud-agnostic.

---

## 6. Infra Plan Pipeline — `infra-plan-azure.yml`

**Trigger:** Any PR that touches `infra/terraform-azure/`

```yaml
name: infra-plan-azure

on:
  pull_request:
    paths:
      - "infra/terraform-azure/**"

permissions:
  id-token: write
  contents: read
  pull-requests: write

jobs:
  plan:
    runs-on: ubuntu-latest
    strategy:
      matrix:
        environment: [dev, staging]
    environment: ${{ matrix.environment }}
    steps:
      - uses: actions/checkout@v4

      - uses: azure/login@v2
        with:
          client-id:       ${{ secrets.AZURE_CLIENT_ID_STAGING }}
          tenant-id:       ${{ secrets.AZURE_TENANT_ID }}
          subscription-id: ${{ secrets.AZURE_SUBSCRIPTION_ID }}

      - uses: hashicorp/setup-terraform@v3
        with:
          terraform_version: "1.8.0"

      - name: terraform fmt check
        run: terraform fmt -check -recursive infra/terraform-azure/

      - name: terraform init
        run: |
          cd infra/terraform-azure
          terraform init \
            -backend-config="resource_group_name=underwriting-tfstate-rg" \
            -backend-config="storage_account_name=${{ secrets.AZURE_TF_STATE_STORAGE_ACCOUNT }}" \
            -backend-config="container_name=tfstate" \
            -backend-config="key=${{ matrix.environment }}/underwriting-platform.tfstate"

      - name: terraform plan
        id: plan
        run: |
          cd infra/terraform-azure
          terraform plan \
            -var-file="environments/${{ matrix.environment }}.tfvars" \
            -no-color \
            -out=tfplan
        continue-on-error: true

      - name: Post plan to PR
        uses: actions/github-script@v7
        with:
          github-token: ${{ secrets.GITHUB_TOKEN }}
          script: |
            const body = [
              `## Terraform Plan (Azure) — \`${{ matrix.environment }}\``,
              '${{ steps.plan.outcome }}' === 'success' ? '✅ Plan succeeded' : '❌ Plan failed',
              '```hcl',
              `${{ steps.plan.outputs.stdout }}`.slice(0, 60000),
              '```',
            ].join('\n');
            github.rest.issues.createComment({
              issue_number: context.issue.number,
              owner: context.repo.owner,
              repo: context.repo.repo,
              body,
            });

      - name: Fail if plan failed
        if: steps.plan.outcome == 'failure'
        run: exit 1
```

---

## 7. Infra Apply Pipeline — `infra-apply-azure.yml`

**Trigger:**
- Push to `main` with changes in `infra/terraform-azure/` → auto-applies dev and staging
- `workflow_dispatch` with environment choice → manual apply for any environment
- Prod requires manual approval via GitHub Environment protection rules

```yaml
name: infra-apply-azure

on:
  push:
    branches: [main]
    paths:
      - "infra/terraform-azure/**"
  workflow_dispatch:
    inputs:
      environment:
        description: "Target environment"
        required: true
        type: choice
        options: [dev, staging, prod]

permissions:
  id-token: write
  contents: read

jobs:
  apply:
    runs-on: ubuntu-latest
    environment: ${{ github.event.inputs.environment || 'dev' }}
    env:
      TARGET_ENV: ${{ github.event.inputs.environment || 'dev' }}
    steps:
      - uses: actions/checkout@v4

      - uses: azure/login@v2
        with:
          client-id:       ${{ secrets[format('AZURE_CLIENT_ID_{0}', env.TARGET_ENV)] }}
          tenant-id:       ${{ secrets.AZURE_TENANT_ID }}
          subscription-id: ${{ secrets.AZURE_SUBSCRIPTION_ID }}

      - uses: hashicorp/setup-terraform@v3
        with:
          terraform_version: "1.8.0"

      - name: terraform init
        run: |
          cd infra/terraform-azure
          terraform init \
            -backend-config="resource_group_name=underwriting-tfstate-rg" \
            -backend-config="storage_account_name=${{ secrets.AZURE_TF_STATE_STORAGE_ACCOUNT }}" \
            -backend-config="container_name=tfstate" \
            -backend-config="key=${{ env.TARGET_ENV }}/underwriting-platform.tfstate"

      - name: terraform apply
        run: |
          cd infra/terraform-azure
          terraform plan -var-file="environments/${{ env.TARGET_ENV }}.tfvars" -out=tfplan
          terraform apply tfplan

      - name: Summary
        run: |
          echo "## Azure infra apply complete — ${{ env.TARGET_ENV }}" >> $GITHUB_STEP_SUMMARY
          cd infra/terraform-azure
          echo "AKS cluster: $(terraform output -raw aks_cluster_name)" >> $GITHUB_STEP_SUMMARY
          echo "ACR: $(terraform output -raw acr_login_server)" >> $GITHUB_STEP_SUMMARY
```

---

## 8. Pipeline Separation Rationale

**Why `app-ci.yml` is shared:** Tests, linting, and image builds are cloud-agnostic. Running
them twice (once for AWS, once for Azure) would be wasteful and inconsistent. A single CI run
produces artifacts (Docker images) that are promoted to either cloud.

**Why deploy pipelines are separate:** AWS and Azure have different credential models,
different registry CLIs, different `kubectl` authentication mechanisms, and different
Terraform backends. Merging them into a single pipeline would add conditional branching
that is harder to reason about and harder to debug.

**Triggering both clouds on a release tag:**
Push a `v*` tag → both `app-deploy-aws.yml` and `app-deploy-azure.yml` fire in parallel.
Each promotes independently through its own eval gate. If AWS evals pass but Azure evals
fail, AWS is promoted and Azure is rolled back — without coupling the two.

---

## 9. Environment Promotion Model

```
git push (PR)
  │
  └─ app-ci.yml runs (shared)
       lint → test → build images
       ↓
       PR approved + merged to main
            │
            ├─ app-deploy-aws.yml fires
            │    build → push ECR → helm staging-aws → evals → (tag v*) → prod-aws
            │
            └─ app-deploy-azure.yml fires
                 build → push ACR → helm staging-azure → evals → (tag v*) → prod-azure

git tag v1.2.3 (after staging passes on both clouds)
  ├─ app-deploy-aws.yml → prod-aws (requires GitHub Environment approval)
  └─ app-deploy-azure.yml → prod-azure (requires GitHub Environment approval)
```

---

## 10. Security Model

| Control | AWS | Azure |
|---|---|---|
| CI credentials | GitHub OIDC → IAM Role | GitHub OIDC → Azure Service Principal (Federated Identity) |
| No static secrets in CI | OIDC (no AWS keys stored) | OIDC (no client secret stored) |
| Image registry auth | `aws ecr get-login-password` | `az acr login` (via OIDC token) |
| Cluster auth | `aws eks update-kubeconfig` | `az aks get-credentials` |
| Least privilege | IAM Role scoped to ECR + EKS actions | Service Principal scoped to ACR push + AKS deploy |
| Prod approval gate | GitHub Environment: required reviewers | GitHub Environment: required reviewers |

**Why federated identity (no client secret) for Azure:**
Azure Service Principal client secrets are static credentials — they expire and must be rotated.
Federated Identity Credentials use the same OIDC token exchange as AWS IAM Roles. No secret is
stored in GitHub, no rotation is required, and the token is scoped to the specific job run.

---

## 11. Interview Reference — Azure CI/CD in 90 Seconds

> "We have four pipeline files. `app-ci.yml` is shared — cloud-agnostic lint, test, and image
> build. It has no cloud credentials. `app-deploy-azure.yml` fires on merge to main: it pushes
> images to ACR using GitHub OIDC federation (no client secret), deploys to AKS via Helm,
> and then runs the 50-case golden dataset as a post-deploy eval gate. If any blocking evaluator
> fails — accuracy below 90%, faithfulness below 0.8, or rule coverage below 100% — Helm
> rollback fires automatically and the pipeline exits non-zero, blocking the prod promotion.
> `infra-plan-azure.yml` posts a Terraform plan as a PR comment on every infrastructure PR.
> `infra-apply-azure.yml` applies Terraform changes on merge, with a manual approval gate
> for prod. The AWS and Azure deploy pipelines are independent — a failure in Azure doesn't
> block AWS, and vice versa. We push a version tag once both staging evals pass."
