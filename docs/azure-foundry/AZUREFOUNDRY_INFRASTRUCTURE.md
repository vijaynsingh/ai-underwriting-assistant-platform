# AZUREFOUNDRY_INFRASTRUCTURE.md
## Azure AI Foundry Life Insurance Underwriting Platform — Infrastructure Architecture

> **Audience:** AI Directors, Solutions Architects, Infrastructure Leads
> **Purpose:** Infrastructure design reference for architecture reviews and customer engagements
> **Source of truth:** AZUREFOUNDRY_PLATFORM_BLUEPRINT.md v2.0

---

## 1. Infrastructure Overview

The platform runs on Azure Kubernetes Service in a dedicated VNet with zero-trust networking. All Azure PaaS services are reachable exclusively via private endpoints — no service is accessible over the public internet from within the AKS cluster. Azure Front Door provides global anycast routing, DDoS protection, and WAF enforcement before traffic reaches the regional boundary.

**Core design principles:**
- **No static credentials** — AKS Workload Identity, Managed Identities, and OIDC federation eliminate secrets from application code and CI pipelines
- **Private-by-default networking** — every Azure service uses private endpoints; public internet access is blocked at the NSG and private DNS layers
- **Zone-redundant everything** — AKS nodes, Azure SQL, Redis Premium, and Service Bus Premium all span availability zones 1, 2, 3
- **RPO ≤ 1 hour, RTO ≤ 4 hours** — geo-replication and automated recovery playbook meet the carrier's regulated recovery obligations

---

## 2. Full Traffic Path

```
Internet
    │
    ▼  HTTPS (TLS 1.2+, Front Door managed certificate)
Azure Front Door Premium
    │  WAF Policy: OWASP 3.2, DDoS Protection (L3/L4), bot management, geo-restriction
    │  Global anycast routing → nearest PoP
    │  TLS terminates at PoP; re-encrypts HTTPS to Application Gateway
    │
    ▼  HTTPS (re-encrypted, Front Door → App Gateway certificate)
Azure Application Gateway (WAF_v2 SKU)
    │  WAF: OWASP 3.2 L7 inspection, request-size limits, regional custom rules
    │  SSL offload: HTTP to AKS backend pool (traffic stays within VNet — no plaintext hop)
    │  Managed by AGIC (Application Gateway Ingress Controller) as AKS add-on
    │
    ▼  HTTP (within VNet — aks-nodes subnet 10.0.2.0/24)
Kubernetes Ingress (ingressClassName: azure/application-gateway)
    │  Route: /v1/*   → underwriting-api :8000 (HPA: 2–10 pods)
    │  Route: /app/*  → underwriting-api :8000 (frontend static files: index.html, dashboard.html)
    │  Route: /health → underwriting-api :8000 (AGIC health probe)
    │
    ▼  ClusterIP (in-cluster — not internet-routable)
underwriting-api (FastAPI, port 8000)
    │  JWT validation (Entra ID RS256) on every request
    │  Serves frontend/index.html (reviewer portal) and frontend/dashboard.html (ops dashboard)
    │  GET /v1/applications — reviewer queue
    │  GET /v1/applications/{id}/assessment — assessment detail with citations
    │  POST /v1/applications/{id}/review — reviewer decision submission
    │  GET /v1/stats — DashboardStats for dashboard.html
    │  Publishes task message to Azure Service Bus Premium
    │
    ▼  Service Bus Premium → private endpoint (10.0.4.0/24)
underwriting-agent (Azure AI Foundry Agent Service orchestration runtime)
    │  KEDA scales replicas 2–4 based on Service Bus queue depth
    │  Orchestrates five-bot workflow via Agent Service threads
    │
    ├─▼  Azure OpenAI PTU       (private endpoint 10.0.4.0/24)
    ├─▼  Azure AI Search        (private endpoint 10.0.4.0/24)
    ├─▼  Azure SQL Hyperscale   (private endpoint 10.0.4.0/24)
    ├─▼  Cosmos DB              (private endpoint 10.0.4.0/24)
    ├─▼  Azure Key Vault        (private endpoint 10.0.4.0/24)
    └─▼  Blob Storage           (private endpoint 10.0.4.0/24)
         │
         ▼
    Azure AI Foundry Hub (connections, managed identities, evaluation)
         │
         ▼
    Azure Monitor (Application Insights, Log Analytics, Container Insights)
```

**TLS Chain:**
| Hop | Protocol | Certificate Owner | Notes |
|-----|----------|-------------------|-------|
| Client → Front Door | HTTPS (TLS 1.2+) | Front Door managed cert | Client-visible certificate |
| Front Door → App Gateway | HTTPS re-encrypted | App Gateway imported cert | Azure backbone — encrypted in transit |
| App Gateway → AKS pods | HTTP | N/A | Within VNet; acceptable per AGIC pattern |
| All → Azure PaaS | HTTPS | Azure service certificate | Via private endpoints; DNS resolves to private IP |

---

## 3. Network Architecture

### 3.1 VNet Design

```
VNet: underwriting-vnet
Address space: 10.0.0.0/16
Region: East US (primary), West US (DR standby)

┌─────────────────────────────────────────────────────────────────┐
│ VNet 10.0.0.0/16                                                │
│                                                                  │
│  ┌───────────────────────┐  ┌──────────────────────────────────┐│
│  │ public                │  │ aks-nodes                        ││
│  │ 10.0.1.0/24           │  │ 10.0.2.0/24                      ││
│  │                       │  │                                  ││
│  │ • Application Gateway │  │ • system node pool (D2s_v3 ×2)   ││
│  │ • WAF_v2 SKU          │  │ • application node pool          ││
│  │ • AGIC-managed        │  │   (D4s_v3, 2–6 autoscale)        ││
│  │                       │  │ • Zones 1, 2, 3                  ││
│  └───────────────────────┘  └──────────────────────────────────┘│
│                                                                  │
│  ┌───────────────────────┐  ┌──────────────────────────────────┐│
│  │ data                  │  │ private-endpoints                 ││
│  │ 10.0.3.0/24           │  │ 10.0.4.0/24                      ││
│  │                       │  │                                  ││
│  │ • Reserved — no       │  │ • Azure OpenAI (NIC)             ││
│  │   current workloads   │  │ • Azure AI Search (NIC)          ││
│  │ • No internet route   │  │ • Cosmos DB — both accounts (NIC)││
│  │ • Available for future│  │ • Azure Key Vault (NIC)          ││
│  │   IaaS data tier      │  │ • Service Bus Premium (NIC)      ││
│  │                       │  │ • Blob Storage (NIC)             ││
│  │                       │  │ • ACR Premium (NIC)              ││
│  └───────────────────────┘  └──────────────────────────────────┘│
└─────────────────────────────────────────────────────────────────┘
```

