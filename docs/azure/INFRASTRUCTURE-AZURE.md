# INFRASTRUCTURE-AZURE.md — Life Insurance Underwriter Assistant Platform

> Azure deployment track. All components mirror the AWS track (`INFRASTRUCTURE-AWS.md`) at the
> application layer — same Docker images, same Helm charts, same API contracts.
> Only the cloud infrastructure layer changes.
> Sources: `infra/terraform-azure/`, `helm/values/azure-*.yaml`, `.github/workflows/infra-*-azure.yml`.

---

## 1. Azure vs AWS Service Mapping

| AWS Service | Azure Equivalent | Notes |
|---|---|---|
| EKS | AKS (Azure Kubernetes Service) | Managed Kubernetes control plane |
| RDS PostgreSQL + pgvector | Azure Database for PostgreSQL Flexible Server | pgvector extension supported natively |
| ElastiCache Redis | Azure Cache for Redis | Standard/Premium tier; same Redis protocol |
| S3 | Azure Blob Storage | Object storage; same ingestion pipeline logic |
| ECR | Azure Container Registry (ACR) | Private container registry |
| Secrets Manager | Azure Key Vault | Secrets + encryption keys in one service |
| IAM Roles for Service Accounts (IRSA) | AKS Workload Identity | Azure AD Federated Identity Credential |
| ALB + AWS Load Balancer Controller | Application Gateway Ingress Controller (AGIC) | Or NGINX Ingress for simpler setups |
| ACM (TLS certificates) | cert-manager + Let's Encrypt | Or Azure App Service Managed Certificates |
| Route53 | Azure DNS | |
| SQS | Azure Service Bus (Standard tier) | At-least-once delivery, DLQ, visibility timeout |
| CloudWatch | Azure Monitor + Log Analytics Workspace | Metrics, logs, alerting |
| KMS | Azure Key Vault (also handles key management) | Single service for secrets and keys |
| S3 + DynamoDB (Terraform state) | Azure Storage Account (blob + lease locking) | Blob versioning + soft-delete for state safety |
| GitHub Actions OIDC → AWS | GitHub Actions OIDC → Azure (Federated Identity) | No static credentials; same OIDC pattern |

Everything else is identical across both tracks:
- Application code (FastAPI, LangGraph, Python services)
- Docker images (built once in `app-ci.yml`, tagged and pushed to ACR or ECR)
- Helm chart templates (only `values/azure-*.yaml` differ from `values/aws-*.yaml`)
- OpenAI API (embeddings + LLM synthesis)
- LangSmith (observability — cloud service, not cloud-specific)
- Prometheus + Grafana (in-cluster, same manifests)

---

## 2. Azure Architecture Overview

```
┌─────────────────────────────────────────────────────────────┐
│                     Azure Subscription                      │
│                                                             │
│  ┌──────────────────────────────────────────────────────┐   │
│  │                  Resource Group                       │   │
│  │  underwriting-{env}-rg                               │   │
│  │                                                      │   │
│  │  ┌─────────────────────────────────────────────┐    │   │
│  │  │          Virtual Network (VNet)              │    │   │
│  │  │          10.0.0.0/16                        │    │   │
│  │  │                                             │    │   │
│  │  │  ┌──────────────┐  ┌──────────────────┐   │    │   │
│  │  │  │Public Subnet │  │ System Node Pool  │   │    │   │
│  │  │  │10.0.1.0/24  │  │ (Standard_D2s_v3)│   │    │   │
│  │  │  │             │  │                  │   │    │   │
│  │  │  │App Gateway  │  │ App Node Pool    │   │    │   │
│  │  │  │(Ingress)    │  │ (Standard_D4s_v3)│   │    │   │
│  │  │  └──────────────┘  └──────────────────┘   │    │   │
│  │  │                                             │    │   │
│  │  │  ┌──────────────────────────────────────┐  │    │   │
│  │  │  │         Private Subnet               │  │    │   │
│  │  │  │         10.0.2.0/24                  │  │    │   │
│  │  │  │                                      │  │    │   │
│  │  │  │  PostgreSQL Flexible Server          │  │    │   │
│  │  │  │  Azure Cache for Redis               │  │    │   │
│  │  │  └──────────────────────────────────────┘  │    │   │
│  │  └─────────────────────────────────────────────┘    │   │
│  │                                                      │   │
│  │  Azure Container Registry (ACR)                      │   │
│  │  Azure Blob Storage (documents + audit)              │   │
│  │  Azure Key Vault (secrets + keys)                    │   │
│  │  Azure Service Bus (task queue)                      │   │
│  │  Azure Monitor + Log Analytics                       │   │
│  └──────────────────────────────────────────────────────┘   │
└─────────────────────────────────────────────────────────────┘
```

