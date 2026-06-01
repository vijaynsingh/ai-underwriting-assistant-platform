# INFRASTRUCTURE-AWS.md — Life Insurance Underwriter Assistant Platform

> All components described here are implemented in the repository unless explicitly marked
> **(planned)** or **(assumed)**. Sources: `infra/terraform-aws/`, `helm/`, `docker-compose.yml`,
> `.github/workflows/`, and service code.

---

## 1. Infrastructure Overview

### What deploys

Three application services, one observability stack, two data stores, and two S3 buckets —
all inside a private AWS VPC, exposed only through a managed ALB:

| Service | Role | Port |
|---|---|---|
| `underwriting-api` | FastAPI gateway — accepts submissions, returns assessments | 8000 |
| `underwriting-agent` | LangGraph worker — executes the underwriting workflow | 8001 |
| `document-ingestion` | Ingestion pipeline — parses, chunks, embeds, stores policy documents | 8002 |
| `mock-services` | Stub MIB / Rx Check / OFAC / Financial Review / Life History endpoints | 8003 |

### Environments

| Environment | Compute | Purpose |
|---|---|---|
| `local` | docker-compose (developer laptop) | Day-to-day development; full stack, no AWS |
| `dev` | EKS (single NAT, small instances) | Integration testing; mirrors prod architecture |
| `staging` | EKS (single NAT, prod-equivalent config) | Pre-production gate; post-deploy evals run here |
| `prod` | EKS (per-AZ NAT, Multi-AZ RDS, multi-node Redis) | Live workloads |

### Local vs AWS

In local dev, `docker-compose.yml` provides exact service-name parity with EKS (same names,
same ports, same env var keys). The key intentional differences are:

- **Auth**: `X-Dev-User`/`X-Dev-Role` header bypass instead of Okta JWT
- **Secrets**: plaintext `.env` file instead of Secrets Manager + External Secrets Operator
- **Queue**: Redis list (RPUSH/BLPOP) — same in both, but no durability guarantee locally
- **Embeddings**: `EMBEDDING_PROVIDER=fake` by default to avoid requiring an OpenAI key
- **Database**: `pgvector/pgvector:pg16` container instead of RDS

### Infrastructure goals

1. **Secure ingress** — all external traffic enters via a single ALB; pods are never directly reachable
2. **Private workloads** — EKS nodes run in private subnets with no public IPs
3. **Least-privilege IAM** — IRSA grants each pod exactly the AWS permissions it needs; node role carries only kubelet permissions
4. **Observable services** — Prometheus metrics, structured JSON logs, and LangSmith traces on every workflow run
5. **Repeatable deployment** — `terraform apply` provisions a full environment; `helm upgrade --install` deploys any service idempotently

---

## 2. High-Level AWS Architecture

```mermaid
flowchart TB
    subgraph Internet["Internet"]
        User["External User\n(Underwriter Browser / API Client)"]
        R53["Route 53\n(DNS)"]
        Okta["Okta\n(OIDC Identity Provider)"]
        LLM["OpenAI API\n(GPT-4o — LLM Synthesis)"]
        Embed["OpenAI API\n(text-embedding-3-small)"]
        LS["LangSmith\n(Traces + Eval)"]
        MIB["MIB API\n(Coded History)"]
        RxCheck["Rx Check API\n(Prescription History)"]
        OFAC["OFAC API\n(Sanctions Screening)"]
        FinRev["Financial Review API\n(STOLI Screening)"]
        LifeHist["Life History API\n(Prior Coverage)"]
    end

    subgraph AWS["AWS Account (us-east-1)"]
        ACM["ACM Certificate"]

        subgraph VPC["VPC — 10.0.0.0/16"]

            subgraph Public["Public Subnets (/20 × 3 AZs)"]
                ALB["AWS ALB\n(internet-facing)\nTLS :443"]
                NAT["NAT Gateway\n(1 per AZ in prod,\n1 total in dev/staging)"]
                IGW["Internet Gateway"]
            end

            subgraph Private["Private Application Subnets (/20 × 3 AZs)"]
                subgraph EKS["EKS Cluster — underwriting-{env} (K8s 1.30)"]

                    subgraph SystemNG["System Node Group\nm6i.large — min 2 / max 4"]
                        CoreDNS["CoreDNS"]
                        ALBC["AWS LB Controller"]
                        ESO["External Secrets Operator"]
                        Prom["Prometheus"]
                        Reloader["stakater/Reloader"]
                    end

                    subgraph AppNG["Application Node Group\nm6i.xlarge — min 2 / max 10"]
                        subgraph NS["Namespace: underwriting"]
                            API["underwriting-api\n:8000 (ClusterIP)"]
                            Agent["underwriting-agent\n:8001 (ClusterIP)"]
                            Ingestion["document-ingestion\n:8002 (ClusterIP)"]
                            Mock["mock-services\n:8003 (dev/staging only)"]
                        end
                    end

                    Ingress["Kubernetes Ingress\n(ALB target-type=ip)"]
                end
            end

            subgraph Isolated["Isolated Data Subnets (/20 × 3 AZs — no internet route)"]
                RDS["RDS PostgreSQL 16\n+ pgvector\nMulti-AZ in prod"]
                Redis["ElastiCache Redis 7\nTLS required"]
            end
        end

        S3Docs["S3 — documents bucket\n(KMS-encrypted, versioned)"]
        S3Audit["S3 — audit bucket\n(KMS-encrypted, versioned)"]
        SM["AWS Secrets Manager"]
        ECR["ECR — container images"]
        KMS["AWS KMS"]
        CW["CloudWatch Logs\n(EKS control plane + RDS)"]
    end

    User --> R53 --> ALB
    ALB --> Ingress --> API
    ACM -.->|TLS cert| ALB
    API --> Redis
    Redis --> Agent
    Agent --> RDS
    Agent --> Ingestion
    Agent -.->|HTTP| LLM
    Agent -.->|HTTP| Embed
    Agent -.->|HTTP| LS
    Agent -.->|HTTP| MIB
    Agent -.->|HTTP| RxCheck
    Agent -.->|HTTP| OFAC
    Agent -.->|HTTP| FinRev
    Agent -.->|HTTP| LifeHist
    Ingestion --> RDS
    Ingestion --> S3Docs
    Ingestion -.->|HTTP| Embed
    ESO --> SM --> KMS
    ESO -.->|K8s Secret| API
    ESO -.->|K8s Secret| Agent
    ESO -.->|K8s Secret| Ingestion
    API -.->|JWKS fetch| Okta
    Private --> NAT --> IGW --> Internet
```

---

## 3. Network Boundary Diagram