**Important:** Azure SQL Hyperscale and Redis Premium are PaaS services — they do not reside in any subnet. Their network interface cards (NICs) are deployed as private endpoint objects in the `private-endpoints` subnet (10.0.4.0/24), listed above. The `data` subnet (10.0.3.0/24) is reserved for future IaaS-tier data workloads and currently holds no resources. Showing PaaS services in a subnet diagram implies they are IaaS VMs — they are not.

### 3.2 Subnet Roles and NSG Rules

| Subnet | CIDR | Role | Key NSG Rules |
|--------|------|------|---------------|
| `public` | 10.0.1.0/24 | Application Gateway only | Inbound: 443 from Internet; Inbound: 65200-65535 (Gateway Manager); Deny all other inbound |
| `aks-nodes` | 10.0.2.0/24 | AKS node pools | Inbound: from 10.0.1.0/24 (App Gateway backend); Deny direct internet inbound |
| `data` | 10.0.3.0/24 | Reserved — no current workloads | Deny all inbound from Internet; reserved for future IaaS data tier |
| `private-endpoints` | 10.0.4.0/24 | Private endpoint NICs for all Azure PaaS services | Inbound: from 10.0.2.0/24 only; No internet route; hosts NICs for SQL, Redis, OpenAI, AI Search, Cosmos DB, Key Vault, Service Bus, Blob, ACR |

**Internet egress from AKS:** Via NAT Gateway attached to `aks-nodes` subnet. All outbound traffic (package pulls, external API calls in dev/staging) exits through a single static public IP. Production external API calls (MIB, Rx Check) travel NAT Gateway → Internet → API endpoint.

**No internet route for data and private-endpoint subnets:** Route table entries for 0.0.0.0/0 are absent on these subnets. Any attempt to route traffic to a public IP from `data` or `private-endpoints` subnets is dropped by Azure routing.

### 3.3 Private DNS Zones

Each private endpoint registers in its Azure-managed private DNS zone. AKS pods resolve `{service}.privatelink.{region}.azure.com` to the private IP in 10.0.4.0/24 — DNS returns the private address, never the public endpoint.

| Service | Private DNS Zone | Resolves To |
|---------|-----------------|-------------|
| Azure OpenAI | `privatelink.openai.azure.com` | 10.0.4.x |
| Azure AI Search | `privatelink.search.windows.net` | 10.0.4.x |
| Cosmos DB | `privatelink.documents.azure.com` | 10.0.4.x |
| Key Vault | `privatelink.vaultcore.azure.net` | 10.0.4.x |
| Service Bus | `privatelink.servicebus.windows.net` | 10.0.4.x |
| Blob Storage | `privatelink.blob.core.windows.net` | 10.0.4.x |
| ACR | `privatelink.azurecr.io` | 10.0.4.x |
| Azure SQL Hyperscale | `privatelink.database.windows.net` | 10.0.4.x |
| Redis Premium | `privatelink.redis.cache.windows.net` | 10.0.4.x |

---

## 4. Identity Architecture

The platform uses **zero static credentials**. Every service-to-service call is authenticated via managed identity token exchange — no connection strings or API keys appear in application code.

### 4.1 Identity Flow

```mermaid
sequenceDiagram
    participant K8s as K8s ServiceAccount
    participant OIDC as AKS OIDC Issuer
    participant Entra as Entra ID
    participant MI as User-Assigned MI
    participant KV as Key Vault
    participant OAI as Azure OpenAI

    Note over K8s,OAI: Pod startup — credential acquisition
    K8s->>OIDC: Request projected service account token
    OIDC-->>K8s: Signed JWT (audience: api://AzureADTokenExchange)
    K8s->>Entra: Exchange JWT for Azure AD access token (Workload Identity)
    Entra-->>K8s: Access token scoped to User-Assigned MI
    K8s->>KV: GET secret (token in Authorization header)
    KV-->>K8s: Secret value (no API key in code)

    Note over K8s,OAI: Agent workflow — direct MI auth to Azure services
    K8s->>Entra: Request token for Azure OpenAI scope
    Entra-->>K8s: Access token
    K8s->>OAI: POST /chat/completions (Bearer token, not API key)
    OAI-->>K8s: Completion response
```

### 4.2 User-Assigned Managed Identity per Service

Each Kubernetes service has its own Managed Identity with least-privilege RBAC assignments. No identity is shared between services.

| K8s ServiceAccount | Namespace | Managed Identity | Azure RBAC Assignments |
|-------------------|-----------|-----------------|----------------------|
| `underwriting-api` | `underwriting` | `mi-underwriting-api` | Key Vault Secrets User (own prefix); Azure Service Bus Data Sender (`underwriting-task-queue`); Azure Service Bus Data Sender (`human-review-notifications` queue) |
| `underwriting-agent` | `underwriting` | `mi-underwriting-agent` | Key Vault Secrets User; Search Index Data Reader; Cognitive Services OpenAI User; Storage Blob Data Reader (documents bucket); Cosmos DB Built-in Data Contributor (review account + audit account); Azure Service Bus Data Receiver (`underwriting-task-queue`); Azure Service Bus Data Sender (`human-review-notifications` queue) |
| `document-ingestion` | `underwriting` | `mi-document-ingestion` | Key Vault Secrets User; Storage Blob Data Contributor (documents + audit buckets); Search Index Data Contributor; Azure Service Bus Data Receiver (`document-ingestion-queue`) |
| `external-secrets-operator` | `external-secrets` | `mi-eso` | Key Vault Secrets User (scoped to environment prefix: `{env}--*`) |
| `agic` | `kube-system` | `mi-agic` | Application Gateway Contributor (on the App Gateway resource only) |

**Azure SQL access — Managed Identity direct authentication:** `underwriting-agent` authenticates to Azure SQL Hyperscale using `Authentication=ActiveDirectoryMsi` in the aioodbc connection string — no SQL password, no Key Vault secret, no connection string credential. The `mi-underwriting-agent` Managed Identity is granted `db_datareader` and `db_datawriter` database roles directly in Azure SQL at provisioning time. This is the same Managed Identity token exchange pattern used for Key Vault, Azure OpenAI, and AI Search — zero static credentials is fully enforced across every service the agent connects to.