**Traffic path:**

```
User → Azure Application Gateway (public IP, TLS termination)
     → AKS Ingress (AGIC)
     → underwriting-api Service (ClusterIP)
     → underwriting-api Pod (port 8000)
```

---

## 3. AKS Cluster Design

### Node Pools

| Pool | VM Size | Count | Purpose |
|---|---|---|---|
| `system` | Standard_D2s_v3 | 2 (min) | AKS system pods, AGIC, cert-manager, External Secrets |
| `application` | Standard_D4s_v3 | 2–6 (autoscale) | underwriting-api, underwriting-agent, document-ingestion |

**Why two node pools:** System add-ons (AGIC, cert-manager, External Secrets Operator) run on the
system pool, isolating them from application scaling events. The application pool autoscales
independently without affecting system stability.

**Why Standard_D4s_v3 for application nodes:** 4 vCPU / 16 GB RAM — matches the m6i.2xlarge
used in the AWS track. The LangGraph agent worker holds a database connection pool and
in-memory workflow state; 4 vCPU handles concurrent assessments without resource contention.

### Cluster Add-ons

| Add-on | Purpose |
|---|---|
| Application Gateway Ingress Controller (AGIC) | Provisions Azure Application Gateway from Kubernetes Ingress resources |
| External Secrets Operator | Syncs Azure Key Vault secrets into Kubernetes Secret objects |
| cert-manager | Issues and renews TLS certificates via Let's Encrypt |
| stakater/Reloader | Triggers rolling pod restarts when Kubernetes Secrets are updated (credential rotation) |
| Prometheus Operator | Deploys Prometheus + Grafana; scrapes `/metrics` endpoints |
| Azure Monitor (Container Insights) | Ships AKS node and container metrics to Azure Monitor |

### AKS Workload Identity (replaces IRSA)

AKS Workload Identity is the Azure equivalent of AWS IRSA — pods receive short-lived Azure AD
tokens for their assigned managed identity, without static credentials in the container.

**How it works:**
1. An Azure User-Assigned Managed Identity is created per service
2. A Federated Identity Credential links the Managed Identity to a specific Kubernetes
   ServiceAccount (namespace + name)
3. Pods annotated with `azure.workload.identity/client-id` receive OIDC tokens automatically
4. The token is exchanged for an Azure AD access token scoped to the Managed Identity's
   permissions (Key Vault, Blob Storage, Service Bus)

**Why not System-Assigned Managed Identity:** System-assigned identities are scoped to the AKS
node, not the pod. A compromised pod on a node could assume permissions of every other pod on
that node. User-Assigned + Workload Identity provides pod-level least privilege — the same
security model as IRSA.

### Identity Matrix

| K8s ServiceAccount | Namespace | Managed Identity Permissions |
|---|---|---|
| `underwriting-api` | `underwriting` | Key Vault: `secrets/get` (own prefix) |
| `underwriting-agent` | `underwriting` | Key Vault: `secrets/get`; Blob Storage: `read` (documents container) |
| `document-ingestion` | `underwriting` | Key Vault: `secrets/get`; Blob Storage: `read+write` (documents + audit) |
| `external-secrets-operator` | `external-secrets` | Key Vault: `secrets/get + list` (environment prefix) |
| `agic` | `kube-system` | Application Gateway Contributor role (scoped to gateway resource) |

---

## 4. Networking

### VNet Layout