```mermaid
flowchart TB
    subgraph VPC["VPC — 10.0.0.0/16"]

        subgraph PUB["Public Subnets\n10.0.0.0/20, 10.0.16.0/20, 10.0.32.0/20"]
            ALB2["ALB (internet-facing)\n:443 HTTPS only"]
            NAT2["NAT Gateway\n+ Elastic IP"]
            IGW2[("Internet\nGateway")]
        end

        subgraph PRIV["Private Subnets\n10.0.48.0/20, 10.0.64.0/20, 10.0.80.0/20"]
            Nodes["EKS Worker Nodes\n(no public IPs)"]
            Pods["Application Pods\n(pod IPs, private)"]
        end

        subgraph ISO["Isolated Subnets\n10.0.96.0/20, 10.0.112.0/20, 10.0.128.0/20\n(no default route — no internet in or out)"]
            RDS2["RDS PostgreSQL\nport 5432"]
            EC["ElastiCache Redis\nport 6379 (TLS)"]
        end

        SGrds["SG: rds-sg\nIngress: port 5432\nfrom EKS cluster-sg only"]
        SGredis["SG: redis-sg\nIngress: port 6379\nfrom EKS cluster-sg only"]
    end

    Internet(("Internet")) -->|HTTPS :443| IGW2 --> ALB2
    ALB2 -->|target-type=ip\npod IPs directly| Pods
    Nodes --> Pods
    Pods -->|5432 TCP| SGrds --> RDS2
    Pods -->|6379 TLS| SGredis --> EC
    Pods -->|egress: external APIs\nLLM, MIB, Okta JWKS| NAT2 --> IGW2 --> Internet
```

### Why this layout?

| Boundary | Reason |
|---|---|
| **ALB in public subnets** | Must be reachable from the internet. Subnet tagged `kubernetes.io/role/elb=1` so the ALB Controller discovers it. |
| **EKS nodes in private subnets** | Nodes have no public IPs. All inbound traffic arrives exclusively via the ALB → pod path. Tagged `kubernetes.io/role/internal-elb=1`. |
| **RDS and Redis in isolated subnets** | No default route in the isolated route table — these subnets have zero internet access in either direction. Ingress is only from the EKS cluster security group. |
| **NAT Gateway in public subnets** | Private subnet pods need outbound internet access (OpenAI API, Okta JWKS, MIB/Rx Check). NAT provides outbound-only access with no inbound path. |
| **Prod: one NAT per AZ** | If a single NAT Gateway's AZ fails, all three private subnets lose outbound access. Per-AZ NATs prevent this. `single_nat_gateway=true` in dev/staging saves ~$100/month per avoided AZ. |

**Subnet CIDR allocation**: The network module carves `10.0.0.0/16` into `/20` slices
(4,096 IPs each): public AZ-0..2, then private AZ-0..2, then isolated AZ-0..2.

---

## 4. Kubernetes Runtime Architecture

```mermaid
flowchart TB
    subgraph EKS2["EKS Cluster"]

        subgraph System["System Node Group (m6i.large)\ntaint: system=true:NoSchedule"]
            ALBC2["aws-load-balancer-controller\nSA: aws-load-balancer-controller\n(kube-system)"]
            ESO2["external-secrets-operator\nSA: external-secrets\n(external-secrets ns)"]
            Reload["stakater/Reloader\nwatches K8s Secrets"]
            CoreDNS2["CoreDNS"]
            Prom2["Prometheus :9090\nGrafana :3000"]
        end

        subgraph App["Application Node Group (m6i.xlarge)\nnodeSelector: role=application"]
            subgraph UW["Namespace: underwriting"]

                subgraph APIDepl["Deployment: underwriting-api"]
                    APIPod1["Pod\nrunAsUser: 1000\nreadOnlyRootFilesystem: true\ndrop ALL capabilities"]
                    APIPod2["Pod (HPA: 2–10)"]
                end
                APISvc["Service: underwriting-api\nClusterIP :8000"]
                APIESA["ServiceAccount: underwriting-api\nIRSA → api-role\n(Secrets Manager, KMS)"]
                APISecret["K8s Secret: underwriting-api-secrets\nmanaged by ESO\nrefreshInterval: 1h"]
                Ingress2["Ingress: underwriting-api\nclass: alb\nscheme: internet-facing\ntarget-type: ip\npaths: /v1, /health, /ready"]

                subgraph AgentDepl["Deployment: underwriting-agent"]
                    AgentPod1["Pod"]
                    AgentPod2["Pod (HPA: min 2)"]
                end
                AgentSvc["Service: underwriting-agent\nClusterIP :8001"]
                AgentSA["ServiceAccount: underwriting-agent\nIRSA → agent-role\n(Secrets Manager, S3 read, KMS)"]

                subgraph IngestDepl["Deployment: document-ingestion"]
                    IngestPod["Pod (HPA: min 2)"]
                end
                IngestSvc["Service: document-ingestion\nClusterIP :8002"]
                IngestSA["ServiceAccount: document-ingestion\nIRSA → ingestion-role\n(Secrets Manager, S3 R/W, KMS)"]

                MockSvc["Service: mock-services\nClusterIP :8003\n(dev/staging only)"]
            end
        end
    end

    ALBCloud["AWS ALB\n(internet-facing)"]
    RDS3[("RDS PostgreSQL")]
    Redis3[("ElastiCache\nRedis")]
    S3D["S3 documents"]
    SM2["Secrets Manager"]

    ALBCloud --> Ingress2 --> APISvc --> APIPod1
    APIPod1 -->|RPUSH| Redis3
    Redis3 -->|BLPOP| AgentPod1
    AgentPod1 -->|SQL| RDS3
    AgentPod1 -->|HTTP /search| IngestSvc
    IngestPod -->|SQL + pgvector| RDS3
    IngestPod -->|PutObject| S3D
    ESO2 -->|GetSecretValue| SM2
    ESO2 -->|sync| APISecret
    Reload -->|rolling restart on\nSecret update| APIDepl
    ALBC2 -->|provisions| ALBCloud
```

### Key design decisions

**Deployment vs Pod**: A Deployment manages replica count and rolling update strategy. The pods
it creates are ephemeral — the Deployment is what you operate. `maxUnavailable: 0` means no
capacity is removed during a deploy before new capacity is ready.

**Service vs Ingress**: A Service (`ClusterIP`) gives pods a stable DNS name and load-balances
across replicas inside the cluster. An Ingress exposes one or more Services to external traffic
via a layer-7 rule (path-based routing). The ALB is created by the Ingress resource — the
Service itself never gets a public IP.

**ClusterIP vs LoadBalancer**: Using `LoadBalancer` type would provision an AWS NLB per service —
one NLB per service, no TLS termination, no path routing, extra cost. `ClusterIP` keeps all
services internal; only the single Ingress/ALB is public.

**target-type `ip` vs `instance`**: `instance` mode routes via NodePort and kube-proxy.
`ip` mode routes directly from the ALB to the pod IP, bypassing kube-proxy entirely — lower
latency, simpler network path, and no NodePort port-space management.

**TopologySpreadConstraints**: Each Deployment spreads pods across AZs (`maxSkew: 1`). If one
AZ loses its nodes, the Deployment continues serving from the remaining AZs.

---

## 5. ALB / Ingress / Service / Pod Flow