**Federated Identity Credentials:** Each Managed Identity has a Federated Identity Credential that authorizes tokens from the specific AKS OIDC issuer + Kubernetes ServiceAccount combination. Wildcard bindings are not permitted — a compromised pod cannot escalate to another service's identity.

### 4.3 GitHub Actions OIDC

CI/CD pipelines never store Azure credentials as secrets. GitHub Actions uses OIDC Federated Identity Credentials scoped to specific repository environments.

```
GitHub Actions (staging environment)
    │  OIDC token: repo:org/repo:environment:staging
    ▼
Service Principal: github-actions-staging
    │  RBAC: Resource Group Contributor (staging RG)
    │  RBAC: ACR Push (container registry)
    │  RBAC: AKS cluster-admin (staging cluster)
    ▼
Azure Resource Group (staging)

GitHub Actions (production environment)
    │  OIDC token: repo:org/repo:environment:production
    │  Requires: GitHub Environment protection rule (senior engineer approval)
    ▼
Service Principal: github-actions-prod
    │  RBAC: Resource Group Contributor (prod RG)
    │  RBAC: AKS cluster-admin (prod cluster, manual approval gate only)
    ▼
Azure Resource Group (production)
```

---

## 5. Azure AI Foundry Hub / Project Architecture

The Hub/Project model provides the organizational structure for the AI platform. The Hub holds shared infrastructure; Projects provide per-environment isolation.

```
Azure AI Foundry Hub: underwriting-hub
    │  Shared resources available to all Projects:
    │  • Connections (credential-free references to Azure services)
    │  • Compute cluster (for evaluation jobs)
    │  • Container Registry (ACR Premium — geo-replicated)
    │  • Managed Identity (hub-level, for shared resource access)
    │
    ├─ Project: underwriting-dev
    │    │  Azure ML Workspace: underwriting-ml-dev
    │    │  Purpose: Experimentation, prompt engineering, eval development
    │    └─ Connections: Azure OpenAI (dev endpoint), AI Search (dev index)
    │
    ├─ Project: underwriting-staging
    │    │  Azure ML Workspace: underwriting-ml-staging
    │    │  Purpose: Pre-production eval gate (CI gate runs here)
    │    └─ Connections: Azure OpenAI (PTU endpoint), AI Search (staging index)
    │
    └─ Project: underwriting-prod
         │  Azure ML Workspace: underwriting-ml-prod
         │  Purpose: Online monitoring, fine-tuning jobs, production eval sampling
         └─ Connections: Azure OpenAI (PTU endpoint), AI Search (prod index)
```

**Connections — zero-credential service access:**
Connections are named references to Azure services, authenticated via Managed Identity. No API key appears in Prompt Flow DAG code or Agent Service tool definitions. When the underwriting-agent calls Azure OpenAI, it references the connection by name; the platform resolves the token exchange transparently.

| Connection Name | Target Service | Auth Method |
|----------------|---------------|-------------|
| `azure-openai-connection` | Azure OpenAI (PTU deployment) | Managed Identity |
| `azure-search-connection` | Azure AI Search (Standard 2x replica) | Managed Identity |

**Azure SQL and Cosmos DB are not Foundry Connections.** AI Foundry Connections natively support Azure OpenAI, Azure AI Search, Azure Blob Storage, Azure AI Content Safety, and serverless inference endpoints — not Azure SQL or Cosmos DB for NoSQL.

**Azure SQL access — Managed Identity direct:** The `underwriting-agent` authenticates to Azure SQL Hyperscale using `Authentication=ActiveDirectoryMsi` in the aioodbc driver. No SQL password, no Key Vault secret, no connection string credential exists. The `mi-underwriting-agent` Managed Identity is granted `db_datareader` and `db_datawriter` database roles at provisioning. No SQL credential appears in Agent Service tool definitions or Prompt Flow DAG code.

**Cosmos DB access — Workload Identity direct:** The `underwriting-agent` authenticates to Cosmos DB directly via its Workload Identity — the `mi-underwriting-agent` Managed Identity holds `Cosmos DB Built-in Data Contributor` on both accounts. No Foundry Connection, no connection string.

---

## 6. Azure Kubernetes Service Configuration

### 6.1 Cluster Configuration

| Property | Value | Why |
|----------|-------|-----|
| Kubernetes version | 1.30 | Current stable; LTS-eligible |
| OIDC issuer | Enabled | Required for Workload Identity |
| Workload Identity add-on | Enabled | Pod-level Managed Identity binding |
| AGIC add-on | Enabled | Manages Application Gateway from K8s Ingress objects |
| Container Insights | Enabled | Native Azure Monitor integration — no Prometheus agent needed for infra metrics |
| Node OS | Azure Linux | Smaller attack surface vs Ubuntu; Microsoft-maintained security patches |
| Upgrade policy | Automatic patch; manual minor | Patch CVEs automatically; control minor version upgrades with PDB protection |

### 6.2 Node Pools

| Pool | VM SKU | Count | Zones | Role |
|------|--------|-------|-------|------|
| `system` | Standard_D2s_v3 (2 vCPU, 8 GB) | 2 (fixed) | 1, 2, 3 | AKS system pods, AGIC, cert-manager, ESO, stakater/Reloader |
| `application` | Standard_D4s_v3 (4 vCPU, 16 GB) | 2–6 (Cluster Autoscaler) | 1, 2, 3 | underwriting-api, underwriting-agent, document-ingestion, mock-services |

**Pod Disruption Budgets:** `maxUnavailable: 1` on all three application workloads — node drain for upgrades cannot take down more than one replica at a time.

### 6.3 Service-Level Kubernetes Configuration

| Service | Replicas | Scale Trigger | Scale Range | Termination Grace |
|---------|----------|--------------|-------------|-------------------|
| `underwriting-api` | HPA | CPU 70% | 2–10 | 30s |
| `underwriting-agent` | KEDA | Service Bus queue depth (messageCount=5) | 2–4 | 120s |
| `document-ingestion` | KEDA | Service Bus queue depth | 1–3 | 60s |

**`underwriting-agent` termination grace period is 120 seconds** because an in-flight assessment can run up to 90 seconds. The `preStop` hook sends SIGTERM, the pod drains the current task to completion, then exits. Service Bus message lock duration (5 minutes) provides the outer bound — if a pod is killed before completing, Service Bus re-delivers the message after lock expiry.

### 6.4 Installed Cluster Add-ons