| Subnet | CIDR | Contents |
|---|---|---|
| `public` | 10.0.1.0/24 | Azure Application Gateway (requires public subnet) |
| `aks-nodes` | 10.0.2.0/24 | AKS node VMs (private) |
| `data` | 10.0.3.0/24 | PostgreSQL Flexible Server, Redis (no internet route) |
| `service-endpoints` | — | VNet Service Endpoints for Blob Storage, Key Vault, ACR |

**Why VNet Service Endpoints for storage/Key Vault:** Service Endpoints allow AKS pods to reach
Azure Blob Storage, Key Vault, and ACR over the Azure backbone network rather than the public
internet — lower latency, no NAT Gateway required for these specific endpoints.

**NAT Gateway:** A single NAT Gateway on the `aks-nodes` subnet handles outbound internet traffic
(OpenAI API, LangSmith, Okta JWKS). This is functionally identical to the AWS NAT Gateway.

### Network Security Groups (NSGs)

| Rule | Direction | Source | Destination | Purpose |
|---|---|---|---|---|
| Allow HTTPS inbound | Inbound | Internet | Application Gateway | External API traffic |
| Allow App Gateway → AKS | Inbound | AppGW subnet | AKS nodes (65200-65535) | Required for AGIC health probes |
| Allow AKS → data subnet | Outbound | AKS nodes | Data subnet | PostgreSQL + Redis access |
| Deny all inbound to data | Inbound | Any | Data subnet | Blocks direct external access |

---

## 5. Data Layer

### Azure Database for PostgreSQL Flexible Server

**Why Flexible Server over Single Server:** Single Server is deprecated (end of life March 2025).
Flexible Server supports pgvector natively, high availability with standby in a different
availability zone, and point-in-time restore up to 35 days — equivalent to RDS Multi-AZ.

**Configuration:**
```
SKU:              Standard_D4s_v3 (4 vCPU, 16 GB RAM)
Storage:          256 GB (P15 — auto-grow enabled)
Backup retention: 35 days (point-in-time restore)
HA:               Zone-redundant standby (staging + prod)
Version:          PostgreSQL 16
Extensions:       pgvector, uuid-ossp
Private access:   VNet integration via data subnet (no public endpoint)
```

**pgvector:** Same schema as the AWS track. Azure PostgreSQL Flexible Server supports the
`pgvector` extension out of the box from version 15+. HNSW index creation syntax is identical.

**Why not Azure Cosmos DB for PostgreSQL (Citus):** Citus adds horizontal sharding, which
introduces query routing complexity for the HNSW index. At our corpus size (~200K chunks),
a single Flexible Server node is sufficient. Revisit Citus if chunk count exceeds 10M.

### Azure Cache for Redis

```
SKU:    Standard C2 (6 GB) — dev/staging
        Premium P1 (6 GB, geo-replication) — prod
Port:   6379 (non-SSL dev), 6380 (TLS prod)
Access: Private endpoint on data subnet
```

Used identically to ElastiCache: DB 0 for JWKS cache, DB 1 for the task queue.

**Why Standard over Basic:** Basic has no SLA. Standard provides 99.9% SLA and replication
to a secondary node — appropriate for the JWKS cache (an outage means all API requests fail).

### Azure Blob Storage (replaces S3)

| Container | Access | Purpose |
|---|---|---|
| `documents` | Private | Policy PDFs/DOCX uploaded for ingestion |
| `audit` | Private | Immutable audit records of assessments |

**Lifecycle policy:** Documents container — move to Cool tier after 90 days, archive after
365 days (same as the S3 Intelligent-Tiering policy in the AWS track).

**Immutability (audit container):** Azure Blob Storage supports time-based retention policies
(WORM) — equivalent to S3 Object Lock COMPLIANCE mode. Set 90-day retention on the audit
container.

### Azure Container Registry (ACR)

```
SKU:        Premium (geo-replication, private endpoint, content trust)
Replication: East US (primary) + West US 2 (secondary for prod)
Access:     Private endpoint on aks-nodes subnet; public access disabled
```

**Why Premium over Standard:** Premium provides private endpoints — images are pulled over the
Azure backbone, not the public internet. Required to disable public access in a regulated
environment. Standard does not support private endpoints.

---

## 6. Secrets Management — Azure Key Vault