```mermaid
sequenceDiagram
    participant U as Underwriter (browser/client)
    participant R53 as Route 53
    participant ALB as AWS ALB (:443)
    participant Ingress as K8s Ingress (ALB Controller)
    participant SvcAPI as underwriting-api Service (ClusterIP)
    participant PodAPI as underwriting-api Pod
    participant Redis as Redis Queue (RPUSH)
    participant PodAgent as underwriting-agent Pod (BLPOP)
    participant RDS as RDS PostgreSQL
    participant Ext as External APIs (MIB · Rx Check · OFAC)

    U->>R53: DNS lookup api.underwriting.example.com
    R53-->>U: ALB DNS → resolved IP
    U->>ALB: HTTPS POST /v1/applications (TLS :443)
    Note over ALB: TLS terminates here (ACM cert)<br/>Connection to backend is plain HTTP
    ALB->>Ingress: HTTP (path match /v1)
    Note over Ingress: ALB Controller wrote target group<br/>directly to pod IPs (target-type=ip)
    Ingress->>SvcAPI: Routed to ClusterIP
    SvcAPI->>PodAPI: kube-proxy selects pod
    PodAPI->>PodAPI: JWT validation (Okta JWKS, RS256)
    PodAPI->>RDS: INSERT underwriting_applications
    PodAPI->>Redis: RPUSH underwriting:task_queue (WorkflowTask JSON)
    PodAPI-->>U: 202 Accepted {application_id, run_id}

    loop Poll GET /v1/applications/{id}/assessment
        U->>ALB: HTTPS GET /v1/applications/{id}/assessment
        ALB->>PodAPI: (same path)
        PodAPI->>RDS: SELECT assessments WHERE application_id=?
        PodAPI-->>U: 200 {run_status: "queued"}
    end

    PodAgent->>Redis: BLPOP (blocking)
    Redis-->>PodAgent: WorkflowTask dequeued
    PodAgent->>Ext: Parallel tool calls (MIB, Rx Check, OFAC, Financial Review, Life History)
    PodAgent->>RDS: SELECT policy_chunks (pgvector ANN + FTS)
    PodAgent->>PodAgent: LangGraph workflow (9 nodes)
    PodAgent->>RDS: INSERT assessments (recommendation, confidence, narrative, citations)
    PodAgent->>Redis: Update run status

    U->>ALB: HTTPS GET /v1/applications/{id}/assessment
    ALB->>PodAPI: (same path)
    PodAPI->>RDS: SELECT assessments (complete row now exists)
    PodAPI-->>U: 200 {run_status: "complete", recommendation: "approve", ...}
```

### Step-by-step explanation

1. **Route 53 → ALB**: Route 53 resolves the API hostname to the ALB's DNS name. The ALB has a
   listener on port 443 only (`ssl-redirect: 443` annotation ensures HTTP → HTTPS redirect).

2. **TLS termination at ALB**: The ACM certificate is attached to the ALB listener via the
   `alb.ingress.kubernetes.io/certificate-arn` annotation. TLS terminates at the ALB; traffic
   from ALB to pods is plain HTTP on port 8000 inside the VPC.

3. **ALB → pod IPs directly**: With `target-type: ip`, the AWS Load Balancer Controller writes
   pod IP addresses directly into the ALB target group, bypassing kube-proxy's NodePort layer.
   The ALB health-checks `/health` at 15-second intervals; unhealthy pods are drained from the
   target group after 3 failures.

4. **ALB Controller**: The `aws-load-balancer-controller` pod (system node group) watches Ingress
   resources and provisions the ALB. If the controller is not installed before app charts deploy,
   the Ingress resource is created but no ALB is provisioned — the controller's absence is a
   silent failure.

5. **Why not NGINX Ingress**: For this AWS-native deployment, the ALB provides native ACM TLS,
   WAF, and Shield integration without additional controller pods to maintain. NGINX is preferable
   when advanced routing (regex rewrites, rate limiting at the proxy layer) is needed — this
   platform only uses simple path-prefix matching.

6. **Why not Kubernetes `LoadBalancer` Service**: A `LoadBalancer` Service provisions one NLB per
   service — no TLS termination, no path-based routing, additional per-NLB cost. All external
   traffic is consolidated through the single ALB.

---

## 6. Service Communication Diagram

```mermaid
flowchart LR
    subgraph Sync["Synchronous (HTTP — in-request path)"]
        API2["underwriting-api"] -->|SQL read/write\nSQLAlchemy asyncpg| RDS4[("RDS")]
        API2 -->|RPUSH\nWorkflowTask JSON| Q["Redis\nunderwriting:task_queue\n(DB 1)"]
        API2 -->|JWKS fetch\n(in-process cache 5 min TTL)| Okta2["Okta JWKS"]
    end

    subgraph Async["Async (queue-driven — agent worker)"]
        Q -->|BLPOP\nblocking dequeue| Agent2["underwriting-agent"]
        Agent2 -->|pgvector ANN + FTS\n/search endpoint| Ingest2["document-ingestion\n:8002"]
        Ingest2 -->|SELECT policy_chunks| RDS4
        Agent2 -->|parallel HTTP tool calls| MIB2["MIB API"]
        Agent2 -->|parallel HTTP tool calls| RxC2["Rx Check API"]
        Agent2 -->|parallel HTTP tool calls| OFAC2["OFAC API"]
        Agent2 -->|parallel HTTP tool calls| FinR2["Financial Review API"]
        Agent2 -->|parallel HTTP tool calls| LH2["Life History API"]
        Agent2 -->|LLM synthesis| Claude2["OpenAI GPT-4o API"]
        Agent2 -->|spans + traces| LangS2["LangSmith"]
        Agent2 -->|INSERT assessments\nINSERT audit_events| RDS4
    end

    subgraph Ingestion["Ingestion Pipeline (async trigger)"]
        Ingest2 -->|PutObject| S3D2["S3 documents"]
        Ingest2 -->|embedding API| OAI2["OpenAI Embed API"]
        Ingest2 -->|INSERT policy_chunks + vectors| RDS4
    end
```

### Synchronous vs asynchronous

**Synchronous** (in the HTTP request path):
- `POST /v1/applications` — DB write + Redis RPUSH. Both must complete before the 202 returns.
  This is the only blocking path. If Redis is unavailable, the API returns 503.

**Asynchronous** (queue-driven):
- All LangGraph workflow execution runs in `underwriting-agent`. The API never waits for the
  workflow to complete; it returns 202 immediately and the caller polls.
- The agent's 5 external tool calls (MIB, Rx Check, OFAC, Financial Review, Life History) run
  in parallel within the `risk_scorer` node.

### Queue transport: Redis vs SQS

| Property | Redis (current) | SQS (production path) |
|---|---|---|
| Delivery | At-most-once (in-flight tasks lost on restart) | At-least-once (visibility timeout + DLQ) |
| Local dev | `docker compose up` — no AWS credentials needed | Requires AWS credentials and network |
| Migration | Swap `RPUSH`/`BLPOP` for `send_message`/`receive_message` — payload schema is identical | — |
| Dead-letter | Manual | SQS DLQ after N receive attempts + CloudWatch alarm |

Redis is intentional for local and dev. SQS is the production path. The payload schema is
identical in both transports — migration is a transport-layer swap.

### Why not Kafka