| Add-on | Namespace | Role |
|--------|-----------|------|
| AGIC | `kube-system` | Manages Application Gateway from Ingress objects |
| External Secrets Operator | `external-secrets` | Syncs Key Vault secrets to K8s Secrets |
| stakater/Reloader | `kube-system` | Triggers rolling restarts when K8s Secrets change |
| KEDA | `keda` | Service Bus queue-depth-based autoscaling |
| Argo Rollouts | `argo-rollouts` | Blue/green deployment with analysis templates for underwriting-agent |
| Fluent Bit | `kube-system` (DaemonSet) | Ships structured JSON logs to Log Analytics |
| Prometheus Operator | `monitoring` | Scrapes `/metrics` endpoints from all services |
| cert-manager | `cert-manager` | Manages TLS certificates for internal services |

---

## 7. Data and AI Service Configuration

### 7.1 Azure SQL Hyperscale

| Property | Value |
|----------|-------|
| Edition | Hyperscale |
| vCores | 4 |
| Zone redundancy | Enabled (replicas across zones 1, 2, 3) |
| Geo-replication | Active geo-replication → West US secondary |
| Automated backups | Every 5–12 minutes (full/differential/log) |
| Authentication | Managed Identity — `Authentication=ActiveDirectoryMsi` · `aioodbc` async driver · no SQL password · no credential in Key Vault |
| Connection pool | `pool_pre_ping=True`, `pool_recycle=1800` (SQLAlchemy / aioodbc) |
| Upsert pattern | T-SQL `MERGE INTO` — idempotent on Service Bus at-least-once redelivery |
| Network | Private endpoint in 10.0.4.0/24; public network access disabled |

**Why Hyperscale:** Supports read scale-out (multiple named compute replicas for read queries). Zone-redundant replicas provide AZ failure tolerance with automatic failover. Log-based replication to a geo-secondary provides the DR path.

### 7.2 Azure Cache for Redis Premium

| Property | Value |
|----------|-------|
| Tier | Premium |
| Zone redundancy | Enabled |
| Geo-replication | Primary East US; replica West US |
| RDB snapshots | Hourly |
| TLS port | 6380 (TLS-only; non-TLS port disabled) |
| Use in platform | JWKS cache (`underwriting-api`) — JWT public key caching on the API hot path; sub-millisecond read eliminates an Entra ID round trip on every request |
| Network | Private endpoint in 10.0.4.0/24 |

### 7.3 Azure Service Bus Premium

| Property | Value |
|----------|-------|
| Tier | Premium (required for zone redundancy + VNet integration) |
| Zone redundancy | Enabled by default on Premium tier |
| Geo-DR pairing | East US namespace paired with West US namespace |
| Network | Private endpoint in 10.0.4.0/24 |

| Queue | Publisher | Consumer | Lock Duration | Max Delivery |
|-------|-----------|----------|---------------|--------------|
| `underwriting-task-queue` | `underwriting-api` | `underwriting-agent` (KEDA) | 5 minutes | 3 (then DLQ) |
| `document-ingestion-queue` | Event Grid (Blob upload) | `document-ingestion` (KEDA) | 5 minutes | 3 (then DLQ) |

**DLQ alert:** Azure Monitor alert triggers on DLQ depth > 0 at Critical severity. Any dead-lettered message indicates a processing failure requiring investigation.

**Event Grid → Service Bus RBAC:** The `document-ingestion-queue` publisher is an Azure Event Grid system topic (triggered on Blob Storage upload events). The Event Grid system topic uses a System-Assigned Managed Identity that requires `Azure Service Bus Data Sender` on the `document-ingestion-queue` to publish messages. This RBAC assignment is provisioned via Terraform on the Event Grid system topic resource — it is not a K8s workload identity and does not appear in the Section 4.2 table.

### 7.4 Azure AI Search

| Property | Value |
|----------|-------|
| Tier | Standard |
| Replicas | 2 (read HA via query replicas) |
| Partitions | 1 |
| Network | Private endpoint in 10.0.4.0/24; public access disabled |
| Hybrid search | Native: vector (HNSW cosine) + BM25 keyword; built-in server-side RRF |
| Pre-filter | `line_of_business eq '{lob}' and is_active eq true` (applied before ANN) |
| top | 8 chunks returned to synthesis node |

**No manual RRF code:** Azure AI Search applies Reciprocal Rank Fusion internally. A single `search_client.search()` call with both `search_text` and `vector_queries` parameters returns fused results. This eliminates two network round trips and uses the platform's optimized implementation.

### 7.5 Cosmos DB (NoSQL API) — Two-Account Design

Azure AI Foundry Agent Service thread state does not persist across service restarts. For a 24–48 hour human review window, this is not an acceptable durability guarantee. Cosmos DB provides durable external state. However, the human review workflow and the audit event log have incompatible throughput requirements — they cannot share a single account without forcing one into the wrong throughput model. The design uses two separate accounts.

**Why two accounts:** Azure Cosmos DB Serverless tier does not support multi-region write. It is a single-write-region model only. The review queue needs multi-region write for HA during regional failover. The audit event log does not need multi-region write (the authoritative audit record is Blob Storage WORM, which is geo-replicated). Placing both in one account requires either paying for Provisioned throughput on the audit container (expensive for a rarely-read append-only log) or losing multi-region write on the review queue (unacceptable for reviewer HA). Two accounts solves both.

---

**Account A — `underwriting-review` (Human Review Workflow State)**

| Property | Value |
|----------|-------|
| Throughput | Provisioned (required for multi-region write) |
| Multi-region write | Enabled: East US (primary) + West US (secondary) |
| Backup | Continuous backup with 7-day point-in-time restore |
| Container | `human-review-queue` |
| Partition key | `/reviewer_id` — all pending cases for reviewer X is a single-partition read |
| Network | Private endpoint in 10.0.4.0/24 |

**Why Provisioned + multi-region write:** Reviewer dashboards require consistent reads — a reviewer must see their complete case queue immediately without stale data. Multi-region write ensures the review queue remains writable during East US regional events. If a reviewer is mid-decision when East US fails, the West US write replica accepts the decision without data loss.

---

**Account B — `underwriting-audit` (Audit Event Log)**

| Property | Value |
|----------|-------|
| Throughput | Serverless (scales to zero between audit requests) |
| Write region | East US only (single write region is sufficient) |
| Backup | Continuous backup with 7-day point-in-time restore |
| Container | `audit-events` |
| Partition key | `/application_id` — full event stream for one application is a single-partition read |
| Network | Private endpoint in 10.0.4.0/24 |

