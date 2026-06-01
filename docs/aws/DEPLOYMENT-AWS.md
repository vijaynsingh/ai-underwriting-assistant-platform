# DEPLOYMENT GUIDE — AI Underwriting Assistant Platform

Step-by-step instructions to deploy, run, test, debug, and validate the AI Underwriting
Assistant Platform in both local (docker-compose) and AWS (EKS + Helm + Terraform) environments.

**Audience:** Engineers joining the project, DevOps reviewing the deployment, or interviewers
evaluating production readiness.

---

## Table of Contents

1. [Overview](#1-overview)
2. [Prerequisites](#2-prerequisites)
3. [Environment Configuration](#3-environment-configuration)
4. [Local Deployment](#4-local-deployment)
5. [Local Data Setup](#5-local-data-setup)
6. [Local API Testing](#6-local-api-testing)
7. [Local Evaluation Testing](#7-local-evaluation-testing)
8. [Local Observability Testing](#8-local-observability-testing)
9. [AWS Infrastructure Deployment](#9-aws-infrastructure-deployment)
10. [AWS Secrets Setup](#10-aws-secrets-setup)
11. [Container Registry (ECR) Setup](#11-container-registry-ecr-setup)
12. [Helm Deployment to EKS](#12-helm-deployment-to-eks)
13. [ALB and Ingress Verification](#13-alb-and-ingress-verification)
14. [AWS Data Setup](#14-aws-data-setup)
15. [AWS API Smoke Test](#15-aws-api-smoke-test)
16. [Evaluation and Post-Deploy Validation](#16-evaluation-and-post-deploy-validation)
17. [CI/CD Workflows](#17-cicd-workflows)
18. [Rollback Procedures](#18-rollback-procedures)
19. [Troubleshooting Guide](#19-troubleshooting-guide)
20. [Production Readiness Checklist](#20-production-readiness-checklist)
21. [Interview Explanations](#21-interview-explanations)
22. [Deployment Interview Launch Guide](#22-deployment-interview-launch-guide)

---

## 1. Overview

### What deploys

| Service              | Port | Role                                                   |
|----------------------|------|--------------------------------------------------------|
| `underwriting-api`   | 8000 | FastAPI gateway — JWT auth, RBAC, Redis task dispatch  |
| `underwriting-agent` | 8001 | LangGraph worker — 9-node workflow, queue-driven       |
| `document-ingestion` | 8002 | FastAPI — ingestion trigger, hybrid search endpoints   |
| `mock-services`      | 8003 | Deterministic mocks for MIB, Rx Check, OFAC, Financial Review |
| PostgreSQL           | 5432 | App data + pgvector embeddings (1536-dim, HNSW index)  |
| Redis                | 6379 | Task queue (DB 1) + JWKS cache (DB 0)                  |
| Prometheus           | 9090 | Metrics scraper                                        |
| Grafana              | 3001 | Pre-built dashboards (admin/underwriting) — docker-compose maps host 3001 → container 3000 |

### Environments

| Environment | Infrastructure        | Auth           | Secrets          |
|-------------|-----------------------|----------------|------------------|
| `local`     | docker-compose        | `X-Dev-User` header bypass | `.env` file |
| `dev`       | EKS (underwriting-dev) | Okta OIDC JWT | Secrets Manager  |
| `staging`   | EKS (underwriting-staging) | Okta OIDC JWT | Secrets Manager |
| `prod`      | EKS (underwriting-prod) | Okta OIDC JWT | Secrets Manager  |

### Traffic flow (both environments)

```
Local:
  curl/browser → underwriting-api :8000 → Redis task queue
                                                 → underwriting-agent :8001
                                                        → postgres :5432
                                                        → document-ingestion :8002
                                                        → mock-services :8003

AWS:
  User → Route 53 → ALB (TLS termination, ACM cert) → K8s Ingress (ingressClassName: alb)
       → underwriting-api ClusterIP :8000 → Redis task queue (ElastiCache)
                                                 → underwriting-agent :8001
                                                        → RDS PostgreSQL :5432
                                                        → document-ingestion :8002
                                                        → mock-services :8003
```

---

## 2. Prerequisites

### Local deployment

| Tool | Version | Install |
|------|---------|---------|
| Docker Desktop | 4.x+ | https://www.docker.com/products/docker-desktop |
| Docker Compose | v2.1+ | Bundled with Docker Desktop |
| Python | 3.12 | https://www.python.org/downloads/ or `pyenv install 3.12` |
| `uv` | latest | `pip install uv` |
| `jq` | any | `brew install jq` (macOS) / `apt install jq` (Linux) |
| `curl` | any | Pre-installed on macOS/Linux |

Verify:
```bash
docker compose version    # should show v2.1 or higher
python3.12 --version      # should show Python 3.12.x
uv --version
```

### AWS deployment (in addition to above)

| Tool | Version | Install |
|------|---------|---------|
| AWS CLI | v2.x | `brew install awscli` or https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html |
| Terraform | 1.8+ | `brew install terraform` or https://developer.hashicorp.com/terraform/install |
| kubectl | 1.30+ | `brew install kubectl` |
| Helm | 3.14+ | `brew install helm` |

Required AWS resources (pre-requisite — not created by Terraform):
- **ACM certificate** — wildcard cert for your domain (e.g., `*.underwriting.example.com`) in `us-east-1`
- **Route 53 hosted zone** — for `api.underwriting.example.com` DNS record
- **Okta application** — OIDC client with audience `api://underwriting`
- **S3 + DynamoDB for Terraform state** — see Section 9 for bootstrap commands
- **ECR repositories** — created by Terraform, but you need the account ID first

---

## 3. Environment Configuration

### Step 1 — Copy the example file

```bash
cp .env.example .env
```

`.env.example` is the canonical catalog. Never commit `.env`.

### Step 2 — Configure for local development

Minimum required values for local docker-compose (no AWS needed):

```bash
# These are the only required changes for local dev without real LLMs
ENVIRONMENT=local
LOG_LEVEL=INFO

# Database — matches docker-compose.yml credentials
DATABASE_URL=postgresql+asyncpg://underwriting:underwriting@localhost:5432/underwriting

# Redis
REDIS_URL=redis://localhost:6379/0

# OpenAI — required for real embeddings; leave empty to use fake embeddings
OPENAI_API_KEY=sk-...            # optional for local dev

# OpenAI — used for both embeddings (text-embedding-3-small) and LLM synthesis (GPT-4o)
OPENAI_API_KEY=sk-...            # required for real synthesis; leave empty for rule-based fallback

# LangSmith — optional for trace capture
LANGCHAIN_TRACING_V2=false
LANGSMITH_API_KEY=               # leave empty to disable tracing

# Auth — ignored in local env (dev bypass is active)
OKTA_DOMAIN=https://yourorg.okta.com
OKTA_AUDIENCE=api://underwriting
OKTA_JWKS_URI=https://yourorg.okta.com/oauth2/v1/keys

# External APIs — point to local mock-services (pre-configured)
MIB_BASE_URL=http://mock-services:8003/mib
RX_CHECK_BASE_URL=http://mock-services:8003/rxcheck
OFAC_BASE_URL=http://mock-services:8003/ofac
FINANCIAL_REVIEW_BASE_URL=http://mock-services:8003/financial-review
LIFE_HISTORY_BASE_URL=http://mock-services:8003/life-history
```

**Notes:**
- `OPENAI_API_KEY` being empty (or quota exhausted) is safe for local dev. The synthesizer
  node falls back to a deterministic rule-based output (blocker→decline, composite>85→refer,
  else→approve). The full 9-node workflow still runs end-to-end.
- `OPENAI_API_KEY` being empty causes the ingestion pipeline to generate random
  fake embeddings. Documents ingest successfully but semantic search quality is random.
- The auth dev bypass is active when `ENVIRONMENT=local`. The `X-Dev-User` header
  sets user identity; JWT validation is skipped entirely.

### Environment variable categories (full catalog)

See `.env.example` for all variables. Key categories:

| Category | Key Variables | Notes |
|----------|--------------|-------|
| Runtime | `ENVIRONMENT`, `LOG_LEVEL` | `local`/`dev`/`staging`/`prod` |
| Database | `DATABASE_URL`, `DATABASE_POOL_SIZE=10`, `DATABASE_MAX_OVERFLOW=5` | asyncpg URL format |
| Redis | `REDIS_URL`, `REDIS_TASK_QUEUE_DB=1` | Queue on DB 1, JWKS cache on DB 0 |
| OpenAI | `OPENAI_API_KEY`, `OPENAI_EMBEDDING_MODEL=text-embedding-3-small`, `OPENAI_EMBEDDING_DIMENSIONS=1536`, `OPENAI_CHAT_MODEL=gpt-4o`, `OPENAI_MAX_TOKENS=2048` | Single vendor for embeddings + synthesis |
| LangSmith | `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT`, `LANGCHAIN_TRACING_V2` | Optional |
| Auth | `OKTA_DOMAIN`, `OKTA_AUDIENCE`, `OKTA_JWKS_URI`, `JWT_ALGORITHM=RS256` | |
| LangGraph | `MAX_WORKFLOW_ITERATIONS=3`, `HUMAN_REVIEW_CONFIDENCE_THRESHOLD=0.72`, `HUMAN_REVIEW_RISK_SCORE_THRESHOLD=85.0` | |
| RAG | `RAG_TOP_K_SEMANTIC=20`, `RAG_TOP_K_KEYWORD=20`, `RAG_TOP_N_FINAL=8`, `RAG_RRF_K=60` | |
| External APIs | `MIB_BASE_URL`, `RX_CHECK_BASE_URL`, `OFAC_BASE_URL`, `FINANCIAL_REVIEW_BASE_URL`, `LIFE_HISTORY_BASE_URL` | Point to mock-services locally |

---

## 4. Local Deployment

### Step 1 — Install shared package for IDE support

```bash
# From project root — makes underwriting_shared importable in your editor
uv pip install -e ./shared
```

### Step 2 — Start the full stack

```bash
docker compose up --build
```

This starts services in dependency order:
1. `postgres` and `redis` start (with health checks — poll until ready)
2. `migrate` runs `alembic upgrade head` (applies 2 migration files) and exits
3. `mock-services`, `underwriting-api`, `underwriting-agent`, `document-ingestion` start
4. `prometheus` and `grafana` start

**First build:** 3–5 minutes (Docker pulls base images, installs Python deps via `uv sync --frozen`).
**Subsequent starts:** 10–20 seconds (layers cached).

### Step 3 — Verify all services are healthy

```bash
# All should return {"status": "ok", ...} or {"status": "ready", ...}
curl -s http://localhost:8000/health | jq .   # underwriting-api liveness
curl -s http://localhost:8000/ready | jq .    # underwriting-api readiness (DB + Redis)
curl -s http://localhost:8001/health | jq .   # underwriting-agent
curl -s http://localhost:8002/health | jq .   # document-ingestion
curl -s http://localhost:8003/health | jq .   # mock-services
```

Expected response for `/ready`:
```json
{
  "status": "ready",
  "checks": {
    "database": {"status": "ok"},
    "redis": {"status": "ok", "queue_depth": 0}
  }
}
```

### Step 4 — Verify database schema

```bash
docker exec -it underwriting-postgres psql -U underwriting -d underwriting

# Verify tables exist
\dt

# Verify pgvector extension
\dx                                   -- should list "vector"

# Verify embedding column
\d policy_chunks                      -- should show: embedding vector(1536)

# Should show 0 rows (empty until you ingest documents)
SELECT COUNT(*) FROM policy_chunks;

\q
```

### Step 5 — Verify Redis

```bash
docker exec -it underwriting-redis redis-cli ping    # returns PONG
docker exec -it underwriting-redis redis-cli -n 1 LLEN underwriting:task_queue   # returns 0
```

### Step 6 — Verify migrations ran

```bash
# DATABASE_URL is already set inside the migrate service (postgres:5432 via compose network).
# Do not override it with localhost:5432 — that resolves to the container itself.
docker compose run --rm migrate alembic current
# Should show: 0002 (head)
```

### Running a single service with hot-reload (for development)

```bash
# Start only infrastructure
docker compose up -d postgres redis mock-services

# Run API with hot-reload (in a separate terminal)
cd services/underwriting-api
uv pip install -e . -e ../../shared
DATABASE_URL=postgresql://underwriting:underwriting@localhost:5432/underwriting \
  REDIS_URL=redis://localhost:6379/0 \
  ENVIRONMENT=local \
  uvicorn underwriting_api.main:app --reload --port 8000
```

### Stopping and resetting

```bash
# Stop all containers (preserves volumes — data survives)
docker compose down

# Full reset — removes all data, embeddings, and assessments
docker compose down -v
```

---

## 5. Local Data Setup

Policy documents must be ingested before the agent can retrieve policy clauses.
Two sample policies are included in `data/sample_policies/`.

### Step 1 — Ingest the Term Life product guidelines

```bash
curl -s -X POST http://localhost:8002/ingest \
  -H "Content-Type: application/json" \
  -d '{
    "source_path": "/data/sample_policies/term_life_product_guidelines_2024.txt",
    "document_name": "Term Life Product Guidelines 2024",
    "line_of_business": "term_life",
    "policy_version": "2024-01",
    "effective_date": "2024-01-01",
    "expiry_date": null,
    "uploaded_by": "system"
  }' | jq .
```

Expected response:
```json
{
  "document_id": "...",
  "chunk_count": 52,
  "status": "active",
  "duration_ms": 320
}
```

### Step 2 — Ingest the Whole Life product guidelines

```bash
curl -s -X POST http://localhost:8002/ingest \
  -H "Content-Type: application/json" \
  -d '{
    "source_path": "/data/sample_policies/whole_life_product_guidelines_2024.txt",
    "document_name": "Whole Life Product Guidelines 2024",
    "line_of_business": "whole_life",
    "policy_version": "2024-01",
    "effective_date": "2024-01-01",
    "expiry_date": null,
    "uploaded_by": "system"
  }' | jq .
```

### Step 3 — Verify pgvector population

```bash
docker exec -it underwriting-postgres psql -U underwriting -d underwriting -c "
SELECT document_name, chunk_count, status, effective_date
FROM policy_documents
ORDER BY uploaded_at DESC;"
```

```bash
docker exec -it underwriting-postgres psql -U underwriting -d underwriting -c "
SELECT document_name, COUNT(*) AS chunks, vector_dims(embedding) AS dims
FROM policy_chunks pc
JOIN policy_documents pd ON pd.id = pc.document_id
WHERE pc.is_active = TRUE
GROUP BY document_name, dims;"
```

Expected: both documents showing `dims = 1536` (real OpenAI embeddings) or `dims = 1536`
with random values (fake embeddings when `OPENAI_API_KEY` is not set).

### Step 4 — Test hybrid search

```bash
curl -s -X POST http://localhost:8002/search \
  -H "Content-Type: application/json" \
  -d '{
    "query": "face amount death benefit underwriting class preferred table rating",
    "line_of_business": "term_life",
    "top_k": 5
  }' | jq '.[0]'
```

Expected: a chunk object with `document_name`, `section_heading`, `rrf_score`, `citation` fields.

### Step 5 — Add your own policy document

Place a `.txt`, `.pdf`, or `.docx` file in `data/sample_policies/` with a sidecar `.meta.json`:

```json
{
  "document_name": "GUL Product Guidelines 2024",
  "line_of_business": "gul",
  "policy_version": "2024-01",
  "effective_date": "2024-01-01",
  "expiry_date": null,
  "uploaded_by": "system"
}
```

Then mount the file into the docker-compose `document-ingestion` container and POST to `/ingest`.

---

## 6. Local API Testing

All API calls use the `X-Dev-User` header for auth (active only when `ENVIRONMENT=local`).
**This header is rejected in all non-local environments.**

### Submit a standard application

```bash
# Returns 202 Accepted immediately
curl -s -X POST http://localhost:8000/v1/applications \
  -H "Content-Type: application/json" \
  -H "X-Dev-User: test-underwriter" \
  -H "X-Dev-Role: underwriter" \
  -d '{
    "applicant": {
      "applicant_id": "STD-001",
      "name": "Jane Smith",
      "dob": "1985-03-20",
      "gender": "female",
      "address": "100 Main St, Chicago, IL",
      "height_inches": 65,
      "weight_lbs": 135,
      "nicotine_status": "never",
      "medical_conditions": [],
      "current_medications": [],
      "family_history": [],
      "occupation": "Software Engineer",
      "hazardous_activities": [],
      "annual_income": 120000
    },
    "coverage_request": {
      "line_of_business": "term_life",
      "face_amount": 500000,
      "benefit_period_years": 20,
      "premium_mode": "annual",
      "riders": ["waiver_of_premium"],
      "effective_date": "2024-07-01"
    }
  }' | jq .
```

Expected response:
```json
{
  "application_id": "uuid-...",
  "run_id": "uuid-...",
  "status": "queued"
}
```

### Poll for the assessment result

```bash
# Replace {application_id} with the value returned above
curl -s http://localhost:8000/v1/applications/{application_id}/assessment \
  -H "X-Dev-User: test-underwriter" | jq .
```

Poll every 2–5 seconds until `run_status` changes from `queued`/`processing` to `complete` or `pending_human_review`.
Expected final response includes: `recommendation`, `confidence_score`, `reasoning_narrative`,
`human_review_required`, `composite_risk_score`, `risk_flags`, `blocker_rules_failed`.
Note: the field is `risk_flags` (not `rule_results` — rule detail lives in state, not in the API response).

### List all applications (paginated)

```bash
# Default page 1, 20 items
curl -s http://localhost:8000/v1/applications \
  -H "X-Dev-User: test-underwriter" | jq '{total: .total, count: (.items | length)}'

# Page 2 with 10 items per page
curl -s "http://localhost:8000/v1/applications?page=2&page_size=10" \
  -H "X-Dev-User: test-underwriter" | jq .
```

### Fetch dashboard KPI stats

```bash
curl -s http://localhost:8000/v1/stats \
  -H "X-Dev-User: test-underwriter" | jq .
# Returns: { total, approved, declined, referred, pending_review, failed,
#             avg_risk_score, avg_confidence, by_lob: [...] }
```

### Test workflow paths via mock-services prefix scheme

The mock-services use deterministic prefix-based routing. Use these to test specific paths:

```bash
# OFAC hit — workflow terminates at intake_validator
curl -s -X POST http://localhost:8000/v1/applications \
  -H "X-Dev-User: test-underwriter" \
  -H "Content-Type: application/json" \
  -d '{
    "applicant": {"applicant_id": "OFAC-12345", "name": "Blocked Entity", "nicotine_status": "never"},
    "coverage_request": {"line_of_business": "term_life", "face_amount": 250000, "effective_date": "2024-07-01"}
  }' | jq .run_id
# Poll assessment → failure_reason="ofac_hit", status="failed"

# High MIB/health risk — composite score > 85, triggers human review
curl -s -X POST http://localhost:8000/v1/applications \
  -H "X-Dev-User: test-underwriter" \
  -H "Content-Type: application/json" \
  -d '{
    "applicant": {"applicant_id": "HIGH-99999", "name": "High Risk Applicant", "nicotine_status": "never"},
    "coverage_request": {"line_of_business": "ul", "face_amount": 1000000, "effective_date": "2024-07-01"}
  }' | jq .
# Poll → human_review_required=true

# STOLI/decline — hard decline
curl -s -X POST http://localhost:8000/v1/applications \
  -H "X-Dev-User: test-underwriter" \
  -H "Content-Type: application/json" \
  -d '{
    "applicant": {"applicant_id": "DECLINE-11111", "name": "Decline Applicant", "nicotine_status": "never"},
    "coverage_request": {"line_of_business": "term_life", "face_amount": 500000, "effective_date": "2024-07-01"}
  }' | jq .
# Poll → recommendation="decline"

# OFAC service error (503) — terminal workflow failure
curl -s -X POST http://localhost:8000/v1/applications \
  -H "X-Dev-User: test-underwriter" \
  -H "Content-Type: application/json" \
  -d '{
    "applicant": {"applicant_id": "OFAC-ERROR-555", "name": "Error Test", "nicotine_status": "never"},
    "coverage_request": {"line_of_business": "term_life", "face_amount": 250000, "effective_date": "2024-07-01"}
  }' | jq .
# Poll → failure_reason="external_api_unavailable"
```

### Test RBAC enforcement

```bash
# Reviewer role cannot submit new applications → 403
curl -s -X POST http://localhost:8000/v1/applications \
  -H "X-Dev-User: readonly" \
  -H "X-Dev-Role: reviewer" \
  -H "Content-Type: application/json" \
  -d '{"applicant": {}, "coverage_request": {}}' | jq .
# Returns: {"error": {"code": "insufficient_permissions", "status": 403}}

# Reviewer CAN submit a review decision on a pending_human_review case
APP_ID="<application_id_with_pending_human_review_status>"
curl -s -X POST http://localhost:8000/v1/applications/${APP_ID}/review \
  -H "X-Dev-User: reviewer-user" \
  -H "X-Dev-Role: reviewer" \
  -H "Content-Type: application/json" \
  -d '{"decision": "approve", "notes": "Acceptable risk given applicant profile."}' | jq .
# Returns: 200 {"application_id": "...", "reviewer_decision": "approve", "reviewed_at": "..."}
# Returns: 409 if the assessment is not in pending_human_review status

# No auth header → 401
curl -s http://localhost:8000/v1/applications/some-id | jq .
# Returns: {"error": {"code": "authentication_required", "status": 401}}
```

### Check Redis queue depth

```bash
# Via readiness endpoint
curl -s http://localhost:8000/ready | jq .checks.redis

# Via Redis CLI
docker exec -it underwriting-redis redis-cli -n 1 LLEN underwriting:task_queue
```

### Verify assessment records in database

```bash
docker exec -it underwriting-postgres psql -U underwriting -d underwriting -c "
SELECT run_id::text, status, recommendation, confidence_score, human_review_required
FROM underwriting_assessments
ORDER BY created_at DESC LIMIT 10;"
```

### Interactive API docs (local only)

```bash
open http://localhost:8000/docs    # underwriting-api (Swagger UI)
open http://localhost:8002/docs    # document-ingestion
open http://localhost:8003/docs    # mock-services
```

Swagger UI is only available when `ENVIRONMENT=local` — disabled in staging and prod.

---

## 7. Local Evaluation Testing

The eval harness runs against a 50-case golden dataset in `evals/datasets/golden_cases.json`.
**No external services are required in `fake` mode** — the mock runner uses the same
prefix-based routing as mock-services.

### Setup

```bash
cd evals
uv pip install -e .
# or with LangSmith support:
uv pip install -e ".[langsmith]"
```

### Run the default smoke test (10 cases, no services needed)

```bash
python run_evals.py
```

Expected output:
```
════════════════════════════════════════════════════════════════════════════
  AI UNDERWRITING EVAL SUITE
  Mode: fake | Subset: smoke | Cases: 10
════════════════════════════════════════════════════════════════════════════
  EVALUATOR                    PASS FAIL SKIP    SCORE  THRESHOLD  STATUS
  ──────────────────────────────────────────────────────────────────────────
  recommendation_accuracy        10    0    0   100.0%        90%  ✅ PASS
  human_review_routing            8    0    2   100.0%        90%  ✅ PASS
  structured_output_validity     10    0    0   100.0%       100%  ✅ PASS
  faithfulness                   10    0    0   100.0%        80%  ✅ PASS
  ──────────────────────────────────────────────────────────────────────────
  OVERALL                               ✅ ALL BLOCKING THRESHOLDS PASSED
════════════════════════════════════════════════════════════════════════════
```

### Common eval commands

```bash
# Full 50-case suite (fake mode, no services)
python run_evals.py --subset all

# CI subset (25 cases) — what PR checks run
python run_evals.py --subset ci

# Filter by line of business
python run_evals.py --subset all --lob auto

# Filter by scenario tag
python run_evals.py --subset all --tag edge_case:ofac

# Run a single case by ID
python run_evals.py --case-id case-21

# Stop on first blocking failure (CI gate behavior)
python run_evals.py --subset ci --fail-fast

# JSON output for machine parsing
python run_evals.py --subset ci --output json

# Full mode (requires real services + API keys)
TEST_DATABASE_URL=postgresql+asyncpg://underwriting:underwriting@localhost:5432/underwriting \
  OPENAI_API_KEY=sk-... \
  python run_evals.py --mode full --subset ci

# Push to LangSmith (requires LANGSMITH_API_KEY)
LANGSMITH_API_KEY=ls__... \
  LANGSMITH_PROJECT=ci-underwriting-evals \
  EVAL_EXPERIMENT_NAME=my-experiment-$(date +%Y%m%d) \
  python run_evals.py --mode full --subset all --langsmith
```

### Interpreting exit codes

| Code | Meaning | Action |
|------|---------|--------|
| 0 | All blocking thresholds passed | Safe to merge |
| 1 | One or more blocking evaluators failed | Investigate failing cases, do not merge |
| 2 | Config or dataset validation error | Check `TEST_DATABASE_URL` is set for full mode |

### Interpreting a failure

When a blocking evaluator fails:
```
[FAIL] recommendation_accuracy: 84.0% < threshold 90.0%
```

To debug:
```bash
# Get case-level detail
python run_evals.py --subset ci --output json | jq '.evaluators.recommendation_accuracy.failed_cases'

# Re-run just the failing case
python run_evals.py --case-id case-07 --output json | jq .
```

In full mode, navigate to LangSmith under the `ci-underwriting-evals` project and inspect
the full workflow trace for the failing case — every node's input/output is captured.

### CI evaluator thresholds

| Evaluator | Threshold | On Failure |
|-----------|-----------|------------|
| `recommendation_accuracy` | ≥ 90% | Block merge |
| `human_review_routing` | ≥ 90% | Block merge |
| `structured_output_validity` | 100% | Block merge |
| `faithfulness` | ≥ 80% | Block merge |
| `rule_coverage` | 100% | Block merge |
| `citation_precision` | ≥ 75% | Warning only |
| `p95_latency` | ≤ 45s | Warning only |

`citation_precision` and `rule_coverage` are always SKIP in fake mode
(the mock runner uses a placeholder narrative with no chunk IDs or rule codes).
They activate automatically when `--mode full` is passed.

---

## 8. Local Observability Testing

Prometheus and Grafana start automatically with `docker compose up`.

### Access the dashboards

```bash
open http://localhost:9090    # Prometheus — raw metrics and alert rules
open http://localhost:3001    # Grafana — login: admin / underwriting
```

In Grafana, navigate to **Dashboards → AI Underwriting Platform** to see:
- Assessment throughput, latency (p50/p95/p99), and failure rate
- Decision distribution by line of business
- Human review queue depth
- LangGraph node duration per node
- LLM latency and token usage (if OpenAI API key is set and quota available)
- External API call latency and error rates
- RAG retrieval duration (semantic / keyword / hybrid)
- Document ingestion status

### Verify metrics are being scraped

```bash
curl -s http://localhost:9090/api/v1/targets | jq '.data.activeTargets[] | {job: .labels.job, health: .health}'
```

All three services should appear as `"health": "up"`:
- `job: underwriting-api`
- `job: underwriting-agent`
- `job: document-ingestion`

### Useful PromQL queries

Open `http://localhost:9090` and run these queries:

```promql
# Assessment throughput (last 5 minutes)
sum(rate(underwriting_assessments_total[5m]))

# Recommendation distribution
sum by (recommendation) (underwriting_assessments_total)

# P95 end-to-end latency
histogram_quantile(0.95, rate(underwriting_assessment_latency_seconds_bucket[5m]))

# Which workflow node is taking longest?
sum by (node) (rate(underwriting_workflow_node_duration_seconds_sum[5m]))
/ sum by (node) (rate(underwriting_workflow_node_duration_seconds_count[5m]))

# External API error rate
sum by (api) (rate(underwriting_external_api_call_duration_seconds_count{status_code!~"2.."}[5m]))

# LLM token usage rate (if API key is set)
sum by (token_type) (rate(underwriting_llm_token_usage_total[5m]))

# Human review queue depth
underwriting_human_review_queue_depth
```

### Generate load to populate dashboards

```bash
# Submit 10 applications in quick succession
for i in $(seq 1 10); do
  curl -s -X POST http://localhost:8000/v1/applications \
    -H "Content-Type: application/json" \
    -H "X-Dev-User: test-underwriter" \
    -d "{
      \"applicant\": {\"applicant_id\": \"LOAD-$i\", \"name\": \"Load Test $i\"},
      \"coverage_request\": {\"line_of_business\": \"term_life\", \"face_amount\": 500000, \"effective_date\": \"2024-07-01\"}
    }" > /dev/null
done
```

### Check alert rules

```bash
curl -s http://localhost:9090/api/v1/rules | jq '.data.groups[].rules[] | {name: .name, state: .state}'
```

Alert rule names (from `observability/prometheus/alert_rules.yml`):
- `UnderwritingHighFailureRate`
- `UnderwritingHighLatency`
- `ExternalAPIHighErrorRate`
- `HighHumanReviewRate`
- Plus 4 more covering document ingestion and LLM availability

---

## 9. AWS Infrastructure Deployment

**Assumption:** You have already created:
- S3 bucket for Terraform state: `{org}-tfstate-{aws_account_id}`
- DynamoDB table for state locks: `terraform-state-locks`
- ACM certificate for your domain in `us-east-1`

If the S3 bucket and DynamoDB table don't exist yet, create them first:

```bash
# Create S3 state bucket (versioning required)
aws s3api create-bucket \
  --bucket myorg-tfstate-$(aws sts get-caller-identity --query Account --output text) \
  --region us-east-1

aws s3api put-bucket-versioning \
  --bucket myorg-tfstate-$(aws sts get-caller-identity --query Account --output text) \
  --versioning-configuration Status=Enabled

# Create DynamoDB lock table
aws dynamodb create-table \
  --table-name terraform-state-locks \
  --attribute-definitions AttributeName=LockID,AttributeType=S \
  --key-schema AttributeName=LockID,KeyType=HASH \
  --billing-mode PAY_PER_REQUEST \
  --region us-east-1
```

### Step 1 — Update environment tfvars

Before running Terraform, update the placeholder values in
`infra/terraform-aws/environments/dev.tfvars` (or `staging.tfvars` / `prod.tfvars`):

```bash
# Replace these placeholder values:
aws_account_id     = "REPLACE_WITH_ACCOUNT_ID"      # your 12-digit AWS account ID
ecr_registry       = "REPLACE_WITH_ACCOUNT_ID.dkr.ecr.us-east-1.amazonaws.com"
eks_public_access_cidrs = ["REPLACE_WITH_VPN_CIDR"]  # prod/staging only — not 0.0.0.0/0
```

For `prod.tfvars`, also verify:
- `single_nat_gateway = false` (one NAT per AZ — required for HA)
- `db_multi_az = true`
- `db_deletion_protection = true`

### Step 2 — Initialize Terraform with environment-specific backend

```bash
cd infra/terraform-aws

# Initialize (replace myorg and 123456789012 with real values)
terraform init \
  -backend-config="bucket=myorg-tfstate-123456789012" \
  -backend-config="key=dev/underwriting-platform.tfstate" \
  -backend-config="region=us-east-1" \
  -backend-config="encrypt=true" \
  -backend-config="dynamodb_table=terraform-state-locks"
```

One state file per environment (`dev/`, `staging/`, `prod/`). Never use `terraform workspace` —
separate keys allow per-env IAM restrictions.

### Step 3 — Plan and review

```bash
terraform plan -var-file="environments/dev.tfvars" -out=dev.tfplan
```

Review the plan output carefully before applying. Expected resource count on first apply:
approximately 80–100 resources (VPC, subnets, NAT gateways, EKS cluster, node groups, RDS,
ElastiCache, S3 buckets, IAM roles, OIDC provider).

### Step 4 — Apply

```bash
terraform apply dev.tfplan
```

First apply takes 15–25 minutes (EKS cluster creation is the longest step at ~10 minutes).

### Step 5 — Configure kubectl

```bash
# Get kubeconfig (command output by Terraform)
$(terraform output -raw kubeconfig_command)

# Or manually:
aws eks update-kubeconfig \
  --region us-east-1 \
  --name underwriting-dev \
  --alias underwriting-dev
```

### Step 6 — Verify EKS cluster

```bash
kubectl cluster-info
kubectl get nodes -o wide    # should show system and application node groups
kubectl get nodes -l role=application    # application nodes only
```

### Step 7 — Install cluster add-ons (required before app charts)

These two add-ons must be installed before the Helm app charts because:
- `aws-load-balancer-controller` is required for the Ingress resource to create an ALB
- `external-secrets-operator` is required for `ExternalSecret` resources to sync from Secrets Manager

```bash
# Get IAM role ARNs from Terraform outputs
ALB_CONTROLLER_ROLE_ARN=$(terraform output -raw alb_controller_role_arn)
EXTERNAL_SECRETS_ROLE_ARN=$(terraform output -raw external_secrets_role_arn)

# Install AWS Load Balancer Controller
helm repo add eks https://aws.github.io/eks-charts
helm repo update
helm install aws-load-balancer-controller eks/aws-load-balancer-controller \
  --namespace kube-system \
  --set clusterName=underwriting-dev \
  --set serviceAccount.create=true \
  --set serviceAccount.annotations."eks\.amazonaws\.io/role-arn"=${ALB_CONTROLLER_ROLE_ARN}

# Install External Secrets Operator
helm repo add external-secrets https://charts.external-secrets.io
helm install external-secrets external-secrets/external-secrets \
  --namespace external-secrets \
  --create-namespace \
  --set serviceAccount.annotations."eks\.amazonaws\.io/role-arn"=${EXTERNAL_SECRETS_ROLE_ARN}

# Install stakater/Reloader (required for zero-touch secrets rotation)
helm repo add stakater https://stakater.github.io/stakater-charts
helm install reloader stakater/reloader \
  --namespace kube-system

# Verify add-ons are running
kubectl get pods -n kube-system | grep aws-load-balancer-controller
kubectl get pods -n external-secrets
```

**Known gap:** The `ClusterSecretStore` resource is not included in any Helm chart.
You must create it manually before deploying app charts (see Section 10).

---

## 10. AWS Secrets Setup

All secrets live in AWS Secrets Manager. The External Secrets Operator syncs them
into Kubernetes Secrets every hour.

### Step 1 — Create Secrets Manager entries

Replace `dev` with your environment prefix (`staging`, `production`).

```bash
# Shared secrets (OpenAI for embeddings + synthesis, LangSmith)
aws secretsmanager create-secret \
  --name "dev/underwriting/shared" \
  --secret-string '{
    "openai_api_key": "sk-...",
    "langsmith_api_key": "ls__..."
  }' \
  --region us-east-1

# Database credentials (connection string — asyncpg URL format)
aws secretsmanager create-secret \
  --name "dev/underwriting/db-credentials" \
  --secret-string '{
    "connection_string": "postgresql+asyncpg://underwriting:<password>@<rds-endpoint>:5432/underwriting",
    "alembic_connection_string": "postgresql://underwriting:<password>@<rds-endpoint>:5432/underwriting",
    "username": "underwriting",
    "password": "<password>",
    "host": "<rds-endpoint>",
    "port": "5432",
    "dbname": "underwriting"
  }' \
  --region us-east-1

# Redis URL
aws secretsmanager create-secret \
  --name "dev/underwriting/redis" \
  --secret-string '{"redis_url": "redis://<elasticache-endpoint>:6379/0"}' \
  --region us-east-1

# Okta auth config
aws secretsmanager create-secret \
  --name "dev/underwriting/auth" \
  --secret-string '{
    "okta_domain": "https://yourorg.okta.com",
    "okta_audience": "api://underwriting",
    "okta_jwks_uri": "https://yourorg.okta.com/oauth2/v1/keys"
  }' \
  --region us-east-1
```

Get the RDS endpoint and ElastiCache endpoint from Terraform outputs:
```bash
terraform output rds_endpoint
terraform output redis_endpoint
```

### Step 2 — Create the ClusterSecretStore

The Helm charts reference `secretStoreName: aws-secrets-manager`. This `ClusterSecretStore`
must exist before the app charts are deployed.

```bash
cat <<EOF | kubectl apply -f -
apiVersion: external-secrets.io/v1beta1
kind: ClusterSecretStore
metadata:
  name: aws-secrets-manager
spec:
  provider:
    aws:
      service: SecretsManager
      region: us-east-1
      auth:
        jwt:
          serviceAccountRef:
            name: external-secrets
            namespace: external-secrets
EOF
```

### Step 3 — Verify ExternalSecret sync (after app charts are installed)

```bash
kubectl get externalsecrets -n underwriting
kubectl describe externalsecret underwriting-api-secrets -n underwriting
# STATUS should show "SecretSynced"

# Verify the K8s Secret was created
kubectl get secret underwriting-api-secrets -n underwriting
kubectl get secret -n underwriting   # list all secrets
```

If an ExternalSecret shows `SecretSyncError`, check:
1. The Secrets Manager path matches what's in `externalSecrets.secretsPrefix + "/" + secretManagerPath`
2. The IRSA role has `secretsmanager:GetSecretValue` permission for the secret's ARN
3. The `ClusterSecretStore` status is `Valid`

---

## 11. Container Registry (ECR) Setup

ECR repositories are created by Terraform (`modules/data` outputs ECR ARNs).

### Step 1 — Verify ECR repositories exist

```bash
aws ecr describe-repositories --region us-east-1 --query 'repositories[].repositoryName'
# Should include: underwriting-api, underwriting-agent, document-ingestion
# Note: mock-services has no ECR repository — it is not deployed via CI (see gap note below)
```

### Step 2 — Authenticate Docker with ECR

```bash
AWS_ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
aws ecr get-login-password --region us-east-1 \
  | docker login --username AWS --password-stdin \
    ${AWS_ACCOUNT_ID}.dkr.ecr.us-east-1.amazonaws.com
```

### Step 3 — Build and push images

```bash
AWS_ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
ECR_REGISTRY="${AWS_ACCOUNT_ID}.dkr.ecr.us-east-1.amazonaws.com"
IMAGE_TAG=$(git rev-parse --short HEAD)    # use git SHA, not "latest" in production

# Build and push underwriting-api
docker build -t underwriting-api services/underwriting-api/
docker tag underwriting-api:latest ${ECR_REGISTRY}/underwriting-api:${IMAGE_TAG}
docker push ${ECR_REGISTRY}/underwriting-api:${IMAGE_TAG}

# Build and push underwriting-agent
docker build -t underwriting-agent services/underwriting-agent/
docker tag underwriting-agent:latest ${ECR_REGISTRY}/underwriting-agent:${IMAGE_TAG}
docker push ${ECR_REGISTRY}/underwriting-agent:${IMAGE_TAG}

# Build and push document-ingestion
docker build -t document-ingestion services/document-ingestion/
docker tag document-ingestion:latest ${ECR_REGISTRY}/document-ingestion:${IMAGE_TAG}
docker push ${ECR_REGISTRY}/document-ingestion:${IMAGE_TAG}
```

**Production note:** Never push the `latest` tag to production ECR. Always use the git SHA.
The `image_tag = "latest"` in `prod.tfvars` is a placeholder — override it with the commit SHA
before deploying.

**Known gap — mock-services in dev/staging EKS:**
`app-deploy-aws.yml` does not build or push `mock-services` and there is no Helm chart for it.
However, `helm/values/aws-dev.yaml` and `helm/values/aws-staging.yaml` reference `http://mock-services:8003/...`
for all external API URLs. Until mock-services is deployed as a Helm chart, those services cannot
reach the mocked external APIs in dev/staging EKS.

Workaround for dev/staging: push mock-services manually and deploy with `kubectl`:
```bash
docker build -t mock-services services/mock-services/
docker tag mock-services:latest ${ECR_REGISTRY}/mock-services:latest
docker push ${ECR_REGISTRY}/mock-services:latest

kubectl create deployment mock-services \
  --image=${ECR_REGISTRY}/mock-services:latest \
  --namespace underwriting -- python -m mock_services.main
kubectl expose deployment mock-services --port=8003 --name=mock-services --namespace=underwriting
```

Long-term fix: add a `helm/charts/mock-services/` chart and include it in `app-deploy-aws.yml`.

---

## 12. Helm Deployment to EKS

Run from the repo root. All charts are in `helm/charts/`.

### Step 1 — Create namespace

```bash
kubectl create namespace underwriting
```

### Step 2 — Gather required values from Terraform

```bash
cd infra/terraform-aws

API_ROLE_ARN=$(terraform output -raw api_service_role_arn)
AGENT_ROLE_ARN=$(terraform output -raw agent_service_role_arn)
INGESTION_ROLE_ARN=$(terraform output -raw ingestion_service_role_arn)

# Your ACM certificate ARN (from AWS Console or CLI)
ACM_CERT_ARN=$(aws acm list-certificates --region us-east-1 \
  --query 'CertificateSummaryList[?DomainName==`*.underwriting.example.com`].CertificateArn' \
  --output text)

cd ../..
```

### Step 3 — Deploy underwriting-api

```bash
ENV=dev    # dev | staging | prod
IMAGE_TAG=$(git rev-parse --short HEAD)
ECR_REGISTRY="${AWS_ACCOUNT_ID}.dkr.ecr.us-east-1.amazonaws.com"

helm upgrade --install underwriting-api helm/charts/underwriting-api \
  --namespace underwriting \
  --values helm/values/${ENV}.yaml \
  --set image.repository=${ECR_REGISTRY}/underwriting-api \
  --set image.tag=${IMAGE_TAG} \
  --set serviceAccount.iamRoleArn=${API_ROLE_ARN} \
  --set ingress.annotations."alb\.ingress\.kubernetes\.io/certificate-arn"=${ACM_CERT_ARN} \
  --set ingress.hosts[0].host=api.underwriting.example.com \
  --wait --timeout 5m
```

### Step 4 — Deploy underwriting-agent

```bash
helm upgrade --install underwriting-agent helm/charts/underwriting-agent \
  --namespace underwriting \
  --values helm/values/${ENV}.yaml \
  --set image.repository=${ECR_REGISTRY}/underwriting-agent \
  --set image.tag=${IMAGE_TAG} \
  --set serviceAccount.iamRoleArn=${AGENT_ROLE_ARN} \
  --wait --timeout 5m
```

### Step 5 — Deploy document-ingestion

```bash
helm upgrade --install document-ingestion helm/charts/document-ingestion \
  --namespace underwriting \
  --values helm/values/${ENV}.yaml \
  --set image.repository=${ECR_REGISTRY}/document-ingestion \
  --set image.tag=${IMAGE_TAG} \
  --set serviceAccount.iamRoleArn=${INGESTION_ROLE_ARN} \
  --wait --timeout 5m
```

### Step 6 — Deploy observability chart

```bash
cd helm/charts/observability && helm dependency update && cd -

helm upgrade --install observability helm/charts/observability \
  --namespace underwriting \
  --wait --timeout 5m
```

### Step 7 — Verify all pods are running

```bash
kubectl get pods -n underwriting -o wide
kubectl get deployments -n underwriting
kubectl get services -n underwriting
kubectl get hpa -n underwriting
kubectl get ingress -n underwriting
```

Expected pods:
- `underwriting-api-*` (2 replicas minimum)
- `underwriting-agent-*` (2 replicas minimum)
- `document-ingestion-*` (1+ replicas)

### Step 8 — Check ExternalSecrets synced

```bash
kubectl get externalsecrets -n underwriting
# All should show READY=True, STATUS=SecretSynced
```

### Run database migrations in Kubernetes

**Known gap:** There is no init container in the Helm charts for running migrations.
Until this is added, run migrations manually after deploying `underwriting-api`:

```bash
# Get the DATABASE_URL from the synced K8s Secret
DB_URL=$(kubectl get secret underwriting-api-secrets -n underwriting \
  -o jsonpath='{.data.DATABASE_URL}' | base64 -d)

# Run migrations in a one-off pod using the underwriting-api image
kubectl run migrate --rm --restart=Never -it \
  --namespace underwriting \
  --image=${ECR_REGISTRY}/underwriting-api:${IMAGE_TAG} \
  --env="DATABASE_URL=${DB_URL}" \
  --command -- alembic upgrade head
```

---

## 13. ALB and Ingress Verification

### Step 1 — Wait for ALB provisioning

After `helm upgrade` completes, the ALB Controller reads the Ingress resource and provisions
an Application Load Balancer. This takes 1–3 minutes.

```bash
kubectl get ingress -n underwriting
# ADDRESS column will populate once ALB is ready
```

```bash
# Watch the Ingress until ADDRESS appears
kubectl get ingress -n underwriting -w
```

### Step 2 — Get the ALB DNS name

```bash
ALB_DNS=$(kubectl get ingress -n underwriting \
  -o jsonpath='{.items[0].status.loadBalancer.ingress[0].hostname}')
echo "ALB: ${ALB_DNS}"
```

### Step 3 — Create Route 53 CNAME record

In AWS Console → Route 53 → Hosted Zone for `underwriting.example.com`:
- Create CNAME record: `api.underwriting.example.com` → `${ALB_DNS}`

Or via CLI:
```bash
HOSTED_ZONE_ID=Z1234567890   # your hosted zone ID
aws route53 change-resource-record-sets \
  --hosted-zone-id ${HOSTED_ZONE_ID} \
  --change-batch '{
    "Changes": [{
      "Action": "UPSERT",
      "ResourceRecordSet": {
        "Name": "api.underwriting.example.com",
        "Type": "CNAME",
        "TTL": 300,
        "ResourceRecords": [{"Value": "'${ALB_DNS}'"}]
      }
    }]
  }'
```

### Step 4 — Verify TLS and routing

```bash
# Health check via ALB DNS (no DNS propagation required)
curl -H "Host: api.underwriting.example.com" https://${ALB_DNS}/health \
  --resolve api.underwriting.example.com:443:${ALB_DNS_IP} -k

# Health check via hostname (after DNS propagates, ~5 minutes)
curl https://api.underwriting.example.com/health

# Verify TLS certificate
openssl s_client -connect api.underwriting.example.com:443 -servername api.underwriting.example.com \
  </dev/null 2>/dev/null | openssl x509 -noout -subject -issuer -dates
```

### Troubleshooting ALB provisioning

If the ALB does not provision within 5 minutes:

```bash
# Check ALB Controller logs
kubectl logs -n kube-system -l app.kubernetes.io/name=aws-load-balancer-controller --tail=50

# Common issues:
# 1. IRSA role not attached → check serviceAccount.annotations on the controller
# 2. Subnets not tagged → public subnets need tag: kubernetes.io/role/elb=1
# 3. Certificate ARN wrong → verify ACM cert is in us-east-1 and ISSUED status
```

---

## 14. AWS Data Setup

Policy documents live in S3. The ingestion service reads from S3 and writes embeddings to RDS.

### Step 1 — Upload sample policy documents to S3

```bash
S3_BUCKET=$(terraform output -raw s3_documents_bucket)

aws s3 cp data/sample_policies/term_life_product_guidelines_2024.txt \
  s3://${S3_BUCKET}/sample_policies/term_life_product_guidelines_2024.txt

aws s3 cp data/sample_policies/term_life_product_guidelines_2024.meta.json \
  s3://${S3_BUCKET}/sample_policies/term_life_product_guidelines_2024.meta.json

aws s3 cp data/sample_policies/whole_life_product_guidelines_2024.txt \
  s3://${S3_BUCKET}/sample_policies/whole_life_product_guidelines_2024.txt

aws s3 cp data/sample_policies/whole_life_product_guidelines_2024.meta.json \
  s3://${S3_BUCKET}/sample_policies/whole_life_product_guidelines_2024.meta.json
```

### Step 2 — Trigger ingestion via API

The `/ingest` endpoint takes a `source_path` — a file path accessible on the
`document-ingestion` pod's filesystem. The pod has the S3 documents bucket accessible
via IRSA, but the current implementation reads a local path (`os.path.exists`).
The workflow for dev/staging EKS is to exec into the pod and trigger ingestion from
a file that was either baked into the image or downloaded with `aws s3 cp`.

```bash
# Port-forward the document-ingestion service for dev testing
kubectl port-forward -n underwriting svc/document-ingestion 8002:8002 &

# First, copy sample policies into the pod
INGESTION_POD=$(kubectl get pod -n underwriting -l app=document-ingestion -o name | head -1)
kubectl cp data/sample_policies/term_life_product_guidelines_2024.txt \
  underwriting/${INGESTION_POD##*/}:/tmp/term_life_product_guidelines_2024.txt
kubectl cp data/sample_policies/term_life_product_guidelines_2024.meta.json \
  underwriting/${INGESTION_POD##*/}:/tmp/term_life_product_guidelines_2024.meta.json

# Trigger ingestion using the in-pod file path (endpoint is /ingest, not /v1/ingest)
curl -s -X POST http://localhost:8002/ingest \
  -H "Content-Type: application/json" \
  -d '{
    "source_path": "/tmp/term_life_guidelines_2024.txt",
    "document_name": "Term Life Product Guidelines 2024",
    "line_of_business": "term_life",
    "policy_version": "2024-01",
    "effective_date": "2024-01-01",
    "uploaded_by": "system"
  }' | jq .
```

**Known gap — S3-native ingestion:** The current `document-ingestion` service reads files
from the local filesystem (`os.path.exists`). A production-grade implementation would accept
an S3 URI in `source_path` and download from S3 using the IRSA-provisioned boto3 client.
Until that is implemented, use `kubectl cp` to stage files into the pod as shown above.

### Step 3 — Verify embeddings in RDS

RDS is not a Kubernetes service — there is no `svc/postgres` to port-forward to. Connect
via a jump pod that has `psql` installed and network access to the RDS endpoint.

```bash
RDS_HOST=$(aws secretsmanager get-secret-value \
  --secret-id "dev/underwriting/db-credentials" \
  --query 'SecretString' --output text | jq -r .host)
DB_PASS=$(aws secretsmanager get-secret-value \
  --secret-id "dev/underwriting/db-credentials" \
  --query 'SecretString' --output text | jq -r .password)

# Run a one-off psql pod inside the cluster (has network access to isolated subnet)
kubectl run psql-check --rm -it --restart=Never \
  --namespace underwriting \
  --image=postgres:16 \
  --env="PGPASSWORD=${DB_PASS}" \
  --command -- psql -h "${RDS_HOST}" -U underwriting -d underwriting -c "
SELECT document_name, chunk_count, status
FROM policy_documents
ORDER BY uploaded_at DESC;"
```

---

## 15. AWS API Smoke Test

Use a valid Okta JWT obtained from your Okta developer console, or use a
service account token if your org has one configured for testing.

**Assumption:** DNS has propagated for `api.underwriting.example.com`.

```bash
# Obtain a token (replace with your org's token acquisition method)
TOKEN=$(curl -s -X POST https://yourorg.okta.com/oauth2/v1/token \
  -d "grant_type=client_credentials&client_id=${OKTA_CLIENT_ID}&client_secret=${OKTA_CLIENT_SECRET}&scope=api://underwriting" \
  | jq -r .access_token)

BASE_URL="https://api.underwriting.example.com"

# 1. Liveness probe (no auth required)
curl -s ${BASE_URL}/health | jq .

# 2. Readiness probe (no auth required)
curl -s ${BASE_URL}/ready | jq .
# Expected: {"status": "ready", "checks": {"database": {"status": "ok"}, "redis": {...}}}

# 3. Submit an application
RESPONSE=$(curl -s -X POST ${BASE_URL}/v1/applications \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "applicant": {
      "applicant_id": "SMOKE-001",
      "name": "Jane Smith",
      "dob": "1985-03-20",
      "gender": "female",
      "nicotine_status": "never",
      "height_inches": 65,
      "weight_lbs": 135,
      "annual_income": 120000
    },
    "coverage_request": {
      "line_of_business": "term_life",
      "face_amount": 500000,
      "benefit_period_years": 20,
      "premium_mode": "annual",
      "effective_date": "2024-07-01"
    }
  }')
echo $RESPONSE | jq .

APPLICATION_ID=$(echo $RESPONSE | jq -r .application_id)
RUN_ID=$(echo $RESPONSE | jq -r .run_id)

# 4. Poll for assessment result (retry until status != queued/processing)
for i in $(seq 1 20); do
  STATUS=$(curl -s ${BASE_URL}/v1/applications/${APPLICATION_ID}/assessment \
    -H "Authorization: Bearer ${TOKEN}" | jq -r .run_status)
  echo "Attempt $i: ${STATUS}"
  if [ "${STATUS}" = "complete" ] || [ "${STATUS}" = "failed" ]; then break; fi
  sleep 3
done

# 5. Retrieve final assessment
curl -s ${BASE_URL}/v1/applications/${APPLICATION_ID}/assessment \
  -H "Authorization: Bearer ${TOKEN}" | jq '{recommendation, confidence_score, human_review_required}'
```

Expected: `recommendation` is one of `approve`, `refer`, `decline`. `confidence_score` is between 0 and 1.

---

## 16. Evaluation and Post-Deploy Validation

### Run offline evals against staging

After deploying to staging, run the full eval suite before promoting to prod:

```bash
# RDS is not a K8s service — use a one-off pod to proxy the connection.
# The pod runs inside the cluster and has network access to the isolated RDS subnet.
RDS_HOST=$(aws secretsmanager get-secret-value \
  --secret-id "staging/underwriting/db-credentials" \
  --query 'SecretString' --output text | jq -r .host)
DB_PASS=$(aws secretsmanager get-secret-value \
  --secret-id "staging/underwriting/db-credentials" \
  --query 'SecretString' --output text | jq -r .password)

# socat proxy pod: listens on localhost:5434 and forwards to RDS
kubectl run rds-proxy --rm -it --restart=Never \
  --namespace underwriting \
  --image=alpine/socat \
  --port=5434 \
  -- socat TCP-LISTEN:5434,fork TCP:${RDS_HOST}:5432 &

kubectl port-forward -n underwriting pod/rds-proxy 5434:5434 &

export TEST_DATABASE_URL="postgresql+asyncpg://underwriting:${DB_PASS}@localhost:5434/underwriting"
export OPENAI_API_KEY="sk-..."
export LANGSMITH_API_KEY="ls__..."
export LANGSMITH_PROJECT="staging-underwriting-evals"
export EVAL_EXPERIMENT_NAME="staging-deploy-$(date +%Y%m%d-%H%M)"

cd evals
python run_evals.py --mode full --subset all --langsmith

# Exit code must be 0 before promoting to prod
echo "Exit code: $?"
```

### CI gate behavior (automatic on every PR)

The `app-ci.yml` workflow runs on every PR touching `services/`, `shared/`, or `evals/**`
(note: does **not** trigger on `helm/` changes):
```
ruff lint → mypy → pytest unit → pytest integration → docker build verify
```
There is no eval step in `app-ci.yml`. Evaluations run only in `app-deploy-aws.yml` post-deploy.

The `app-deploy-aws.yml` workflow runs post-deploy evals on every merge to main:
```
ECR push → helm upgrade → LangSmith evals (full mode, all 50 cases) → rollback if eval fails
```

If evals fail post-deploy, the workflow calls:
```bash
helm rollback underwriting-api -n underwriting
helm rollback underwriting-agent -n underwriting
helm rollback document-ingestion -n underwriting
```

### Online monitoring thresholds

In production, LangSmith monitors the `prod-underwriting-agent` project continuously:
- Rolling 1-hour `recommendation_accuracy` drops below 85% → alert
- Human underwriter override rate > 20% in a day → page ML team

---

## 17. CI/CD Workflows

Four GitHub Actions workflows in `.github/workflows/`:

### `app-ci.yml` — PR quality gate

Triggers on: any PR or push to `main` touching `services/`, `shared/`, or `evals/`.
Does **not** trigger on `helm/` changes. Does **not** push to ECR (no AWS credentials).

```
Jobs: lint → unit-tests (matrix per service) → integration-tests → build
  lint:               ruff lint + format check + mypy (all services in parallel)
  unit-tests:         pytest tests/unit/ per service (80% coverage gate)
  integration-tests:  docker compose up postgres redis mock-services → pytest tests/integration/
  build:              docker build (verify only, no push) for all 3 app images
```

There is **no eval job** in `app-ci.yml`. Evaluations run only post-deploy in `app-deploy-aws.yml`.

### `app-deploy-aws.yml` — Staging and production deploy

Triggers on push to `main` or tag `v*` touching `services/`, `shared/`, or `helm/`.
- Push to `main` → deploys to staging
- Tag `v*` (e.g., `v1.2.0`) → deploys to prod (requires GitHub Environment approval)

Uses GitHub OIDC federation — no static AWS keys stored in GitHub Secrets.

```
Jobs: setup → push-images → deploy → post-deploy-evals (staging only) / rollback (on failure)
  setup:              derive environment (staging|prod) and cluster name from git ref
  push-images:        ECR login + build + push 3 images (tag = full git SHA)
  deploy:             helm upgrade underwriting-api / underwriting-agent / document-ingestion
  post-deploy-evals:  python evals/run_evals.py --mode full --subset all --langsmith
                      (runs only on staging; exits non-zero if blocking threshold fails)
  rollback:           helm rollback all 3 charts if deploy job fails
```

Required GitHub secrets (set at the repository or GitHub Environment level):
```
AWS_ACCOUNT_ID:             123456789012
API_SERVICE_ROLE_ARN:       arn:aws:iam::...:role/underwriting-api-irsa
AGENT_SERVICE_ROLE_ARN:     arn:aws:iam::...:role/underwriting-agent-irsa
INGESTION_SERVICE_ROLE_ARN: arn:aws:iam::...:role/document-ingestion-irsa
ACM_CERT_ARN:               arn:aws:acm:us-east-1:...:certificate/...
API_HOSTNAME:               api.underwriting.example.com
LANGSMITH_API_KEY:          ls__...
OPENAI_API_KEY:             sk-...     # used for both embeddings and LLM synthesis
STAGING_API_URL:            https://api.underwriting.example.com
```

Note: `AWS_REGION`, `ECR_REGISTRY`, `EKS_CLUSTER_NAME`, and the Helm env overlay are
**not** secrets — they are computed inside the workflow from `secrets.AWS_ACCOUNT_ID`
and the git ref. Do not add them as GitHub secrets.

### `infra-plan-aws.yml` — Infrastructure PR preview

Triggers on: any PR touching `infra/terraform-aws/**`.
Runs plan for both `dev` and `staging` environments in parallel (matrix strategy).
Uses IAM role `github-actions-infra-plan` (read-only; cannot apply changes).

```
Steps:
  1. terraform fmt -check -recursive
  2. terraform init (with -backend-config flags)
  3. terraform validate
  4. terraform plan -var-file=environments/{env}.tfvars
  5. Post plan output as PR comment (requires pull-requests: write permission)
```

Required GitHub secrets:
```
AWS_ACCOUNT_ID:   123456789012
TF_STATE_BUCKET:  myorg-tfstate-123456789012
```

### `infra-apply-aws.yml` — Infrastructure apply

Triggers on push to `main` (auto for dev; manual `workflow_dispatch` for staging/prod).
Uses per-environment IAM roles with `MFA-equivalent` GitHub Environment approval for prod:
- `github-actions-infra-apply-dev`
- `github-actions-infra-apply-staging`
- `github-actions-infra-apply-prod`

```
Steps:
  1. Configure AWS credentials (OIDC → github-actions-infra-apply-{env})
  2. terraform init + plan (pre-apply verification)
  3. terraform apply
  4. Capture non-sensitive outputs and write cluster name to SSM
```

Required GitHub secrets:
```
AWS_ACCOUNT_ID:   123456789012
TF_STATE_BUCKET:  myorg-tfstate-123456789012
```

### OIDC federation setup

GitHub Actions authenticates to AWS without stored access keys. The trust policy
on the IAM role restricts to a specific GitHub repo and branch:

```json
{
  "Effect": "Allow",
  "Principal": {"Federated": "arn:aws:iam::ACCOUNT:oidc-provider/token.actions.githubusercontent.com"},
  "Action": "sts:AssumeRoleWithWebIdentity",
  "Condition": {
    "StringEquals": {
      "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
      "token.actions.githubusercontent.com:sub": "repo:your-org/underwriting-platform:ref:refs/heads/main"
    }
  }
}
```

The workflow YAML requires:
```yaml
permissions:
  id-token: write
  contents: read
```

---

## 18. Rollback Procedures

### Helm rollback (application rollback)

```bash
# List deployment history for a release
helm history underwriting-api -n underwriting
helm history underwriting-agent -n underwriting
helm history document-ingestion -n underwriting

# Roll back to the previous revision
helm rollback underwriting-api -n underwriting
helm rollback underwriting-agent -n underwriting
helm rollback document-ingestion -n underwriting

# Roll back to a specific revision number
helm rollback underwriting-api 3 -n underwriting
```

Verify rollback:
```bash
kubectl rollout status deployment/underwriting-api -n underwriting
kubectl get pods -n underwriting    # should show new pods in Running state
curl https://api.underwriting.example.com/health
```

### Kubernetes rolling rollback (without Helm)

```bash
# Revert to the previous Deployment spec
kubectl rollout undo deployment/underwriting-api -n underwriting

# Check rollout status
kubectl rollout status deployment/underwriting-api -n underwriting

# View rollout history
kubectl rollout history deployment/underwriting-api -n underwriting
```

### Database rollback (Alembic)

```bash
# Roll back one migration
kubectl run alembic-rollback --rm --restart=Never -it \
  --namespace underwriting \
  --image=${ECR_REGISTRY}/underwriting-api:${IMAGE_TAG} \
  --env="DATABASE_URL=${DB_URL}" \
  --command -- alembic downgrade -1

# Roll back to a specific version
kubectl run alembic-rollback --rm --restart=Never -it \
  --namespace underwriting \
  --image=${ECR_REGISTRY}/underwriting-api:${IMAGE_TAG} \
  --env="DATABASE_URL=${DB_URL}" \
  --command -- alembic downgrade 0001
```

**Warning:** Schema rollbacks on a running production database require a maintenance window
if the rollback removes columns that running pods still reference. Coordinate with all service
owners before rolling back a migration.

### Terraform rollback (infrastructure rollback)

Terraform does not have a `rollback` command. To revert infrastructure changes:

```bash
# Option 1: Revert the .tf files in git and re-apply
git revert HEAD    # revert the Terraform change commit
terraform apply -var-file="environments/dev.tfvars"

# Option 2: Restore from Terraform state backup
# (S3 versioning is enabled — retrieve the previous state version from the S3 console)
```

For EKS node group changes (e.g., instance type changes), rolling back requires destroying
the node group and recreating it. This drains pods to other node groups — ensure adequate
capacity on surviving node groups before proceeding.

---

## 19. Troubleshooting Guide

### Application issues

**1. All health checks pass but applications stay in `queued` status forever**

Diagnosis:
```bash
# Check if the agent is running
kubectl get pods -n underwriting | grep underwriting-agent
kubectl logs -n underwriting -l app=underwriting-agent --tail=100

# Check Redis queue
docker exec -it underwriting-redis redis-cli -n 1 LLEN underwriting:task_queue
# (or kubectl port-forward + redis-cli in K8s)
```

Fix: The agent is not consuming from the queue. Check `REDIS_URL` environment variable
is set correctly via ExternalSecret sync. Restart the agent deployment:
```bash
kubectl rollout restart deployment/underwriting-agent -n underwriting
```

---

**2. `POST /v1/applications` returns 401 Unauthorized**

Diagnosis:
```bash
# Local: ensure X-Dev-User header is present and ENVIRONMENT=local
curl -v http://localhost:8000/v1/applications -H "X-Dev-User: test"
# Look for: "dev bypass active" in logs

# Check auth middleware config
kubectl logs -n underwriting -l app=underwriting-api | grep -i "auth\|jwt\|okta"
```

Fix (local): Add `X-Dev-User: underwriter` header to the request.
Fix (AWS): Obtain a valid Okta JWT and pass as `Authorization: Bearer <token>`.

---

**3. ExternalSecret stays in `SecretSyncError` state**

Diagnosis:
```bash
kubectl describe externalsecret underwriting-api-secrets -n underwriting
# Look for: "StatusConditions" section — shows the error message
```

Common causes and fixes:
- **Secret path not found:** Verify the path in Secrets Manager matches `{secretsPrefix}/{secretManagerPath}`. The `secretsPrefix` in `values.yaml` defaults to `production` — override with `--set externalSecrets.secretsPrefix=dev` for dev.
- **IRSA role missing permission:** Check the IAM role has `secretsmanager:GetSecretValue` for the specific secret ARN.
- **ClusterSecretStore not created:** Follow Section 10 Step 2.

---

**4. ALB address column empty after `helm upgrade`**

Diagnosis:
```bash
kubectl logs -n kube-system -l app.kubernetes.io/name=aws-load-balancer-controller --tail=100
```

Common causes:
- IRSA role not attached to ALB controller service account → re-install with correct `role-arn` annotation
- Public subnets not tagged → add tag `kubernetes.io/role/elb=1` to public subnets in Terraform
- ACM certificate ARN is empty or invalid → verify `alb.ingress.kubernetes.io/certificate-arn` annotation on the Ingress resource

---

**5. Assessment `failure_reason: ofac_hit` for all applicants**

Diagnosis: All applicants are matching OFAC, which means the OFAC mock is returning `match_found: true` unconditionally.

Fix: Check that `applicant_id` does not start with `OFAC-` (that prefix is reserved for mock OFAC hits). Use a different prefix for test applicants.

---

**6. `retrieval_degraded: true` on all assessments**

Diagnosis:
```bash
curl -s http://localhost:8002/health | jq .    # is document-ingestion healthy?
curl -s http://localhost:8001/health | jq .    # is the agent healthy?
kubectl logs -n underwriting -l app=underwriting-agent | grep retrieval
```

Fix: The `document_retriever` node cannot reach the `document-ingestion` service. Verify:
1. `RETRIEVAL_BASE_URL` environment variable points to `http://document-ingestion:8002`
2. `document-ingestion` pod is running and healthy
3. Policy documents have been ingested (run Section 5 / Section 14)

When `retrieval_degraded=True`, the agent continues with empty context and forces human review regardless of confidence score — this is by design for the regulated environment.

---

**7. LLM synthesis uses rule-based fallback (no LLM reasoning in output)**

Diagnosis:
```bash
# Check if OpenAI key is set
kubectl exec -n underwriting -it $(kubectl get pod -n underwriting -l app=underwriting-agent -o name | head -1) \
  -- env | grep OPENAI_API_KEY
```

Fix: Set `openai_api_key` in Secrets Manager at `{env}/underwriting/shared`. The synthesizer
falls back to deterministic rules when the key is absent, invalid, or quota is exhausted — the
workflow still completes but `reasoning_narrative` contains a template response rather than
GPT-4o-generated reasoning. Check billing at platform.openai.com if quota is the issue.

---

**8. Eval suite exits with code 2 (config error)**

Diagnosis:
```bash
cd evals
python run_evals.py --mode full --subset ci 2>&1 | head -20
```

Fix: Full mode requires `TEST_DATABASE_URL` to be set as an environment variable.
Fake mode requires no environment variables. Check you passed `--mode full` intentionally.

---

**9. `helm upgrade` fails with `context deadline exceeded` (timeout)**

Diagnosis:
```bash
kubectl get pods -n underwriting    # are pods in CrashLoopBackOff or Pending?
kubectl describe pod -n underwriting $(kubectl get pod -n underwriting -o name | head -1)
```

Common causes:
- Pod CrashLoopBackOff: container fails to start. Check logs:
  ```bash
  kubectl logs -n underwriting -l app=underwriting-api --previous
  ```
- Pod Pending: no nodes available. Check HPA or node capacity:
  ```bash
  kubectl get nodes
  kubectl describe node <node-name> | grep -A5 "Allocated resources"
  ```
- ExternalSecret not synced: pod starts but env vars missing → container crash. Ensure ExternalSecrets are `SecretSynced` before helm deploy.

---

**10. Prometheus shows no metrics for a service**

Diagnosis:
```bash
curl -s http://localhost:9090/api/v1/targets | jq '.data.activeTargets[] | select(.health=="down")'
```

Fix: Check the service has a `/metrics` endpoint and that Prometheus `scrape_configs` in
`observability/prometheus/prometheus.yml` uses the correct service name and port. All three
services expose metrics at `/metrics` on their primary port.

---

**11. Docker Compose `migrate` service fails: "relation already exists"**

This is normal after a reset — Alembic tries to re-apply migrations on an existing schema.

Fix: If you see this after `docker compose up` (not `docker compose up -v`), the DB already
has the schema from a previous run. Either:
- Run `docker compose down -v` to fully reset (deletes all data)
- Ignore the error — the `migrate` service exits with code 1 but the app services start anyway
  and the schema is already correct

Alembic uses `alembic_version` table to track applied migrations. The "relation already exists"
error means migrations ran in a previous session and the volume was preserved.

---

**12. `kubectl` shows nodes not in `Ready` state**

Diagnosis:
```bash
kubectl describe node <node-name> | grep -A10 "Conditions:"
kubectl get events -n kube-system --sort-by=.metadata.creationTimestamp | tail -20
```

Fix: EKS managed node group may be rolling (after a Terraform update). Wait for the rolling
update to complete. If nodes are `NotReady` unexpectedly, check for pod disruption budget
violations or node group scaling events in the AWS Console.

---

**13. `openssl s_client` shows certificate for wrong domain**

Cause: ACM certificate ARN in the Ingress annotation is incorrect or the cert does not cover
the hostname.

Fix:
1. Verify the ACM cert is `ISSUED` in `us-east-1` (not another region — ALB requires us-east-1)
2. Verify the cert covers the hostname (wildcard `*.underwriting.example.com` or exact match)
3. Re-run helm upgrade with the correct `--set ingress.annotations."alb.ingress.kubernetes.io/certificate-arn"=...`

---

**14. `terraform apply` fails: "Error: creating EKS Node Group: InvalidParameterException: No capacity available"**

Cause: The instance type requested is not available in all availability zones specified.

Fix: Change `instance_types` in the `node_group` block to a different instance family, or
remove one availability zone from `availability_zones` in the `.tfvars` file.

---

**15. Assessment latency consistently >45s**

Diagnosis:
```promql
# Which node is slowest?
topk(1, sum by (node) (rate(underwriting_workflow_node_duration_seconds_sum[5m]))
  / sum by (node) (rate(underwriting_workflow_node_duration_seconds_count[5m])))
```

Common causes and fixes:
- `synthesizer` node slow: OpenAI GPT-4o API latency or rate limiting. Check `underwriting_llm_requests_total{status="rate_limited"}`. Also check quota at platform.openai.com/usage.
- `risk_scorer` slow: External API (MIB, Rx Check, health profile) is slow. Tools run in parallel but the slowest one determines the node duration. Check `underwriting_external_api_call_duration_seconds`.
- `document_retriever` slow: pgvector HNSW index not built or `ef_search` too high. Verify index exists: `\d policy_chunks` in psql.

---

**16. HPA not scaling up under load**

Diagnosis:
```bash
kubectl describe hpa underwriting-api -n underwriting
# Look for: "unable to calculate the number of desired replicas" or metrics server issues
```

Fix: HPA requires the Kubernetes Metrics Server. Verify it is installed:
```bash
kubectl top nodes
kubectl top pods -n underwriting
```

If `kubectl top` fails, install the Metrics Server:
```bash
kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml
```

---

**17. `uv sync --frozen` fails in Docker build**

Cause: `uv.lock` is out of sync with `pyproject.toml`.

Fix: Run `uv lock` locally, commit the updated `uv.lock`, and rebuild:
```bash
cd services/underwriting-api
uv lock
git add uv.lock
git commit -m "update uv.lock"
```

---

**18. LangSmith traces are not appearing**

Diagnosis:
```bash
# Check env vars
docker compose exec underwriting-agent env | grep LANGSMITH
# LANGCHAIN_TRACING_V2 must be "true"
# LANGSMITH_API_KEY must be set (non-empty)
```

Fix: Set `LANGCHAIN_TRACING_V2=true` and `LANGSMITH_API_KEY=ls__...` in `.env`.
LangSmith tracing is disabled by default in local dev (`LANGCHAIN_TRACING_V2=false`).

---

**19. Grafana dashboard shows "No Data"**

Cause: No assessments have been submitted yet, or Prometheus is not scraping the services.

Fix:
1. Submit a few applications (Section 6) to generate metrics
2. Verify Prometheus targets are `UP`: `http://localhost:9090/targets`
3. Check the dashboard time range (top right) — set to "Last 15 minutes"
4. Verify the `underwriting_` metric prefix is being emitted: `curl http://localhost:8000/metrics | grep underwriting_`

---

**20. Pod crashes with `OOMKilled`**

Cause: Memory limit too low for the workload. Default limits: 512Mi for API, 768Mi for agent.

Fix: Increase memory limits in the Helm values overlay file (`helm/values/aws-dev.yaml`):
```yaml
resources:
  limits:
    memory: 1Gi
```

The `underwriting-agent` is more memory-intensive during LLM synthesis (prompt + completion
can be ~8KB of context). The synthesizer uses prompt caching to reduce cost, but not memory.

---

## 20. Production Readiness Checklist

Complete this checklist before any production deployment.

### Infrastructure (Terraform)

- [ ] Replace `REPLACE_WITH_ACCOUNT_ID` in `infra/terraform-aws/environments/prod.tfvars` and `staging.tfvars`
- [ ] Replace `eks_public_access_cidrs` with real VPN/bastion CIDRs (never `0.0.0.0/0` in prod)
- [ ] Verify `single_nat_gateway = false` in `prod.tfvars` (one NAT per AZ for HA)
- [ ] Verify `db_multi_az = true` and `db_deletion_protection = true` in `prod.tfvars`
- [ ] Set `image_tag` in `prod.tfvars` to a pinned git SHA (not `latest`)
- [ ] Create Terraform state S3 bucket with versioning and Object Lock (COMPLIANCE mode, 90 days)
- [ ] Create DynamoDB lock table `terraform-state-locks` in us-east-1

### Cluster add-ons

- [ ] Install `aws-load-balancer-controller` with correct IRSA role ARN before app charts
- [ ] Install `external-secrets-operator` with correct IRSA role ARN before app charts
- [ ] Install `stakater/reloader` for zero-touch secrets rotation
- [ ] Create `ClusterSecretStore` named `aws-secrets-manager` in the cluster (see Section 10)

### Secrets

- [ ] Create all four Secrets Manager entries at `production/underwriting/*` paths
- [ ] Verify `ExternalSecret` resources show `STATUS=SecretSynced` after app chart deploy
- [ ] Verify Reloader annotation on each Deployment: `secret.reloader.stakater.com/reload: "underwriting-*-secrets"`
- [ ] Enable Secrets Manager rotation (30-day Lambda rotation for RDS credentials)

### Networking and security

- [ ] Attach AWS WAF WebACL to ALB with `AWSManagedRulesCommonRuleSet` (known gap — not in Helm charts)
- [ ] Add Kubernetes NetworkPolicy resources to `underwriting` namespace (known gap — not in Helm charts)
- [ ] Verify ALB is `internet-facing` with `HTTPS:443` only (no HTTP listener)
- [ ] Verify ACM certificate is `ISSUED` in `us-east-1` and covers the API hostname

### Application

- [ ] Run database migrations manually after first deploy (no init container in Helm charts — known gap)
- [ ] Ingest at minimum two policy documents (one per line of business) before running evals
- [ ] Verify `/health` returns 200 on all three services
- [ ] Verify `/ready` returns 200 (DB + Redis reachable) on `underwriting-api`

### Evaluation gate

- [ ] Run `python run_evals.py --mode full --subset all --langsmith` against staging
- [ ] Verify all five blocking evaluators pass (exit code 0) before promoting to prod
- [ ] Seed golden dataset (`evals/datasets/golden_cases.json`) with minimum 50 cases
  covering all six life insurance lines of business

### Observability

- [ ] Verify Prometheus targets for all three services show `health: up`
- [ ] Verify Grafana dashboard loads with data after submitting test applications
- [ ] Confirm LangSmith project `prod-underwriting-agent` is receiving traces
- [ ] Set up CloudWatch alarm for SQS DLQ message count > 0 (document ingestion failures)

### CI/CD

- [ ] Configure GitHub OIDC federation for IAM roles: `github-actions-app-deploy`, `github-actions-infra-plan`, `github-actions-infra-apply-dev`, `github-actions-infra-apply-staging`, `github-actions-infra-apply-prod`
- [ ] Set all required GitHub secrets / environment variables (see Section 17)
- [ ] Verify `app-ci.yml` passes on the release branch before tagging
- [ ] Verify `infra-plan-aws.yml` shows no unexpected changes before merging infra PRs
- [ ] Configure GitHub Environment `production` with required reviewers (for `v*` tag deploys)

### Known gaps (must address before go-live)

| Gap | Impact | Fix |
|-----|--------|-----|
| Redis task queue is single-node | SPOF — all in-flight tasks lost on Redis restart | Migrate to SQS (managed, DLQ, at-least-once) |
| No DB migration init container | Manual step required after every deploy | Add init container to `underwriting-api` Helm chart |
| No Kubernetes NetworkPolicy | Pod-to-pod traffic is unrestricted within namespace | Add NetworkPolicy resources to Helm charts |
| No WAF on ALB | Layer 7 attack surface unprotected | Attach AWS managed WAF ruleset to ALB |
| No KEDA `ScaledObject` | Agent scales on CPU, not queue depth | Add KEDA ScaledObject for `underwriting:task_queue` depth |
| `latest` image tag in prod.tfvars | Deployments are not reproducible | Pin to git SHA; remove `latest` before go-live |

---

## 21. Interview Explanations

### "Walk me through how you would deploy this system from scratch."

> "There are three layers, deployed in dependency order. First, infrastructure via Terraform:
> I run `terraform init` with environment-specific backend config pointing to an S3 state bucket,
> then `terraform apply -var-file=environments/dev.tfvars`. That provisions the VPC, three subnet
> tiers — public for ALB, private for EKS nodes, isolated for RDS and Redis — the EKS cluster,
> RDS PostgreSQL with pgvector, ElastiCache Redis, S3 buckets, and all IRSA roles. Takes about
> 20 minutes on first apply.
>
> Second, cluster add-ons via Helm: the AWS Load Balancer Controller and External Secrets Operator
> must be running before the app charts, because the app charts create Ingress and ExternalSecret
> resources that those controllers reconcile. I also create a ClusterSecretStore CRD manually —
> that's a known gap in the current Helm charts.
>
> Third, secrets and application charts: I create the four Secrets Manager entries at
> `{env}/underwriting/*` paths, deploy the three app charts via `helm upgrade --install` with IRSA
> role ARNs and the ACM cert ARN, run database migrations manually with a one-off `kubectl run`
> pod, and ingest the sample policy documents via the document-ingestion API.
>
> Finally, I validate: health checks, one smoke-test assessment end-to-end, and the 25-case CI eval
> subset with real workflow. If all five blocking evaluators pass, the environment is ready."

---

### "Why does the application use Redis instead of SQS for the task queue?"

> "Redis is appropriate for local development and early staging because it requires zero AWS
> infrastructure — it's just a docker-compose service. The task payload schema is identical in
> both environments. When we're ready for production hardening, migrating to SQS is a one-day
> change: swap the `RPUSH`/`BLPOP` calls in the API and agent for `send_message`/`receive_message`,
> keep the same payload schema, and configure a dead-letter queue.
>
> The production trade-off is real: Redis is a single node in our docker-compose stack — if it
> restarts, all in-flight tasks are lost. SQS gives you managed at-least-once delivery, a DLQ for
> failed messages after three attempts, and CloudWatch alarms for DLQ depth. That's why the
> production readiness checklist flags Redis as a known gap. The architecture was designed to make
> that migration low-risk — you're not rewriting business logic, just swapping transport."

---

### "How do secrets get into the running pods without being stored in Git or CI?"

> "The rotation chain has four hops with zero human steps after initial setup. AWS Secrets Manager
> holds the ground truth — database credentials, API keys, Okta config. The External Secrets
> Operator runs in the cluster with an IRSA role that has read-only access to Secrets Manager
> paths scoped to the environment prefix. ESO polls every hour and updates the Kubernetes Secret
> object when it detects a new SecretVersionId.
>
> stakater/Reloader watches Kubernetes Secrets — when a Secret changes, it triggers a rolling
> restart of the annotated Deployments. The new pods start with the new credential from the updated
> Secret. Meanwhile, SQLAlchemy's `pool_recycle=3600` and `pool_pre_ping=True` ensure that any
> connections held by pods that weren't restarted are recycled within an hour.
>
> The only manual step is the initial secret creation in Secrets Manager during environment
> bootstrap. After that, credential rotation is zero-touch. No secrets in `.env` files, no secrets
> in Helm values, no secrets in GitHub Actions environment variables — the CI workflow uses OIDC
> federation to authenticate to AWS, so there are no static access keys anywhere in the system."

---

### "How does the eval harness block a bad deployment from reaching production?"

> "There are two gates. The first is the PR gate: every PR touching agent code runs the eval
> harness in fake mode against the CI subset of 25 cases. The mock runner uses the same prefix
> routing scheme as mock-services — OFAC-, HIGH-, DECLINE-, TABLE-, TOBACCO- — so we're testing all workflow
> paths without needing a real database or LLM. If `recommendation_accuracy` drops below 90% or
> any structural evaluator fails, the PR cannot merge. Exit code 1 fails the GitHub Actions step.
>
> The second gate runs post-deploy to staging: `app-deploy-aws.yml` pushes the images to ECR, runs
> `helm upgrade` with `--wait`, then immediately runs the eval harness in full mode — real
> LangGraph workflow, real pgvector, real OpenAI API (GPT-4o), against the CI subset. If that fails,
> the workflow calls `helm rollback` on all three charts before the deployment has any chance of
> being promoted to prod.
>
> The key insight is that unit tests can't catch AI regressions — a valid code change can
> systematically shift the LLM's output distribution in a way that passes all unit tests but
> changes 15% of recommendations from 'approve' to 'refer'. The eval harness catches that.
> That's why it runs on every PR and every deploy, not just nightly."

---

## 22. Deployment Interview Launch Guide

A self-contained reference for explaining this deployment to a hiring manager or technical
interviewer. Covers the six questions you are most likely to be asked. Use the numbered steps
as a verbal skeleton — they are ordered to demonstrate depth, not just recall.

---

### Local deployment in 5 steps

```
Step 1 — Copy environment config
  cp .env.example .env
  # Fill OPENAI_API_KEY (embeddings + synthesis), LANGSMITH_API_KEY
  # All other values work as-is for local (mock URLs, local DB, etc.)

Step 2 — Start the full stack
  docker compose up -d
  # Boots: postgres (with pgvector), redis, mock-services,
  #        underwriting-api, underwriting-agent, document-ingestion,
  #        prometheus, grafana
  # The migrate service runs alembic upgrade head automatically
  # and exits before the app services start (health-gated depends_on)

Step 3 — Confirm all services are healthy
  docker compose ps                              # all State = running
  curl -s http://localhost:8000/health | jq .    # {"status":"healthy",...}
  curl -s http://localhost:8001/health | jq .
  curl -s http://localhost:8002/health | jq .

Step 4 — Ingest a sample life insurance policy document
  curl -s -X POST http://localhost:8002/ingest \
    -H "Content-Type: application/json" \
    -d '{
      "source_path": "/data/sample_policies/term_life_product_guidelines_2024.txt",
      "document_name": "Term Life Product Guidelines 2024",
      "line_of_business": "term_life",
      "policy_version": "2024-01",
      "effective_date": "2024-01-01",
      "uploaded_by": "local-dev"
    }' | jq .status

Step 5 — Run a smoke assessment and verify the response
  curl -s -X POST http://localhost:8000/v1/applications \
    -H "X-Dev-User: underwriter" \
    -H "Content-Type: application/json" \
    -d '{
      "applicant": {
        "applicant_id": "SMOKE-001", "name": "Jane Smith",
        "nicotine_status": "never", "annual_income": 120000
      },
      "coverage_request": {
        "line_of_business": "term_life", "face_amount": 500000,
        "benefit_period_years": 20, "effective_date": "2024-07-01"
      }
    }' | jq '{recommendation, confidence_score, human_review_required}'
  # Expected: recommendation = "approve", confidence_score ≥ 0.80
```

**Why these five steps:** Config → infrastructure → health → data → business logic. Each step
verifies the layer below it before building on top. Skipping health checks and jumping straight
to step 5 is how you spend 45 minutes debugging a misconfigured env var.

---

### AWS deployment in 5 steps

```
Step 1 — Provision infrastructure with Terraform
  cd infra/terraform-aws
  terraform init \
    -backend-config="bucket=${TF_STATE_BUCKET}" \
    -backend-config="key=staging/underwriting-platform.tfstate" \
    -backend-config="region=us-east-1"
  terraform apply -var-file=environments/staging.tfvars -auto-approve
  # Creates: VPC, EKS cluster, RDS (Multi-AZ), ElastiCache Redis,
  #          S3 buckets, ECR repos, IAM IRSA roles, Secrets Manager paths

Step 2 — Install cluster add-ons (must precede app charts)
  aws eks update-kubeconfig --region us-east-1 --name underwriting-staging
  # AWS Load Balancer Controller (reads IngressClass resources from app charts)
  helm upgrade --install aws-load-balancer-controller \
    eks/aws-load-balancer-controller -n kube-system \
    --set clusterName=underwriting-staging \
    --set serviceAccount.annotations."eks\.amazonaws\.com/role-arn"=${ALB_ROLE_ARN}
  # External Secrets Operator (reconciles ExternalSecret CRDs from app charts)
  helm upgrade --install external-secrets \
    external-secrets/external-secrets -n external-secrets --create-namespace
  # ClusterSecretStore (connects ESO to Secrets Manager for this environment)
  kubectl apply -f helm/bootstrap/cluster-secret-store.yaml

Step 3 — Create secrets in Secrets Manager, deploy app charts
  # Populate the four secret paths: underwriting/db-credentials,
  # underwriting/shared (OpenAI key for embeddings + synthesis, LangSmith key),
  # underwriting/auth (Okta config), underwriting/redis
  # Then deploy all three app charts:
  helm upgrade --install underwriting-api helm/charts/underwriting-api \
    --namespace underwriting --create-namespace \
    --values helm/values/aws-staging.yaml \
    --set image.repository=${ECR_REGISTRY}/underwriting-api \
    --set image.tag=${IMAGE_TAG} \
    --set serviceAccount.iamRoleArn=${API_ROLE_ARN} \
    --set ingress.annotations."alb\.ingress\.kubernetes\.io/certificate-arn"=${ACM_CERT_ARN} \
    --set ingress.hosts[0].host=api.underwriting.staging.example.com \
    --wait --timeout 5m
  # Repeat for underwriting-agent and document-ingestion

Step 4 — Run database migrations and ingest seed data
  # Migrations (runs Alembic inside a one-off pod with RDS network access)
  kubectl run alembic-upgrade --rm -it --restart=Never \
    --image=${ECR_REGISTRY}/underwriting-api:${IMAGE_TAG} \
    --namespace underwriting \
    --env="DATABASE_URL=postgresql+psycopg2://${RDS_CONN_STRING}" \
    -- alembic upgrade head
  # Ingest sample policy documents via document-ingestion API
  # (kubectl cp the files into the pod first — S3-native not yet implemented)
  ALB_URL=$(kubectl get ingress underwriting-api-ingress -n underwriting \
    -o jsonpath='{.status.loadBalancer.ingress[0].hostname}')
  curl -s https://${ALB_URL}/health   # confirm reachable through ALB

Step 5 — Run post-deploy validation
  # 25-case CI eval subset against the live staging cluster
  LANGSMITH_PROJECT=staging-underwriting-evals \
  UNDERWRITING_API_URL=https://${ALB_URL} \
  python evals/run_evals.py --mode full --subset ci --langsmith
  # If all five blocking evaluators pass → tag the commit, trigger prod deploy
  # If any evaluator fails → helm rollback fires automatically (see app-deploy-aws.yml)
```

**Why these five steps:** Infrastructure → add-ons → secrets+app → data → validation. The
ordering is mandatory: ALB Controller and ESO must be running before app charts deploy, because
the app Ingress and ExternalSecret resources need their controllers to reconcile. Deploying app
charts first leaves pods stuck in pending state with no load balancer and no secrets.

---

### ALB → Ingress → Service → Pod explained

```
User request (HTTPS :443)
    │
    ▼
AWS Application Load Balancer
  - Provisioned by AWS Load Balancer Controller watching the Ingress resource
  - TLS terminates here using the ACM certificate set via
    alb.ingress.kubernetes.io/certificate-arn annotation
  - Listener: HTTPS :443 only (HTTP :80 → redirect to 443 via ssl-redirect annotation)
  - Target type: ip  (routes directly to pod IPs, not to node IPs + NodePort)
    │
    ▼
Kubernetes Ingress (ingressClassName: alb)
  - Namespace: underwriting
  - Path rules:
      /v1     → Prefix  → underwriting-api Service :8000
      /health → Exact   → underwriting-api Service :8000
      /ready  → Exact   → underwriting-api Service :8000
  - The ALB Controller reads these rules and programs the ALB target group
    │
    ▼
Kubernetes Service (type: ClusterIP)
  - Name: underwriting-api
  - Port: 8000
  - selector: app=underwriting-api
  - kube-proxy programs iptables rules to load-balance across matching pods
    │
    ▼
Pod (underwriting-api container)
  - Port: 8000 (Uvicorn / FastAPI)
  - IRSA annotation on ServiceAccount → AWS SDK calls use the pod's IAM role
  - Secrets injected as env vars from Kubernetes Secret (synced by ESO from Secrets Manager)
```

**Key design choices and why:**
- **Target type `ip` instead of `instance`:** With `instance` mode, traffic goes ALB → NodePort
  → pod, adding a network hop and requiring NodePort allocation. With `ip` mode, the ALB routes
  directly to pod IPs registered in the target group — lower latency, no NodePort sprawl.
- **TLS termination at ALB:** Pod-to-pod traffic inside the cluster stays HTTP (no mTLS
  overhead). The cluster network is isolated — intra-cluster traffic never leaves the VPC.
  If you need mTLS for compliance, add a service mesh (Istio) without changing the ALB setup.
- **ClusterIP instead of NodePort/LoadBalancer:** The ALB handles all external traffic.
  Internal services talk to each other by ClusterIP DNS (`underwriting-agent.underwriting.svc`).
  No service needs its own load balancer.

---

### How I validate the system after deployment

Validation runs in three layers, each catching a different class of failure:

**Layer 1 — Infrastructure health (catches misconfigured pods and broken secrets)**
```bash
kubectl get pods -n underwriting              # all Running, 0 CrashLoopBackOff
kubectl get ingress -n underwriting           # ADDRESS field populated (ALB provisioned)
kubectl describe externalsecret -n underwriting  # Status: SecretSynced = True
curl -s https://${ALB_HOSTNAME}/health | jq . # {"status":"healthy","db":"ok","redis":"ok"}
curl -s https://${ALB_HOSTNAME}/ready  | jq . # {"status":"ready"}
```

**Layer 2 — Functional smoke test (catches broken agent workflow end-to-end)**
```bash
# Submit an assessment and poll until complete
ASSESSMENT_ID=$(curl -s -X POST https://${ALB_HOSTNAME}/v1/assessments \
  -H "Authorization: Bearer ${JWT_TOKEN}" \
  -d @sample_payloads/standard_auto_approval.json | jq -r .assessment_id)

# Poll for completion (LangGraph workflow takes 10–30 s)
until [[ $(curl -s https://${ALB_HOSTNAME}/v1/assessments/${ASSESSMENT_ID} \
           | jq -r .status) != "processing" ]]; do sleep 3; done

# Verify response shape
curl -s https://${ALB_HOSTNAME}/v1/assessments/${ASSESSMENT_ID} | jq '{
  status, recommendation, confidence_score, human_review_required,
  rules_applied: (.rules_applied | length),
  cited_chunks: (.cited_chunk_ids | length)
}'
# Expected: status=completed, recommendation=approve, confidence_score≥0.80,
#           rules_applied≥3, cited_chunks≥1
```

**Layer 3 — Eval harness (catches AI quality regressions)**
```bash
# 25-case CI subset: all six life insurance lines of business, approve/decline/refer scenarios
LANGSMITH_PROJECT=staging-underwriting-evals \
UNDERWRITING_API_URL=https://${ALB_HOSTNAME} \
python evals/run_evals.py --mode full --subset ci --langsmith

# Blocking thresholds (CI fails if any missed):
#   recommendation_accuracy ≥ 90%
#   faithfulness            ≥ 0.80
#   rule_coverage           = 100%
```

**Why three layers, not one:** Infrastructure health checks confirm the plumbing. The smoke test
confirms the business logic runs end-to-end with real data. The eval harness confirms the AI
quality hasn't regressed — something unit tests and health checks cannot detect. Each layer is
necessary; none is sufficient alone.

---

### How rollback works

There are two rollback mechanisms depending on when the failure is detected.

**Automatic rollback — triggered by the CI/CD pipeline on deploy failure**

`app-deploy-aws.yml` runs the three `helm upgrade --install` steps with `--wait --timeout 5m`.
If any pod fails to reach `Running` state within 5 minutes (bad image, OOMKilled, failed
liveness probe), Helm returns exit code 1, the `deploy` job fails, and the `rollback` job
triggers automatically via:

```yaml
if: failure() && needs.deploy.result == 'failure'
```

The rollback job runs:
```bash
helm rollback underwriting-api       --namespace underwriting
helm rollback underwriting-agent     --namespace underwriting
helm rollback document-ingestion     --namespace underwriting
```

Helm rollback redeploys the previous chart revision — the prior Docker image tag and config.
Rolling restart means pods are replaced one at a time, keeping the previous revision serving
traffic until the rollback completes.

**Manual rollback — for post-deploy failures caught by evals or monitoring**

If the deploy succeeds but the post-deploy eval harness fails (AI quality regression), or if
production monitoring alerts fire after a prod deploy:

```bash
# See the last two Helm revisions
helm history underwriting-api -n underwriting

# Rollback to previous revision
helm rollback underwriting-api 0 -n underwriting    # 0 = previous revision

# If you need to roll back to a specific image tag
helm upgrade underwriting-api helm/charts/underwriting-api \
  --namespace underwriting \
  --values helm/values/aws-staging.yaml \
  --set image.tag=${LAST_KNOWN_GOOD_TAG} \
  --wait
```

**Database rollbacks are separate and always manual:**
```bash
kubectl run alembic-downgrade --rm -it --restart=Never \
  --image=${ECR_REGISTRY}/underwriting-api:${CURRENT_TAG} \
  --namespace underwriting \
  --env="DATABASE_URL=postgresql+psycopg2://${RDS_CONN_STRING}" \
  -- alembic downgrade 0001
```

Schema rollbacks are dangerous in production — only run after confirming the migration is the
cause of failure, and only with a recent RDS snapshot as a fallback (`db_deletion_protection =
true` and daily automated snapshots are enforced in `prod.tfvars`).

---

### Why this deployment design is production-ready

Six properties distinguish this from a demo deployment:

**1. No manual steps in the normal path.**
The full deploy — from a git tag to running pods — is automated in `app-deploy-aws.yml`. ECR push,
Helm upgrade, migration, eval validation, and rollback on failure all run without human
intervention. The only manual steps are initial environment bootstrap (one-time) and emergency
rollback decisions.

**2. Secrets never touch Git, CI variables, or the container image.**
AWS Secrets Manager holds all credentials. GitHub Actions uses OIDC federation — no static
access keys. Inside the cluster, External Secrets Operator syncs secrets into Kubernetes Secret
objects. Pods read env vars from those secrets at startup. The rotation chain (Secrets Manager
→ ESO → stakater/Reloader → rolling restart) is fully automated with zero human steps.

**3. AI quality is enforced as a deploy gate, not monitored after the fact.**
The post-deploy eval harness runs 50 golden cases against the live staging cluster before any
promotion to prod is possible. `recommendation_accuracy < 90%` or `rule_coverage < 100%` fails
the pipeline and triggers rollback. Unit tests cannot detect AI regressions — only running the
full LangGraph workflow against labeled ground truth can.

**4. Every component can fail independently without taking down the system.**
`document_retriever` failure degrades gracefully (empty chunks, forced human review). Non-OFAC
tool failures in `risk_scorer` proceed with partial scores. The `MAX_WORKFLOW_ITERATIONS = 3`
guard prevents infinite retry loops. Failed runs write structured partial results to PostgreSQL
for audit — the underwriter can see what was attempted.

**5. The infrastructure is code, versioned, and reproducible.**
Terraform manages all AWS resources across dev/staging/prod with per-environment `.tfvars` and
per-environment state files. A new environment is `terraform apply -var-file=environments/staging.tfvars`.
There are no click-ops steps. RDS has `deletion_protection = true`, Multi-AZ standby, and daily
snapshots. EKS node groups auto-scale between 3 and 15 instances based on CPU.

**6. The system is observable at every layer.**
Structured JSON logs (every service, every environment) are queryable in Loki by `run_id`,
`application_id`, and `node`. Prometheus scrapes 8 custom metrics with consistent label sets
across all services. LangSmith traces every LangGraph node execution with token counts,
duration, and input/output. Post-deploy: if the human override rate exceeds 20% in a day, the
ML team is paged. The system tells you when it's wrong before your users do.