Kafka is designed for event streaming: fan-out to multiple consumer groups, durable log replay,
high-throughput ordered delivery. This platform has a point-to-point task queue: each assessment
task is consumed exactly once by one worker, no fan-out, no replay. Adding Kafka would introduce
broker management, partition assignment, and consumer group coordination with no corresponding
benefit. Kafka would be justified if the platform needed to simultaneously notify multiple
downstream systems (audit, notification, analytics) when a workflow completes.

---

## 7. Data Architecture

```mermaid
erDiagram
    policy_documents {
        UUID id PK
        TEXT s3_key UK
        TEXT document_name
        VARCHAR line_of_business
        VARCHAR policy_version
        DATE effective_date
        DATE expiry_date
        TEXT uploaded_by
        TIMESTAMPTZ uploaded_at
        VARCHAR status
        INTEGER chunk_count
    }

    policy_chunks {
        UUID id PK
        UUID document_id FK
        INTEGER chunk_index
        TEXT content
        TSVECTOR content_tsv
        VECTOR_1536 embedding
        TEXT document_name
        VARCHAR line_of_business
        VARCHAR policy_version
        DATE effective_date
        TEXT section_heading
        INTEGER page_number
        TIMESTAMPTZ ingested_at
        BOOLEAN is_active
    }

    underwriting_applications {
        UUID application_id PK
        TEXT applicant_id
        TEXT applicant_name
        TEXT applicant_dob
        VARCHAR line_of_business
        NUMERIC requested_limit
        DATE effective_date
        VARCHAR status
        TEXT submitted_by
        JSONB raw_application
        TIMESTAMPTZ submitted_at
    }

    assessments {
        UUID assessment_id PK
        UUID application_id FK
        TEXT run_id
        VARCHAR run_status
        VARCHAR recommendation
        FLOAT confidence_score
        FLOAT composite_risk_score
        TEXT reasoning_narrative
        VARCHAR underwriting_class
        VARCHAR table_rating
        FLOAT flat_extra_per_thousand
        BOOLEAN human_review_required
        TEXT human_review_reason
        JSONB risk_flags
        BOOLEAN blocker_rules_failed
        TEXT failure_node
        TEXT failure_reason
        TEXT workflow_version
        JSONB audit_trail
        TIMESTAMPTZ completed_at
    }

    agent_runs {
        TEXT run_id PK
        UUID application_id FK
        VARCHAR status
        TEXT current_node
        TIMESTAMPTZ started_at
        TIMESTAMPTZ completed_at
    }

    policy_documents ||--o{ policy_chunks : "has"
    underwriting_applications ||--o| assessments : "produces"
    underwriting_applications ||--o{ agent_runs : "tracks"
```

### Index design

```
-- pgvector HNSW (Approximate Nearest Neighbor — semantic search leg)
CREATE INDEX idx_policy_chunks_embedding
    ON policy_chunks USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

-- PostgreSQL GIN (full-text search — keyword search leg)
CREATE INDEX idx_policy_chunks_tsv
    ON policy_chunks USING gin (content_tsv);

-- Composite index for pre-filtering before ANN (line_of_business + is_active)
CREATE INDEX idx_policy_chunks_lob_active
    ON policy_chunks (line_of_business, is_active, effective_date DESC);
```

### Why this data design

**PostgreSQL + pgvector instead of a dedicated vector database**:
The pre-filter (`line_of_business = :lob AND is_active = TRUE`) runs as a standard SQL predicate
against the same table that holds the vectors. A dedicated vector database would require a join
between the filter result and the ANN result — either a cross-store join or replicating metadata
into the vector DB, creating a synchronization problem. Co-location eliminates that problem.
pgvector is appropriate up to ~10M chunks; beyond that, a dedicated vector DB provides better
throughput.

**Metadata denormalized into `policy_chunks`**: ANN pre-filters run against `policy_chunks`
directly. A JOIN to `policy_documents` on every ANN query adds latency and prevents the optimizer
from using the composite `lob_active` index for pre-filtering. Denormalization is intentional.

**S3 stores source documents**: Raw `.txt`/`.pdf`/`.docx` files are stored in S3. The database
stores only the chunked, embedded representation. S3 provides durable, versioned storage for the
source files without consuming RDS storage.

**Re-ingestion safety**: When a policy document is updated, the pipeline creates a new
`policy_documents` row, upserts new chunks, then sets `is_active = FALSE` on all prior chunks
for the old `document_id` in a single transaction. Queries see only the new version immediately
after the transaction commits.

**S3 buckets**:

| Bucket | Purpose | Access |
|---|---|---|
| `underwriting-documents-{env}-{account}` | Source policy documents (TXT, PDF, DOCX) | `document-ingestion`: R/W. `underwriting-agent`: read-only. |
| `underwriting-audit-{env}-{account}` | Ingestion audit events | `document-ingestion`: write-only. |

Both buckets: KMS server-side encryption (`aws:kms`), versioning enabled, all public access
blocked.

---

## 8. Security Architecture

```mermaid
flowchart TB
    subgraph Identity["Identity and Access"]
        Okta3["Okta\n(OIDC Identity Provider)"]
        JWKS["JWKS endpoint\n(RS256 public keys)"]
        Okta3 --> JWKS
    end

    subgraph APIAuth["API Authentication (per request)"]
        BearerToken["Bearer JWT\n(RS256, audience: api://underwriting)"]
        JWTMiddleware["FastAPI Depends\nget_current_user()\nvalidates signature, audience, expiry"]
        RBACCheck["require_roles(*allowed_roles)\nRoles: underwriter / senior_underwriter\n       reviewer / manager / admin"]
        BearerToken --> JWTMiddleware
        JWTMiddleware -->|fetch JWKS\n5-min in-process cache| JWKS
        JWTMiddleware --> RBACCheck
    end

    subgraph IRSA["IAM Roles for Service Accounts (IRSA)"]
        OIDCProvider["EKS OIDC Provider\n(projected token volume)"]
        subgraph PodIAM["Pod → AWS trust chain"]
            direction LR
            PodTok["Pod\n(projected ServiceAccount token)"]
            SA2["K8s ServiceAccount\nannotation: eks.amazonaws.com/role-arn"]
            IAMRole["IAM Role\n(sts:AssumeRoleWithWebIdentity)"]
            AWSService["AWS Service\n(Secrets Manager / S3 / KMS)"]
            PodTok --> SA2 --> OIDCProvider --> IAMRole --> AWSService
        end
    end

    subgraph SecretsFlow["Secrets Rotation Flow"]
        SM3["Secrets Manager\n(30-day Lambda rotation)"]
        ESO3["External Secrets Operator\n(polls every 1h)"]
        K8sSecret["K8s Secret\n(underwriting-{svc}-secrets)"]
        Reloader2["stakater/Reloader\n(watches K8s Secret annotation)"]
        RollingRestart["Rolling Restart\n(new pods pick up new credential)"]
        SM3 -->|rotate| SM3
        ESO3 -->|GetSecretValue| SM3
        ESO3 -->|update| K8sSecret
        Reloader2 -->|detect Secret update| RollingRestart
    end

    subgraph Encryption["Encryption"]
        KMSKey["KMS Customer-Managed Key\nKey rotation: enabled\nDeletion window: 7 days"]
        RDSEnc["RDS: storage encrypted\n(KMS)"]
        RedisEnc["ElastiCache: at-rest + in-transit\n(TLS required)"]
        S3Enc["S3: SSE-KMS"]
        EKSEnc["EKS K8s secrets\nencrypted with KMS\nat etcd layer"]
        KMSKey --> RDSEnc
        KMSKey --> RedisEnc
        KMSKey --> S3Enc
        KMSKey --> EKSEnc
    end
```