**Why Serverless + single write region:** Audit events are written in one batch at assessment completion and almost never read (only on compliance requests or spot investigations). Serverless eliminates always-on Provisioned RU cost for a container that is idle most of the time. Single write region is acceptable because the authoritative immutable audit record is Blob Storage WORM (geo-replicated GRS) — Cosmos DB `audit-events` is the queryable Kusto-accessible index, not the system of record.

### 7.6 Azure OpenAI

| Property | Value |
|----------|-------|
| Deployment type | Provisioned Throughput Unit (PTU) |
| Model | GPT-4o (`gpt4o-underwriting` deployment name) |
| Embedding model | `text-embedding-3-small` (1536 dimensions) |
| Network | Private endpoint in 10.0.4.0/24 |
| Content filter | Custom profile — clinical terminology exceptions configured to prevent false-positive blocks on insurance/medical language |
| Auth | Managed Identity (no API key in code; via AI Foundry Connection) |

**PTU vs pay-per-call:** PTU provides consistent throughput under load rather than variable latency depending on Azure OpenAI utilization. For a production regulated workflow with a 45-second p95 latency SLA, throughput predictability is a requirement. Sustained 429s from PTU indicate insufficient PTU allocation — the fix is to scale the PTU deployment, not to open a circuit breaker.

### 7.7 Azure Blob Storage

| Container | Purpose | Access Tier | Retention |
|-----------|---------|-------------|-----------|
| `documents` | Policy document source files | Hot | Lifecycle policy: move to Cool after 90 days |
| `audit-worm` | Immutable assessment audit records | Hot → Archive | WORM: time-based immutability lock, 7-year retention |
| `embeddings-backup` | Backup of all embedded chunks (re-index from failure) | Cool | GRS geo-replication |

**WORM audit records:** Every completed assessment writes a JSON record to `audit-worm` with time-based immutability lock. This record is append-only — it cannot be modified or deleted within the 7-year retention window. Required for NAIC Model Act and state insurance regulatory compliance.

---

## 8. Secrets Management

### 8.1 Key Vault Secret Naming

Key Vault does not support `/` in secret names. The double-dash convention separates component from property.

| Secret Name | Contents |
|-------------|----------|
| `redis--url` | Redis Premium TLS URL (`rediss://host:6380`) |
| `okta--domain` | Entra ID / Okta tenant URL |
| `okta--audience` | JWT audience claim |

**Azure OpenAI: no API key stored.** All Azure OpenAI calls authenticate via Managed Identity through the AI Foundry `azure-openai-underwriting` Connection. No API key exists in Key Vault or in application code. This is the correct implementation of zero static credentials for LLM inference.

**Azure SQL is excluded from Key Vault credential management.** Authentication uses Managed Identity (`Authentication=ActiveDirectoryMsi`) — no SQL password, no connection string, and no database credential is stored in Key Vault. The `mi-underwriting-agent` database role assignment (`db_datareader`, `db_datawriter`) is provisioned via Terraform at cluster creation time and requires no rotation. This is the correct pattern: there is no static credential to rotate.

**Service Bus: no connection string stored.** All Service Bus access uses Workload Identity (Managed Identity RBAC roles — `Azure Service Bus Data Sender` / `Azure Service Bus Data Receiver` per the RBAC table above). No Service Bus connection string exists in Key Vault or in application code. KEDA's `TriggerAuthentication` uses the same Workload Identity mechanism via `authenticationRef`.

**Soft delete + purge protection:** Both enabled, 90-day retention. Prevents accidental secret deletion from causing an outage.

### 8.2 Rotation Chain

```
Step 1: Azure Automation Runbook (timer-triggered, 30-day schedule)
        Generates or retrieves new credential from upstream service
        Writes new secret version to Key Vault
        Maintains prior version during overlap window (configurable)

        Note: Key Vault does not autonomously rotate custom credentials.
        The Automation Runbook is a platform operational component that
        must be built, tested, and monitored as part of platform operations.

Step 2: External Secrets Operator polls Key Vault every 60 seconds
        (Workload Identity auth — no connection string)
        Detects new SecretVersionId → updates Kubernetes Secret object

Step 3: stakater/Reloader watches Kubernetes Secret objects
        Detects Secret update → triggers rolling restart of annotated Deployments
        Annotation required on each Deployment:
            secret.reloader.stakater.com/reload: "underwriting-secrets"

Step 4: New pods start with new credential from updated Kubernetes Secret

Step 5: Connection pool clears stale connections within recycle interval:
        pool_pre_ping=True  — validates connection before use
        pool_recycle=1800   — recycles connections every 30 minutes (Redis and remaining credential-based connections)
```

**Why not restart pods immediately on rotation:** A hard restart on every rotation is disruptive for in-flight assessments. The `pool_recycle=1800` setting means stale connections are recycled within 30 minutes. The Reloader-triggered rolling restart handles the case where a credential is invalidated immediately (forced rotation) — at most one pod restarts at a time, respecting the Pod Disruption Budget.

**Azure SQL is exempt from this rotation chain.** There is no SQL password to rotate. Authentication is via Managed Identity (`Authentication=ActiveDirectoryMsi`) — the token is short-lived and issued by Entra ID on each connection. For Azure SQL Managed Identity authentication, pool recycling primarily forces token refresh before the Entra ID access token expiry window. Database role membership (`db_datareader`, `db_datawriter`) is managed at provisioning time and is not a credential. The rotation Automation Runbook does not touch Azure SQL.

---

## 9. Scaling Architecture

### 9.1 Scaling Behavior by Service

```mermaid
graph LR
    subgraph "underwriting-api (Stateless HTTP)"
        HPA[HPA: CPU 70%]
        API1[Pod 1]
        API2[Pod 2]
        APIN[Pod N ≤ 10]
        HPA --> API1
        HPA --> API2
        HPA --> APIN
    end

    subgraph "underwriting-agent (Queue Consumer)"
        KEDA_SB[KEDA: Service Bus\nmessageCount=5]
        AGT1[Pod 1]
        AGT2[Pod 2]
        AGT4[Pod N ≤ 4]
        KEDA_SB --> AGT1
        KEDA_SB --> AGT2
        KEDA_SB --> AGT4
    end

    subgraph "document-ingestion (Queue Consumer)"
        KEDA_DI[KEDA: Service Bus\ndocument-ingestion-queue]
        DI1[Pod 1]
        DI3[Pod N ≤ 3]
        KEDA_DI --> DI1
        KEDA_DI --> DI3
    end

    SB[Azure Service Bus\nPremium] --> KEDA_SB
    SB --> KEDA_DI
```

### 9.2 KEDA — Why Service Bus Scaler, Not Redis