Azure Key Vault serves both roles that Secrets Manager and KMS play in AWS:
- Stores application secrets (database password, OpenAI key, LangSmith key)
- Manages encryption keys for Blob Storage (customer-managed keys)

**Vault naming convention:** `underwriting-{env}-kv` (e.g., `underwriting-prod-kv`)

**Secret naming convention:** `{service}--{key}` (double dash, because Key Vault names are
alphanumeric+dash and cannot contain `/`):
```
database--url
openai--api-key
langsmith--api-key
okta--domain
okta--audience
service-bus--connection-string
```

**External Secrets Operator** syncs Key Vault secrets into Kubernetes `Secret` objects on a
60-second poll interval. Same operator as the AWS track — only the provider changes from
`aws` to `azure`.

**stakater/Reloader** watches `Secret` objects for changes and triggers rolling restarts.
Same behavior as the AWS track.

**Secret rotation:**
Azure Key Vault supports automatic secret rotation via Event Grid + Azure Functions. The rotation
chain is:
```
1. Key Vault rotates the secret (or operator triggers manually)
2. External Secrets Operator polls Key Vault → updates K8s Secret
3. Reloader detects Secret change → rolling restart of annotated Deployments
4. New pods start with new credential
```

---

## 7. Application Gateway + AGIC (replaces ALB + AWS LB Controller)

### How AGIC works

The Application Gateway Ingress Controller (AGIC) watches Kubernetes Ingress resources and
configures Azure Application Gateway routing rules automatically — the same model as the AWS
Load Balancer Controller.

**Traffic path:**
```
Internet → Application Gateway (public IP, TLS, WAF optional)
         → Backend pool (AKS pod IPs via private link)
         → underwriting-api pod (port 8000)
```

**Why AGIC over NGINX Ingress:** AGIC integrates with Azure's native WAF (Web Application
Firewall) on the Application Gateway, which is a compliance requirement in regulated environments.
NGINX Ingress requires a separate WAF solution. For a regulated insurance platform, AGIC + WAF
is the correct choice.

**Ingress resource** (same as AWS track — only annotations change):
```yaml
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: underwriting-ingress
  namespace: underwriting
  annotations:
    kubernetes.io/ingress.class: azure/application-gateway
    appgw.ingress.kubernetes.io/ssl-redirect: "true"
    appgw.ingress.kubernetes.io/health-probe-path: /health
spec:
  tls:
    - hosts:
        - api.underwriting.{domain}
      secretName: underwriting-tls
  rules:
    - host: api.underwriting.{domain}
      http:
        paths:
          - path: /v1
            pathType: Prefix
            backend:
              service:
                name: underwriting-api
                port:
                  number: 8000
          - path: /health
            pathType: Exact
            backend:
              service:
                name: underwriting-api
                port:
                  number: 8000
```

**TLS:** cert-manager issues certificates from Let's Encrypt and stores them as Kubernetes
`Secret` objects. The AGIC reads the `tls` block from the Ingress and configures Application
Gateway listeners automatically.

---

## 8. Task Queue — Azure Service Bus (replaces SQS)

In the AWS track, the production path uses SQS. In the Azure track, Azure Service Bus Standard
tier provides the equivalent:

| Feature | SQS | Azure Service Bus |
|---|---|---|
| At-least-once delivery | Yes | Yes |
| Visibility timeout | Yes (up to 12 hours) | Message lock duration (up to 5 minutes, renewable) |
| Dead-letter queue | Yes | Yes (built-in, automatic after `max_delivery_count`) |
| Message size limit | 256 KB | 256 KB (Standard), 100 MB (Premium) |
| FIFO ordering | SQS FIFO (separate queue type) | Sessions feature (Standard+) |
| Local dev replacement | Redis (DB 1) | Redis (DB 1) — same as AWS track |

**Queue configuration:**
```
Namespace:          underwriting-{env}
Queue name:         assessment-tasks
Max delivery count: 3  (after 3 failures → dead-letter queue)
Lock duration:      5 minutes
Message TTL:        7 days
Dead-letter queue:  underwriting-{env}/assessment-tasks/$DeadLetterQueue
```

**Transport layer:** The worker service detects `AZURE_SERVICE_BUS_CONNECTION_STRING` in the
environment and uses the Azure Service Bus SDK instead of Redis `BLPOP`. The task payload
schema is identical — only the transport changes.