### Auth model

**External clients → underwriting-api**:
Okta issues RS256-signed JWTs. The API validates on every request by fetching the Okta JWKS
endpoint (5-minute in-process TTL cache). `require_roles()` is a FastAPI Depends factory — each
route declares its minimum role. Roles: `underwriter`, `senior_underwriter`, `reviewer`,
`manager`, `admin`.

**Local dev bypass**: When `ENVIRONMENT=local` AND `DEV_BYPASS_AUTH=true`, the
`X-Dev-User`/`X-Dev-Role` headers bypass JWT validation. Both conditions must be true — the
header is rejected in staging and prod regardless of presence.

**IRSA — why not instance roles**:
EC2 instance IAM roles apply to everything running on that node. If one pod is compromised, it
can access any AWS resource the node role permits. IRSA grants each pod its own scoped role via
a projected token volume — a compromised `underwriting-api` pod cannot access S3, and a
compromised `underwriting-agent` pod cannot write secrets.

| ServiceAccount | IRSA Permissions |
|---|---|
| `underwriting-api` | `secretsmanager:GetSecretValue` (own prefix + DB secret), `kms:Decrypt` |
| `underwriting-agent` | `secretsmanager:GetSecretValue`, `s3:GetObject` (documents bucket), `kms:Decrypt` |
| `document-ingestion` | `secretsmanager:GetSecretValue`, `s3:GetObject+PutObject+DeleteObject` (documents), `s3:PutObject` (audit), `kms:Decrypt` |
| `external-secrets-operator` | `secretsmanager:GetSecretValue+DescribeSecret+ListSecretVersionIds` (env prefix scoped), `kms:Decrypt` |
| `aws-load-balancer-controller` | ELB/EC2/ACM/WAF/Shield API permissions (AWS-managed policy) |

**Secrets rotation chain**:
Secrets Manager Lambda rotation (30-day schedule) → External Secrets Operator detects new
`SecretVersionId` (1h poll) → updates K8s Secret → stakater/Reloader detects Secret annotation
→ rolling restart of annotated Deployments → new pods start with new credential.
`SQLAlchemy pool_recycle=3600` catches any stale connections on pods not immediately restarted.

**Sensitive data masking**: LangSmith traces contain LangGraph state, which includes applicant
data. A custom LangSmith callback masks `applicant.ssn`, `applicant.dob`, and `applicant.address`
before any trace data leaves the system. Raw exceptions are never persisted to the database —
they are classified into categories (`database_unavailable`, `ofac_hit`, etc.) so stack traces
containing sensitive field values do not reach the audit trail.

**Pod security context** (from `deployment.yaml`):
- `runAsNonRoot: true`, `runAsUser: 1000`
- `readOnlyRootFilesystem: true` (writable `/tmp` via emptyDir volume only)
- `allowPrivilegeEscalation: false`
- `capabilities.drop: ["ALL"]`

---

## 9. Observability Infrastructure

```mermaid
flowchart LR
    subgraph Services["Application Services"]
        APIMetrics["/metrics — underwriting-api\nPrometheus exposition format"]
        AgentMetrics["/metrics — underwriting-agent"]
        IngestMetrics["/metrics — document-ingestion"]
    end

    subgraph ObsStack["Observability Stack"]
        Prom3["Prometheus\n(scrape every 15s)\nstorage: 7d local TSDB"]
        Grafana2["Grafana\npre-built dashboard:\nassessment throughput\nhuman review rate by LOB\nnode latency by workflow stage\nLLM token burn rate"]
        AlertRules["AlertManager rules\n(alert_rules.yml)"]
        Prom3 --> Grafana2
        Prom3 --> AlertRules
    end

    subgraph Logging["Structured Logging"]
        StdOut["stdout — JSON\ntimestamp, level, service, version,\nenvironment, trace_id, run_id,\napplication_id, user_id, node,\nevent, duration_ms, message"]
        Loki["Loki / CloudWatch\n(assumed — collect from stdout)\nquery by trace_id or application_id"]
        StdOut --> Loki
    end

    subgraph LangSmith2["LangSmith Tracing"]
        LS3["LangSmith project:\nprod-underwriting-agent\n(or staging / ci)"]
        Spans["Every LangGraph node = span:\ninput state, output state,\nLLM prompts+completions,\ntool calls, token counts, latency"]
        Tags["Tags: lob, recommendation,\nworkflow_version, environment"]
        Mask["Custom callback:\nmask applicant.ssn, dob, address"]
    end

    subgraph IDs["Correlation IDs"]
        CorrelID["X-Correlation-ID\n(generated at API entry)"]
        TraceID["trace_id\n(propagated via header\nthrough queue payload)"]
        RunID["run_id\n(LangGraph workflow ID)"]
        AppID["application_id\n(insurance application UUID)"]
    end

    APIMetrics --> Prom3
    AgentMetrics --> Prom3
    IngestMetrics --> Prom3
    Services --> StdOut
    Services --> LS3
```

### Prometheus metrics

All metrics use the `underwriting_` prefix. Labels match the service naming table.

| Metric | Type | Labels |
|---|---|---|
| `underwriting_assessments_total` | Counter | `status`, `recommendation`, `lob` |
| `underwriting_workflow_node_duration_seconds` | Histogram | `node`, `status` |
| `underwriting_llm_token_usage_total` | Counter | `model`, `token_type` (prompt/completion) |
| `underwriting_external_api_call_duration_seconds` | Histogram | `api`, `status_code` |
| `underwriting_human_review_queue_depth` | Gauge | `lob` |
| `underwriting_rag_retrieval_duration_seconds` | Histogram | `search_type` (semantic/keyword/hybrid) |
| `underwriting_rag_chunks_retrieved` | Histogram | `lob` |
| `underwriting_document_ingestion_total` | Counter | `status`, `lob` |

Histogram buckets: `[0.1, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0, 60.0]` seconds.

### Why both Prometheus and LangSmith

Prometheus answers infrastructure-level questions: Is the API up? How many requests per second?
What is p95 latency? Is the human review queue growing?

LangSmith answers AI-quality questions: Which policy chunks were retrieved for this case? What
prompt did the synthesizer receive? Why did the model recommend `decline`? Was the narrative
grounded in the retrieved context?

Neither is sufficient alone. A service can be healthy (Prometheus green) while producing
systematically wrong recommendations (only visible in LangSmith or the eval suite).

### End-to-end debugging

To trace a single underwriting run:

1. Find `application_id` from the API response.
2. Search structured logs: `application_id = "..."` — every log line from API intake to agent
   output carries this field. `trace_id` links to the original HTTP request.
3. Open LangSmith → project `prod-underwriting-agent` → filter by `application_id` tag.
   The trace shows every node, its input/output state, LLM prompts, retrieved chunks, and latency.
4. For infrastructure issues: `kubectl logs -l app=underwriting-agent -n underwriting | jq 'select(.application_id=="...")'`
5. Grafana `underwriting_workflow_node_duration_seconds{node="risk_scorer"}` shows if the
   external tool calls are the latency source.

---

## 10. CI/CD Infrastructure

### App pipeline

```mermaid
flowchart TD
    PR["Developer opens PR\n(changes to services/ shared/ evals/)"]
    CI["app-ci.yml — runs on every PR"]
    Lint["ruff lint + format check"]
    Type["mypy — strict mode, all services"]
    Unit["pytest unit tests\n--cov-fail-under=80 per service"]
    Int["Integration tests\n(docker-compose: postgres + redis + mock-services)"]
    Build["Build Docker images\n(verify build succeeds — no push on PR)"]

    PR --> CI
    CI --> Lint --> Type --> Unit --> Int
    Unit --> Build

    Merge["Merge to main\n(→ staging)"]
    Tag["git tag v* (→ prod)"]
    Deploy["app-deploy-aws.yml"]
    EnvCalc["Determine environment\n(main→staging, v*→prod)"]
    ECRPush["Push images to ECR\n(github.sha tag + latest)\nOIDC federation — no static keys"]
    HelmDeploy["helm upgrade --install\nunderwriting-api\nunderwriting-agent\ndocument-ingestion\n--wait --timeout 5m"]
    Evals["Post-deploy evals\n(staging only)\npython evals/run_evals.py --mode full\nLangSmith project: staging-underwriting-evals"]
    EvalCheck{{"Evals pass?<br>accuracy ≥ 90%<br>faithfulness ≥ 0.80<br>rule_coverage = 100%"}}
    Rollback["helm rollback\nall three charts\n(auto — on deploy failure)"]
    Promoted["Staging image promoted\nto prod via v* tag"]

    Merge --> Deploy
    Tag --> Deploy
    Deploy --> EnvCalc --> ECRPush --> HelmDeploy
    HelmDeploy -->|staging only| Evals --> EvalCheck
    EvalCheck -->|pass| Promoted
    EvalCheck -->|fail| Rollback
    HelmDeploy -->|deploy failure| Rollback
```

### Infra pipeline

```mermaid
flowchart TD
    InfraPR["PR touches infra/terraform-aws/"]
    Plan["infra-plan-aws.yml"]
    TFfmt["terraform fmt -check"]
    TFval["terraform validate"]
    TFplan["terraform plan\n(posts plan to PR as comment)"]

    InfraPR --> Plan --> TFfmt --> TFval --> TFplan

    InfraMerge["Merge to main"]
    Apply["infra-apply-aws.yml"]
    AutoApply["Auto-apply to dev/staging\n(OIDC role: github-actions-infra-apply)"]
    ManualApprove["Manual approval required for prod"]
    TFapply["terraform apply\n(state in S3 + DynamoDB lock)"]
    Outputs["Capture outputs\n(cluster endpoint, role ARNs)"]

    InfraMerge --> Apply --> AutoApply --> TFapply --> Outputs
    Apply --> ManualApprove -->|prod approval| TFapply
```

### GitHub OIDC federation

```
GitHub Actions run
  → GitHub OIDC: issues short-lived token for this workflow run
  → sts:AssumeRoleWithWebIdentity (trust policy scoped to repo + branch)
  → Short-lived AWS credentials (no static access keys stored anywhere)
  → ECR push / EKS update / Terraform apply
```

Trust policies restrict to specific repositories and `ref` patterns. A wildcard `sub` claim
(allowing any GitHub repo to assume the role) is a misconfiguration that would allow arbitrary
code to access the AWS account.

### Terraform state backend

```hcl
backend "s3" {
  bucket         = "{org}-tfstate-{aws_account_id}"
  key            = "{environment}/underwriting-platform.tfstate"
  region         = "us-east-1"
  encrypt        = true
  dynamodb_table = "terraform-state-locks"
  kms_key_id     = "alias/terraform-state"
}
```

One state file per environment (separate S3 keys, not `terraform workspace`). Reason:
`terraform workspace` shares a single backend config, preventing per-environment IAM restrictions
on the state bucket. Separate keys allow the prod-apply IAM role to be the only principal that
can read the prod state.

S3 bucket: versioning enabled, Object Lock (COMPLIANCE mode, 90-day retention). DynamoDB:
`LockID` partition key, PAY_PER_REQUEST billing — prevents concurrent `terraform apply` runs
from corrupting state.

---

## 11. Environment Strategy

| Property | local | dev | staging | prod |
|---|---|---|---|---|
| **Compute** | docker-compose (laptop) | EKS m6i.xlarge (min 2) | EKS m6i.xlarge (min 2) | EKS m6i.xlarge (min 2, max 10) |
| **Database** | pgvector/pgvector:pg16 container | RDS db.t3.medium, single-AZ | RDS db.t3.medium, single-AZ | RDS db.t3.medium → db.r6g.large **(planned)**, Multi-AZ |
| **Backup retention** | None (ephemeral volume) | 7 days | 7 days | 30 days |
| **Queue** | Redis container (RPUSH/BLPOP) | ElastiCache Redis (TLS) | ElastiCache Redis (TLS) | ElastiCache Redis (TLS) *→ SQS (planned)* |
| **NAT** | N/A | single NAT (cost-optimized) | single NAT | per-AZ NAT (HA) |
| **Auth** | X-Dev-User header bypass | Okta JWT | Okta JWT | Okta JWT |
| **Secrets** | `.env` file | Secrets Manager + ESO | Secrets Manager + ESO | Secrets Manager + ESO + 30d rotation |
| **Embeddings** | `fake` provider (hash-based, no key) | OpenAI text-embedding-3-small | OpenAI text-embedding-3-small | OpenAI text-embedding-3-small |
| **External APIs** | mock-services container | mock-services pod | mock-services pod | Real vendor APIs |
| **Observability** | Prometheus + Grafana containers | Prometheus + Grafana on EKS | Prometheus + Grafana + LangSmith | Prometheus + Grafana + LangSmith + CloudWatch |
| **Evals** | Manual (`python evals/run_evals.py`) | Manual | Post-deploy gate (CI) | Continuous monitoring (LangSmith) |
| **Purpose** | Developer iteration | Infrastructure integration | Pre-production gate | Live underwriting workloads |

**What is intentionally different in local dev**:
- `EMBEDDING_PROVIDER=fake`: uses hash-based embeddings so a developer without an OpenAI key can
  still run the full ingestion and retrieval pipeline. Retrieval quality is meaningless locally,
  but the end-to-end code path is exercised.