The KEDA ScaledObject for `underwriting-agent` reads Azure Service Bus queue depth directly:

```yaml
triggers:
  - type: azure-servicebus
    metadata:
      queueName: underwriting-task-queue
      namespace: underwriting-{env}-sb
      messageCount: "5"
    authenticationRef:
      name: keda-servicebus-auth   # Workload Identity — no connection string
```

**The lesson from pre-production load testing:** KEDA was initially configured to read Redis queue depth. The production task queue is Azure Service Bus Premium. Under load testing, the Service Bus backlog accumulated while KEDA showed zero queue depth and never triggered a scale-out event. The autoscaler was reading the wrong authoritative system. The fix was straightforward — swap the KEDA trigger type to `azure-servicebus` — but it established the discipline that scaling signals must read the authoritative system, not a derivative cache. We added queue depth alignment as a checklist item in the pre-production validation runbook.

### 9.3 Argo Rollouts — Blue/Green with Analysis for underwriting-agent

Standard `helm upgrade` performs rolling update (sequential pod replacement) with no automated quality gate. The `underwriting-agent` uses Argo Rollouts to add analysis-gated rollout behavior with automatic rollback.

**The key distinction for a queue consumer:** `underwriting-agent` does not receive HTTP traffic — it receives Service Bus messages. Argo Rollouts does not provide HTTP traffic percentage splitting for this workload. The correct framing is **blue/green deployment behavior with automated analysis**: old pods drain their in-flight assessments while new pods begin consuming messages from the same Service Bus queue. Argo analysis templates monitor error rate and p95 latency during the transition and trigger automatic rollback if thresholds are breached. The value is automated quality gate enforcement on a real production workload before the old version is fully retired — not traffic percentage control.

```
Step 1: New pods deployed — begin consuming messages from Service Bus queue
        (setWeight controls pod count ratio, not HTTP traffic percentage)
Step 2: Pause 10 minutes — analysis template checks:
        Application Insights error rate + p95 latency
Step 3: Increase new pod ratio (old pods continue draining in-flight tasks)
Step 4: Pause 10 minutes — same analysis
Step 5: Old pods fully drained and terminated; cutover complete

Auto-rollback: error rate > 1% OR latency p95 > 45s during any analysis window
Manual rollback: kubectl argo rollouts undo underwriting-agent
```

**Argo Rollouts applies only to `underwriting-agent`.** The API service (`underwriting-api`) and ingestion service (`document-ingestion`) use standard Kubernetes rolling updates — they are stateless services where a standard rolling update is safe and operationally simpler. Argo Rollouts adds value for the agent precisely because an assessment in flight during a deployment should complete on the version it started on, and automated rollback on quality regression is required for a regulated workflow.

---

## 10. High Availability Design

Every component is zone-redundant within the East US primary region. A single availability zone failure does not impact platform availability.

| Component | HA Design | Failure Tolerance |
|-----------|-----------|-------------------|
| AKS nodes | All node pools span zones 1, 2, 3 | One zone failure: remaining pods rescheduled in healthy zones |
| Azure SQL Hyperscale | Zone-redundant replicas; automatic failover | One zone failure: automatic promotion of zone-redundant replica |
| Azure Cache for Redis Premium | Zone-redundant replicas; primary East US, geo-replica West US | AZ failure: replica promotion; regional failure: geo-replica |
| Azure Service Bus Premium | Zone-redundant by default on Premium tier | One zone failure: no message delivery interruption |
| Azure AI Search | 2 replicas (Standard tier) | One replica failure: queries served by remaining replica |
| Azure OpenAI | Regional endpoint + PTU | PTU provides consistent throughput; Front Door reroutes on regional failure |
| Azure Front Door | Globally distributed PoPs; automatic failover | Origin unhealthy: Front Door reroutes to next healthy backend |
| Cosmos DB — Account A (review) | Provisioned, multi-region write (East US + West US) | Regional failure: West US continues accepting review writes with near-zero lag |
| Cosmos DB — Account B (audit) | Serverless, single write region (East US) | East US only; audit events may be delayed during East US failure — authoritative record is Blob WORM (geo-replicated) |
| Application Gateway | Deployed with zone-redundant SKU | One zone failure: App Gateway continues processing |

**Pod Disruption Budgets:** `maxUnavailable: 1` on all three application workloads. Node drain for upgrades or AZ evacuation cannot take down more than one replica simultaneously.

---

## 11. Disaster Recovery

### 11.1 Recovery Objectives

| Objective | Target | Mechanism |
|-----------|--------|-----------|
| RPO (Recovery Point Objective) | ≤ 1 hour | Azure SQL backups every 5–12 min; Redis geo-replication lag < 1 min; Cosmos DB continuous backup; Blob GRS geo-replication |
| RTO (Recovery Time Objective) | ≤ 4 hours | Terraform provisioning of West US AKS cluster + Helm deployment + AI Search re-index |

### 11.2 DR Scenario — East US Regional Failure

```
T+0:00 — East US region failure detected
    │
    ▼
Step 1 (T+0–15 min): Front Door health probe detects East US Application
                     Gateway unhealthy. Traffic rerouted to West US secondary
                     via Front Door backend pool priority configuration.
                     underwriting-api returns 503 + Retry-After header to clients.

Step 2 (T+15–60 min): Three parallel actions:

  2a. Azure SQL geo-replication: West US read replica promoted to primary
      (az sql db replica set-primary). Data lag from East US: < 5 min (within RPO).

  2b. West US Key Vault: A second Key Vault (`underwriting-keyvault-dr`) in West US
      is pre-provisioned during initial deployment and maintained as part of DR readiness.
      Secret replication approach: the Key Vault rotation Automation Runbook writes to
      BOTH the East US and West US Key Vaults on every rotation. Azure SQL requires no
      credential update during failover — Managed Identity authentication
      (Authentication=ActiveDirectoryMsi) is credential-free; after the West US replica
      is promoted to primary, the agent connects to the West US server endpoint, which is
      stored as a non-sensitive ConfigMap value (not a Key Vault secret) and updated by
      the DR runbook. ESO in the West US cluster reads from this West US Key Vault
      (configured at deploy time via West US tfvars) — no manual secret migration needed.

  2c. Redis promotion: The West US Redis Premium replica is read-only during normal
      operations (geo-replication secondary). Promotion requires explicitly unlinking
      the geo-replication relationship:
        az redis geo-replication unlink \
          --name underwriting-redis-westus \
          --resource-group underwriting-dr-rg
      This makes the West US instance a standalone primary. The DR runbook then updates
      `redis--url` in the West US Key Vault to the West US Redis endpoint. ESO propagates
      the new URL to pods via rolling restart (stakater/Reloader).

Step 3 (T+60–120 min): AKS cluster in West US provisioned via Terraform
                       (infra-apply-azure.yml with West US tfvars).
                       Helm charts deployed from ACR Premium (geo-replicated
                       — West US ACR replica already contains all images).
                       Argo Rollouts controller installed; rollouts applied.

Step 4 (T+120–240 min): Azure AI Search index rebuilt in West US.
                        document-ingestion processes all active policy documents
                        via Service Bus Premium geo-DR failover namespace.
                        Validation: Prompt Flow golden dataset eval run against
                        West US stack. Must pass accuracy ≥ 90% before Step 5.

Step 5 (T+240 min): Front Door backend pool updated to West US Application
                    Gateway. Traffic fully restored. Monitoring switches to
                    West US Application Insights workspace.
```

