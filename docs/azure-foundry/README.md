# Azure AI Foundry Deployment Track

This folder contains the architecture documentation for the **Azure AI Foundry deployment track** of the Life Insurance Underwriting Assistant Platform.

---

## What this track is

These documents describe a deployment variant that uses Azure-native managed services as the runtime:

| Layer | Azure AI Foundry Track (this folder) |
|-------|--------------------------------------|
| Orchestration | Azure AI Foundry Agent Service (threads, runs, tool calling) |
| Policy retrieval | Azure AI Search (native hybrid search, built-in RRF) |
| Relational data | Azure SQL Hyperscale (T-SQL, `MERGE INTO`, `ActiveDirectoryMsi` auth) |
| Workflow state / human review | Cosmos DB (two-account design — Provisioned + Serverless) |
| Evaluation harness | Prompt Flow on Azure ML compute |
| Observability | Azure Monitor Application Insights + Azure ML experiment tracking |

---

## What the base implementation uses

The `services/` directory in this repository contains the **LangGraph-based implementation**, which is the primary implemented track:

| Layer | LangGraph Track (`services/`) |
|-------|-------------------------------|
| Orchestration | LangGraph (9-node typed state workflow) |
| Policy retrieval | PostgreSQL + pgvector (hybrid search with manual RRF fusion) |
| Relational data | PostgreSQL (asyncpg, SQLAlchemy async) |
| Task queue | Redis (RPUSH/BLPOP pattern) |
| Workflow state / human review | PostgreSQL assessments table (DB-write pattern) |
| Observability | LangSmith (agent tracing) + Prometheus / Grafana (metrics) |

---

## Relationship between the two tracks

The Azure AI Foundry track is a **reference architecture** — it shows how this platform would be built using Azure-native equivalents for every layer. The business logic (underwriting workflow, HITL design, evaluation strategy, security model, and data contracts) is the same in both tracks. The runtime, managed services, and infrastructure tooling differ.

Neither track is a demo or toy implementation. Both are designed to hold up under enterprise security review, regulatory audit, and day-2 operations.

---

## Other deployment tracks

| Folder | Contents |
|--------|----------|
| `docs/aws/` | AWS EKS deployment documentation for the LangGraph track (ALB, IRSA, EKS, SQS) |
| `docs/azure/` | Azure AKS deployment documentation for the LangGraph track (AGIC, Workload Identity, AKS) |
| `docs/azure-foundry/` | Azure AI Foundry reference architecture (this folder) |

---

## Documents in this folder

| Document | Contents |
|----------|----------|
| [AZUREFOUNDRY_PLATFORM_BLUEPRINT.md](AZUREFOUNDRY_PLATFORM_BLUEPRINT.md) | Complete platform blueprint: agent workforce, data layer, AI layer, governance, infrastructure, MLOps, reliability |
| [AZUREFOUNDRY_DESIGN.md](AZUREFOUNDRY_DESIGN.md) | Architecture design reference: principles, agent workflow, RAG, evaluation, security, tradeoffs, key technology decisions |
| [AZUREFOUNDRY_INFRASTRUCTURE.md](AZUREFOUNDRY_INFRASTRUCTURE.md) | Infrastructure architecture: networking, identity, AKS, data services, scaling, HA/DR |
| [AZUREFOUNDRY_DEPLOYMENT.md](AZUREFOUNDRY_DEPLOYMENT.md) | Deployment architecture: environments, Helm flow, Argo Rollouts, evaluation gates, rollback, DR |
| [AZUREFOUNDRY_CICD.md](AZUREFOUNDRY_CICD.md) | CI/CD architecture: pipelines, OIDC federation, evaluation gate, security scanning, rollback runbook |