- `X-Dev-User` auth bypass: avoids the Okta dependency for local API testing.
- Single bridge network: all services share one Docker network, so DNS resolution is by container
  name rather than Kubernetes ClusterIP.
- No EKS, no S3, no ACM: entire infrastructure stack runs on one laptop.

---

## 12. Scaling and Availability

### Horizontal Pod Autoscaler

| Service | Min | Max | Trigger |
|---|---|---|---|
| `underwriting-api` | 2 | 10 | CPU ≥ 65% |
| `underwriting-agent` | 2 | (configured per env) | CPU / queue depth **(planned: KEDA + Redis queue depth)** |
| `document-ingestion` | 2 | (configured per env) | CPU |

`underwriting-api` is CPU-bound (JWT validation, JSON serialization, DB reads). `underwriting-agent`
is I/O-bound (waiting on LLM API, external tools); CPU-based HPA is less effective — a
queue-depth-based scaler (KEDA) would be more accurate **(planned)**.

### Node group strategy

| Node group | Instance | Taint | Workloads |
|---|---|---|---|
| system | m6i.large | `system=true:NoSchedule` | CoreDNS, ALB Controller, ESO, Prometheus, Reloader |
| application | m6i.xlarge | none | underwriting-api, underwriting-agent, document-ingestion, mock-services |

The taint on the system group prevents application pods from landing on it. Application pod
specs carry no toleration for the system taint, so they only schedule on application nodes.

### Availability features

- **TopologySpreadConstraints**: API, agent, and ingestion pods spread across AZs (`maxSkew: 1,
  whenUnsatisfiable: DoNotSchedule`). A single AZ failure does not take down the service.
- **RDS Multi-AZ** (prod): standby replica in a different AZ. Automatic failover in ~60s.
- **ElastiCache**: TLS required in all AWS environments. Multi-node (prod) with automatic
  failover when `redis_num_cache_nodes > 1`.
- **Rolling updates**: `maxUnavailable: 0` — no capacity is removed until new pods are healthy.
- **Graceful shutdown**: `terminationGracePeriodSeconds: 30` for API/agent (Uvicorn drains
  in-flight requests on SIGTERM).
- **Health checks**: ALB checks `/health` every 15s, threshold 2 healthy / 3 unhealthy. Pods
  removed from target group before Kubernetes terminates them.
- **Liveness / readiness probes**: Liveness checks `/health` (process alive). Readiness checks
  `/ready` (DB + Redis reachable) — pods not in ready state receive no traffic even if alive.

### Scaling levers table

| Lever | Metric to watch | Action |
|---|---|---|
| API pod count | CPU utilization > 65% | HPA auto-scales 2→10 |
| Agent pod count | Redis queue depth or CPU | Increase HPA max; add KEDA queue trigger **(planned)** |
| Ingestion throughput | `underwriting_document_ingestion_total` rate | Scale ingestion HPA; increase OpenAI embed batch size |
| RDS compute | RDS CPU / connection count | Upgrade instance class (zero-downtime with Multi-AZ) |
| RDS storage | Free storage < 20% | Auto-scales up to 3× initial (configured in Terraform) |
| pgvector query latency | `underwriting_rag_retrieval_duration_seconds` p95 | Tune HNSW `ef_search`; add read replicas for retrieval |
| Redis throughput | ElastiCache CPU / network | Add cluster nodes (`redis_num_cache_nodes`) |
| LLM token budget | `underwriting_llm_token_usage_total` | Adjust `RAG_TOP_N_FINAL` (default 8); enable OpenAI prompt caching |
| LLM provider limits | 429 rate limit errors in LangSmith | Add retry with exponential backoff (already implemented); request quota increase |

---

## 13. Failure Modes and Debugging

| Failure | Symptom | Likely cause | Diagnostic | Fix |
|---|---|---|---|---|
| **ALB not created** | `kubectl get ingress -n underwriting` shows no ADDRESS | ALB Controller not installed or IRSA misconfigured | `kubectl logs -n kube-system -l app.kubernetes.io/name=aws-load-balancer-controller` | Install controller Helm chart; verify IRSA role ARN annotation on controller ServiceAccount |
| **Ingress has no address** | Ingress age > 2 min with no ADDRESS | Controller installed but subnet tags missing | `kubectl describe ingress underwriting-api -n underwriting` — look for controller error events | Add `kubernetes.io/role/elb=1` to public subnets; check subnet tag format |
| **ALB target group unhealthy** | 502/503 from the ALB | Pod liveness/readiness failures; `/health` not returning 200 | `kubectl describe pods -n underwriting -l app=underwriting-api`; check ALB target group in AWS console | Fix DB/Redis connectivity; check `DATABASE_URL` / `REDIS_URL` in pod env |
| **Pod CrashLoopBackOff** | Pod restarts repeatedly | Missing env var, DB connection failure, or import error | `kubectl logs -n underwriting <pod> --previous`; check `TERMINATION_REASON` | Fix missing ExternalSecret; check `SecretStore` connectivity; fix code |
| **ExternalSecret not syncing** | K8s Secret is stale or missing | ESO IRSA misconfigured; Secrets Manager path wrong | `kubectl describe externalsecret -n underwriting`; check ESO logs | Verify `iamRoleArn` annotation on ESO ServiceAccount; verify `secretsPrefix` in Helm values |
| **IRSA AccessDenied** | `AccessDenied` in pod logs on AWS API call | IRSA role ARN annotation missing or trust policy `sub` claim mismatch | `kubectl get sa underwriting-api -n underwriting -o yaml`; `aws sts get-caller-identity` from inside the pod | Ensure `serviceAccount.iamRoleArn` is set in Helm values; verify trust policy `sub` = `system:serviceaccount:underwriting:underwriting-api` |
| **RDS connection failure** | `psycopg2.OperationalError: could not connect to server` in pod logs | Wrong `DATABASE_URL`; security group blocking; RDS not in isolated subnet | `kubectl exec -n underwriting <pod> -- nc -zv <rds-endpoint> 5432` | Check SG `rds-sg` allows port 5432 from EKS cluster SG; check `DATABASE_URL` from ExternalSecret |
| **Redis queue backlog** | `underwriting_human_review_queue_depth` rising; assessments taking > 60s | Insufficient agent replicas; agent pods crashlooping | `kubectl get pods -n underwriting -l app=underwriting-agent`; check Redis `LLEN underwriting:task_queue` | Scale agent HPA max; debug agent crashloop; consider SQS migration for durability |
| **LangSmith traces missing** | No spans visible in LangSmith project | `LANGCHAIN_TRACING_V2=false` or invalid API key | Check pod env: `kubectl exec -n underwriting <pod> -- env \| grep LANGSMITH`; check pod logs for trace upload errors | Set `LANGCHAIN_TRACING_V2=true`; verify `LANGSMITH_API_KEY` in ExternalSecret |
| **Eval gate failure** | CI job `post-deploy-evals` fails; deploy blocked | Model behavior regression; new model version; prompt drift | Open LangSmith `ci-underwriting-evals` project; compare experiment with prior run; check which evaluator failed | Investigate changed cases in LangSmith; adjust prompts or model parameters; update golden dataset if policy changed |