---

## 9. Observability

### Azure Monitor + Log Analytics (replaces CloudWatch)

| AWS | Azure |
|---|---|
| CloudWatch Metrics | Azure Monitor Metrics |
| CloudWatch Logs | Log Analytics Workspace |
| CloudWatch Alarms | Azure Monitor Alert Rules |
| CloudWatch Dashboards | Azure Monitor Workbooks |

**In-cluster Prometheus and Grafana remain unchanged.** Azure Monitor is used for:
- AKS node-level metrics (CPU, memory, disk) via Container Insights
- Application Gateway access logs and metrics
- Key Vault audit logs
- Service Bus queue depth and DLQ alerts

**Structured JSON logs** are shipped to Log Analytics via the Azure Monitor agent sidecar or
Fluent Bit DaemonSet. The log schema is identical to the AWS track — same JSON fields,
same LangSmith trace tags.

### Alerting

| Alert | Trigger | Channel |
|---|---|---|
| Assessment failure rate | >10% of assessments in 1 hour fail | PagerDuty or Teams webhook |
| Human review rate | >20% overrides in 1 day | ML team Teams channel |
| Service Bus DLQ depth | >0 messages | On-call Teams channel |
| AKS node CPU | >80% sustained 5 min | Platform team |
| PostgreSQL storage | >80% used | DBA team |

---

## 10. Terraform Module Structure (Azure)

```
infra/terraform-azure/
├── backend.tf                  ← Azure Storage Account backend
├── main.tf                     ← composes modules
├── variables.tf
├── outputs.tf
├── environments/
│   ├── dev.tfvars
│   ├── staging.tfvars
│   └── prod.tfvars
└── modules/
    ├── network/                ← VNet, subnets, NSGs, NAT Gateway
    ├── aks/                    ← AKS cluster, node pools, add-ons
    ├── security/               ← Managed Identities, Key Vault, Federated Credentials
    └── data/                   ← PostgreSQL Flexible, Redis, Blob Storage, ACR, Service Bus
```

**Terraform state backend (Azure Storage Account):**
```hcl
# infra/terraform-azure/backend.tf
terraform {
  backend "azurerm" {
    resource_group_name  = "underwriting-tfstate-rg"
    storage_account_name = "{org}tfstate{short_account_id}"
    container_name       = "tfstate"
    key                  = "{environment}/underwriting-platform.tfstate"
  }
}
```

**Why Azure Storage over Terraform Cloud:** Same rationale as the AWS track — keep state in
the same cloud account as the infrastructure. Azure Storage blob versioning + soft-delete
provides the same safety guarantees as S3 Object Lock. Lease-based locking (built into the
`azurerm` backend) replaces DynamoDB locking.

---

## 11. GitHub Actions OIDC — Azure (replaces AWS OIDC)

In the AWS track, GitHub Actions uses OIDC to assume an IAM role. In the Azure track,
GitHub Actions uses OIDC to obtain an Azure AD access token via a Federated Identity
Credential on a Service Principal.

**Setup (one-time per environment):**
1. Create a Service Principal in Azure AD: `underwriting-github-actions-{env}`
2. Add a Federated Identity Credential scoped to the GitHub repo + branch
3. Assign RBAC roles (Contributor on resource group for infra; AcrPush for app deploy)

**GitHub Actions workflow step:**
```yaml
permissions:
  id-token: write
  contents: read

steps:
  - uses: azure/login@v2
    with:
      client-id:       ${{ secrets.AZURE_CLIENT_ID }}
      tenant-id:       ${{ secrets.AZURE_TENANT_ID }}
      subscription-id: ${{ secrets.AZURE_SUBSCRIPTION_ID }}
```

No client secret is stored — the OIDC exchange is credential-free, identical in principle
to the AWS OIDC pattern.

---

## 12. Environment Configuration Differences

The `.env` file for local development is identical across both tracks. For AKS deployments,
these environment variables change from the AWS track:

| Variable | AWS value | Azure value |
|---|---|---|
| `DATABASE_URL` | RDS endpoint | Azure PostgreSQL Flexible Server FQDN |
| `REDIS_URL` | ElastiCache endpoint | Azure Cache for Redis endpoint (port 6380, TLS) |
| `S3_DOCUMENTS_BUCKET` | S3 bucket name | Azure Blob Storage container name |
| `S3_AUDIT_BUCKET` | S3 bucket name | Azure Blob Storage container name |
| `AZURE_SERVICE_BUS_CONNECTION_STRING` | (not present) | Service Bus namespace connection string |
| `AZURE_STORAGE_ACCOUNT_NAME` | (not present) | Blob Storage account name |
| `AZURE_KEY_VAULT_URL` | (not present) | Key Vault URI |

All other variables (`OPENAI_API_KEY`, `LANGSMITH_API_KEY`, `OKTA_DOMAIN`, etc.) are identical.

---

## 13. Helm Values Differences (Azure vs AWS)

The Helm chart templates are identical. Only the `values/azure-{env}.yaml` override files
differ from `values/aws-{env}.yaml`:

```yaml
# helm/values/azure-staging.yaml — Azure-specific overrides
global:
  cloud: azure
  registry: underwriting{env}.azurecr.io  # ACR instead of ECR

underwriting-api:
  image:
    repository: underwriting{env}.azurecr.io/underwriting-api
  env:
    REDIS_URL: rediss://{azure-redis-host}:6380  # TLS port for Azure Redis
    DATABASE_URL: postgresql+asyncpg://{user}:{pass}@{azure-pg-host}:5432/underwriting

underwriting-agent:
  image:
    repository: underwriting{env}.azurecr.io/underwriting-agent

document-ingestion:
  image:
    repository: underwriting{env}.azurecr.io/document-ingestion

ingress:
  annotations:
    kubernetes.io/ingress.class: azure/application-gateway  # AGIC vs aws-load-balancer
    appgw.ingress.kubernetes.io/ssl-redirect: "true"
```

---

## 14. Key Architecture Tradeoffs: AWS vs Azure

| Dimension | AWS | Azure |
|---|---|---|
| Kubernetes | EKS (managed control plane, you manage node groups) | AKS (managed control plane + optional managed node pools) |
| Identity / pod auth | IRSA (IAM role per K8s ServiceAccount) | AKS Workload Identity (Managed Identity per ServiceAccount) |
| Ingress controller | AWS Load Balancer Controller → ALB | AGIC → Application Gateway (WAF built-in) |
| Secrets sync | External Secrets Operator → Secrets Manager | External Secrets Operator → Key Vault (same operator, different provider) |
| Object storage SDK | `boto3` (`s3.get_object`) | `azure-storage-blob` (`BlobClient.download_blob`) |
| Task queue | SQS (boto3) | Service Bus (`azure-servicebus`) |
| TLS certificates | ACM (automatic, integrated with ALB) | cert-manager + Let's Encrypt (explicit, but portable) |
| Terraform state lock | DynamoDB | Azure Storage lease (built into `azurerm` backend) |
| Container registry | ECR (per-account, per-region) | ACR (Premium for private endpoints) |
| Compliance certifications | FedRAMP High, SOC2, HIPAA BAA | FedRAMP High, SOC2, HIPAA BAA — comparable |

**Decision:** Both tracks are production-viable for a regulated insurance platform. AWS is more
operationally familiar to most cloud teams; Azure is the natural choice for organizations already
using Microsoft 365, Azure AD (Entra ID), and Microsoft security tooling (Defender, Sentinel).

---

## 15. Interview Reference — Azure in 2 Minutes

> "The Azure track is a full parallel deployment of the same application on AKS instead of EKS.
> The three key substitutions are: AKS Workload Identity instead of IRSA for pod-level
> least-privilege identity; Application Gateway Ingress Controller instead of the AWS Load
> Balancer Controller for external traffic with built-in WAF; and Azure Key Vault instead of
> Secrets Manager, which also handles encryption key management so we don't need a separate KMS.
> The application code doesn't change — only the Terraform modules and Helm values override files.
> Both tracks share the same app-ci.yml pipeline; deploy pipelines are split into
> app-deploy-aws.yml and app-deploy-azure.yml so each cloud can be promoted independently."