### 11.3 What Is and Is Not Lost in a Regional Failure

**Not lost (within RPO):**
- All submitted application records (Azure SQL geo-replication, lag < 5 minutes)
- All policy documents (Blob Storage GRS geo-replication)
- All audit records (WORM Blob Storage GRS)
- Human review queue and reviewer decisions (Cosmos DB multi-region write, near-zero lag)
- Completed assessments and audit trail

**Potentially lost (within RPO window):**
- Assessments submitted in the 5 minutes before failover not yet committed to Azure SQL
- In-flight agent workflow runs at the moment of failure (Service Bus re-delivers the message after lock expiry — 5 minutes; `MERGE INTO` in output_formatter is idempotent on redelivery)

**Key guarantee:** Service Bus at-least-once delivery combined with idempotent `MERGE INTO` writes means no assessment is permanently lost — it may be delayed and reprocessed, but the final record is correct.

---

## 12. Application Fallback Mechanisms

| Failure | Fallback Behavior | Human Review Forced |
|---------|------------------|---------------------|
| Azure OpenAI unavailable (5xx/timeout after 1 retry) | Rule-based fallback synthesizer — deterministic output from risk score + rules results | Yes — always |
| Azure AI Search unavailable (after 2 retries) | `retrieval_degraded = True` in state; workflow continues with empty chunks | Yes — always |
| Azure SQL write failure (after 2 retries) | Service Bus lock expires; message redelivered; `MERGE INTO` handles idempotently | N/A — no record written |
| Service Bus unreachable | API returns 503 + Retry-After; client retries | N/A — task not queued |
| MIB / Rx Check / Health Profile unavailable | Partial risk score; flagged in narrative | Yes — if ≥ 2 tools unavailable |
| OFAC unavailable | Terminal — no fallback. Sanctions screening is a regulatory requirement. No degraded mode. | N/A — workflow rejected |
| PTU capacity exceeded (sustained 429s) | Backpressure on latency signal (p95 > 10s); yield + retry; fallback synthesizer on max retries | Yes — on fallback path |

---

## 13. Observability Stack

### 13.1 Observability Architecture

```
Application pods
    │  Structured JSON logs (every line, every service)
    ▼
Fluent Bit DaemonSet (K8s)
    │
    ├─▶ Azure Log Analytics Workspace
    │       Kusto queries by application_id, trace_id, service, node
    │
    └─▶ Application Insights (within Azure Monitor)
            HTTP request traces, dependency calls (OpenAI, SQL, Search),
            Agent Service run spans, exception traces

Application pods
    │  Prometheus metrics (/metrics, scrape interval 15s)
    ▼
Prometheus Operator (in-cluster)
    │  Metrics prefix: underwriting_
    ▼
Grafana (in-cluster dashboards)
    +
Azure Monitor (Container Insights — AKS node/pod metrics)
    │
    ▼
Alert Rules (Azure Monitor):
    • AKS node CPU > 80% sustained 5m: Warning
    • AKS node memory > 85%: Warning
    • Azure SQL storage > 80%: Critical
    • Service Bus DLQ depth > 0: Critical
    • Redis memory > 75%: Warning
```

### 13.2 Trace ID Propagation

`trace_id` is generated at the Azure Front Door entry point in W3C `traceparent` format and propagated through every service boundary:

```
Front Door → X-Trace-ID header → underwriting-api
    │
    ▼ Service Bus message payload (trace_id field)
    │
    ▼ underwriting-agent → every log line → Application Insights span
    │
    ▼ Every external API call (MIB, Rx Check, OFAC) carries trace_id
```

A single `trace_id` value reconstructs the complete request path across Front Door, API, Service Bus, agent worker, and all downstream services in Application Insights.

### 13.3 Prometheus Metrics (underwriting_ prefix)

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

---

## 14. Security Boundaries

### 14.1 Defense in Depth

```
Layer 1 — Edge (Azure Front Door)
    DDoS Protection (L3/L4), WAF OWASP 3.2, bot management, geo-restriction
    TLS termination from client

Layer 2 — Regional perimeter (Application Gateway WAF_v2)
    L7 WAF: request-size limits, regional custom rules
    SSL offload — traffic enters VNet unencrypted but never leaves VNet

Layer 3 — Network (VNet NSGs)
    Subnet isolation: public / aks-nodes / data / private-endpoints
    No internet route on data and private-endpoint subnets
    NAT Gateway as single internet egress point from AKS

Layer 4 — Service (Kubernetes RBAC + Pod Identity)
    RBAC: role-based access to K8s API; each service has own ServiceAccount
    Workload Identity: pod-level Managed Identity, no shared service accounts
    No static credentials in pods — all secrets via ESO from Key Vault

Layer 5 — Data (Azure RBAC on services)
    Least-privilege RBAC assignments per Managed Identity
    Private endpoints: services not reachable from internet
    Azure SQL: Managed Identity auth (Authentication=ActiveDirectoryMsi); TDE encryption at rest; TLS in transit; no SQL password anywhere in the platform
    Blob WORM: immutable audit trail, 7-year retention

Layer 6 — Application (JWT auth, PII masking, content filtering)
    JWT validation (Entra ID RS256) on every API request
    PII masked before trace export (SSN, DOB, address redacted at span boundary)
    Azure OpenAI content filter (custom profile for clinical terminology)
```

### 14.2 Known Security Gap — Kubernetes NetworkPolicy Not Yet Implemented

**Current state:** Pods in the `underwriting` namespace can reach each other unrestricted via ClusterIP. No Kubernetes NetworkPolicy objects are deployed.