---

## 14. Production Readiness Checklist

### Network and access
- [x] All application pods in private subnets (no public IPs)
- [x] RDS and Redis in isolated subnets (no default route)
- [x] Single ingress point via ALB; no `LoadBalancer` type Services
- [x] Security groups restrict RDS/Redis ingress to EKS cluster SG only
- [x] EKS public API endpoint access restricted to VPN/corp CIDRs in prod (`eks_public_access_cidrs`)

### TLS
- [x] HTTPS only on ALB (port 443; `ssl-redirect: 443` annotation)
- [x] ACM certificate provisioned and attached via Ingress annotation
- [x] ElastiCache `transit_encryption_mode = "required"` (TLS enforced)
- [ ] Internal pod-to-pod traffic is plain HTTP inside the VPC **(acceptable — private subnet; mTLS would require a service mesh)**

### IAM and secrets
- [x] IRSA — no node-level IAM for application permissions
- [x] No static AWS credentials in code, environment, or CI (OIDC everywhere)
- [x] Each service account has its own scoped IAM role
- [x] Secrets Manager rotation (30-day Lambda rotation for DB credentials)
- [x] External Secrets Operator syncs secrets; Reloader triggers rolling restarts on rotation
- [x] KMS customer-managed key for EKS secrets, RDS, ElastiCache, S3

### Data protection
- [x] RDS deletion protection enabled
- [x] RDS automated backups: 30 days (prod), 7 days (dev/staging)
- [x] S3 versioning enabled on both buckets
- [x] S3 public access blocked on both buckets
- [x] Terraform state bucket: versioning + Object Lock (COMPLIANCE, 90-day retention) + DynamoDB lock
- [ ] RDS Multi-AZ **(required for prod — `db_multi_az = true` must be set at apply time)**
- [ ] Point-in-time recovery tested **(assumed — not validated in CI)**

### Observability
- [x] Prometheus metrics on all services (`/metrics` endpoint)
- [x] Grafana dashboard committed to repository (deployed on first Helm install)
- [x] Structured JSON logs with `trace_id`, `run_id`, `application_id` on every line
- [x] LangSmith traces for every LangGraph workflow run
- [x] Sensitive fields masked in LangSmith callback before transmission
- [ ] AlertManager rules for human review rate > 20% and queue depth > threshold **(rules file present; alertmanager receiver configuration is environment-specific)**
- [ ] Log aggregation (Loki / CloudWatch Logs Insights) **(assumed — stdout collection not wired in Helm charts)**

### Reliability and scaling
- [x] HPA on all application services (min 2 replicas)
- [x] `maxUnavailable: 0` rolling update strategy (zero-downtime deploys)
- [x] TopologySpreadConstraints — pods spread across AZs
- [x] Liveness and readiness probes on all services
- [x] `terminationGracePeriodSeconds: 30` for graceful drain
- [x] SQLAlchemy `pool_pre_ping=True`, `pool_recycle=3600` (stale connection handling)
- [ ] SQS migration for production queue durability **(Redis is the current gap)**

### CI/CD and quality
- [x] Helm rollback automated on deploy failure
- [x] Post-deploy eval gate (staging) — blocks prod promotion on accuracy/faithfulness regression
- [x] GitHub OIDC federation — no static AWS keys in CI
- [x] 80% unit test coverage gate per service
- [x] Integration tests against real PostgreSQL + Redis in CI

---

## 15. Interview Explanation

### 60-second infrastructure overview

> "The platform runs three services on EKS — an API gateway, a LangGraph agent worker, and a
> document ingestion pipeline. All three live in private subnets with no public IPs. The only
> internet entry point is a single ALB that terminates TLS and routes to the API via path-based
> Ingress rules. The data layer is RDS PostgreSQL with the pgvector extension in isolated subnets —
> no internet route in or out. Terraform provisions the full environment: VPC, EKS, RDS, Redis, S3,
> IAM. Helm deploys the application. GitHub Actions deploys on every merge using OIDC federation —
> no static AWS credentials anywhere."

### 60-second ALB / Ingress / Service / Pod explanation

> "When a request hits the API, it travels: Route 53 → ALB → Kubernetes Ingress → ClusterIP
> Service → Pod. TLS terminates at the ALB using an ACM certificate. I use target-type `ip`
> rather than `instance` — the ALB writes pod IPs directly into the target group and bypasses
> kube-proxy, which reduces latency and eliminates NodePort management. The AWS Load Balancer
> Controller, running in the system node group, watches Ingress resources and provisions the ALB.
> All application Services are ClusterIP — only the Ingress is public. If the ALB Controller
> isn't installed before the app charts deploy, the Ingress resource is created but no ALB is
> provisioned — that's the most common first-deploy failure mode."

### 60-second security explanation

> "Three layers. First, network: pods are in private subnets, data stores are in isolated subnets
> with no internet route, and all inbound traffic goes through the ALB. Second, IAM: I use IRSA —
> each pod has its own Kubernetes ServiceAccount annotated with an IAM role ARN. The EKS OIDC
> provider issues a projected token that the pod exchanges for short-lived AWS credentials. A
> compromised API pod cannot access S3; a compromised agent pod cannot write secrets. Third,
> secrets rotation: Secrets Manager rotates the DB password on a 30-day Lambda schedule; External
> Secrets Operator detects the new version and updates the Kubernetes Secret; stakater/Reloader
> triggers a rolling restart so pods pick up the new credential — zero manual steps, zero
> credential exposure window beyond the rotation interval."

### 60-second observability explanation

> "Two complementary layers. Prometheus answers infrastructure questions: is the service up,
> what's p95 latency, is the human review queue growing. The key quality proxy is the
> `underwriting_human_review_queue_depth` gauge per LOB — when underwriters override more than
> 20% of AI recommendations in a day, the ML team is paged. LangSmith answers AI-quality
> questions: which policy chunks were retrieved, what prompt did the synthesizer receive, was the
> narrative grounded in the retrieved context. To debug any specific assessment, I search logs by
> `application_id` — every log line across every service carries that field. The LangSmith trace
> for the same run shows me the exact LangGraph state at every node. You can reconstruct the
> full lifecycle of any case from intake to decision in under a minute."

### 60-second scaling and failure-mode explanation

> "The API scales horizontally via HPA on CPU — 2 to 10 replicas, 65% CPU target. The agent is
> I/O-bound on LLM and external tool calls, so a queue-depth-based scaler via KEDA would be
> more accurate — that's on the roadmap. The known production gap is the task queue: Redis
> gives at-most-once delivery. In-flight tasks are lost on Redis restart. The SQS migration is
> a transport-layer swap — the payload schema is identical, just `RPUSH`/`BLPOP` replaced by
> `send_message`/`receive_message`. Two failure modes I watch for in prod: IRSA `AccessDenied`
> at pod startup — almost always a trust policy `sub` claim mismatch between the ServiceAccount
> name and the IAM role's condition; and the ALB Controller not installed before app chart deploy,
> which leaves the Ingress with no address — a silent failure that needs `kubectl describe ingress`
> to diagnose."