**Blast radius of a compromised pod:** A compromised `underwriting-api` pod has its Managed Identity token (`mi-underwriting-api`). That identity has `Key Vault Secrets User` on Key Vault — it can read all secrets. It does NOT have direct Azure OpenAI or AI Search permissions (those are scoped to `mi-underwriting-agent`). However, without NetworkPolicy, the compromised pod could reach the `underwriting-agent` Service over ClusterIP and call internal endpoints directly. A compromised `underwriting-agent` pod has `Cognitive Services OpenAI User` and `Search Index Data Reader` — it could exfiltrate retrieved policy chunks or make unauthorized synthesis calls using the platform's Azure OpenAI PTU allocation.

**Planned fix (next sprint):** Add Kubernetes NetworkPolicy restricting inter-pod communication to only the specific paths actually required:
- `underwriting-api` → `underwriting-agent`: allowed (health check only; task delivery is via Service Bus, not direct call)
- `underwriting-agent` → private endpoints subnet: allowed
- All other cross-pod communication in `underwriting` namespace: denied

NetworkPolicy enforcement requires the AKS CNI to support it. Azure CNI (used in this cluster) supports NetworkPolicy with the `azure` or `calico` policy engine. The Terraform `aks` module must include `network_policy = "azure"` in the cluster configuration.

**Why not in v1:** NetworkPolicy rules require complete mapping of all inter-service communication paths. Adding partial NetworkPolicy (missing one path) causes silent communication failures that are hard to diagnose under load. A complete mapping was deferred to ensure operational correctness rather than ship incomplete policy.

---

### 14.3 PII Handling Boundaries

| Boundary | PII Handling |
|----------|-------------|
| Before Application Insights / Azure ML trace export | Custom callback redacts `applicant.ssn`, `applicant.dob`, `applicant.address` before any span leaves the process |
| Before analytics export | Format-preserving encryption (Key Vault-backed) tokenizes PII; tokens preserve statistical properties without raw values |
| In structured logs | Logs contain `application_id` UUID only — never name, SSN, or DOB |

---

---

## 15. Terraform Module Structure

```
infra/terraform-azure/
├── main.tf              # Root: composes modules, passes outputs as inputs
├── backend.tf           # Azure Storage Account state per environment
├── variables.tf
└── modules/
    ├── network/         # VNet, 4 subnets, NSGs, NAT Gateway
    ├── aks/             # AKS cluster, node pools, OIDC issuer, AGIC, Container Insights, Argo Rollouts
    ├── security/        # User-Assigned MIs, Federated Identity Credentials per ServiceAccount
    ├── data/            # Azure SQL Hyperscale, Redis Premium, Blob Storage, ACR Premium, Service Bus Premium
    └── ai/              # Azure AI Search, private endpoints for OpenAI + AI Search + Cosmos DB
```

**Per-environment Terraform state in Azure Storage Account containers — not Terraform workspaces.**
Separate containers enforce per-environment RBAC: the prod-apply Service Principal holds `Storage Blob Data Contributor` only on the `prod` container. The staging Service Principal cannot read or modify the production state file.

---

## 16. Infrastructure Architecture: Key Design Decisions

### Network Design

The VNet is 10.0.0.0/16 divided into four subnets with distinct roles. The public subnet holds the Application Gateway — the only resource reachable from the internet via Front Door. The aks-nodes subnet holds all Kubernetes workloads. The data subnet (10.0.3.0/24) is reserved for future IaaS data workloads and currently holds no resources — Azure SQL, Redis, and every other data service in this architecture are PaaS services, not subnet tenants. The private-endpoints subnet (10.0.4.0/24) holds the private endpoint NICs for every Azure PaaS service — SQL, Redis, OpenAI, AI Search, Cosmos DB, Key Vault, Service Bus. When a pod calls Azure OpenAI, DNS resolves the endpoint to a private IP in 10.0.4.0/24. That call never leaves the VNet.

The result is zero public endpoints for any data or AI service — the internet-facing boundary is exclusively the Application Gateway in the public subnet, behind Azure Front Door.

### Identity Architecture

Every pod has its own User-Assigned Managed Identity with least-privilege RBAC. The binding happens through AKS Workload Identity: the Kubernetes ServiceAccount is federated to the Managed Identity via the OIDC issuer. When the pod starts, it receives a projected service account token, exchanges it for an Azure AD access token scoped to that specific MI, and uses that token to authenticate to Key Vault, Azure OpenAI, AI Search, and Azure SQL directly — `Authentication=ActiveDirectoryMsi` means no SQL password exists anywhere in the platform. No API keys in code. GitHub Actions follows the same pattern — OIDC Federated Identity Credentials scoped to specific environments, no stored secrets.

### Availability Zone Failure Tolerance

The platform is designed so that a single availability zone failure produces nothing user-visible. AKS node pools span all three availability zones — surviving pods continue serving traffic. Azure SQL Hyperscale has zone-redundant replicas with automatic failover. Service Bus Premium is zone-redundant on Premium tier by default.

The one component to monitor under zone pressure is the AI Search Standard tier: two replicas distributed across availability zones means a zone loss could reduce query capacity to one active replica. Query latency may increase but availability holds. Two replicas cannot simultaneously cover all three availability zones — three replicas are the minimum for full zone coverage. The current configuration (Standard, 2 replicas) is the appropriate starting point; scaling to 3 replicas is the established path if zone-distribution pressure warrants it.

### Regional Disaster Recovery: RTO Analysis

Full platform recovery from an East US regional failure targets four hours. Front Door reroutes automatically within 15 minutes when the Application Gateway health probe fails — clients receive a 503 with a Retry-After header during that window. Azure SQL geo-replication promotes the West US replica within an hour. The majority of the RTO is provisioning the West US AKS cluster via Terraform and rebuilding the AI Search index from Blob Storage. The index rebuild is the longest step — it re-processes all active policy documents through the ingestion pipeline. All other components — ACR, Cosmos DB, Service Bus, Blob Storage — are geo-replicated and available in West US before cluster provisioning begins.

---

> **Architecture review history:** For the full record of corrections applied across v1.0 → v1.3 of this document, see [docs/architecture/ARCHITECTURE_REVIEW_HISTORY.md](../architecture/ARCHITECTURE_REVIEW_HISTORY.md).

---

*End of AZUREFOUNDRY_INFRASTRUCTURE.md*

---

> **Document status:** v1.3 — Final presentation readiness corrections applied
> **Platform:** Azure AI Foundry Life Insurance Underwriting Assistant
> **Classification:** Enterprise Architecture / Infrastructure Reference
