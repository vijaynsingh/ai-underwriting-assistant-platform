# ADR-006 — Multi-Cloud Reference Architecture: AWS and Azure as Parallel Tracks

**Status:** Accepted  
**Date:** 2024-01  
**Deciders:** Platform Architecture

---

## Context

Enterprise insurance customers have existing cloud commitments on either AWS or Azure. A platform
that is deployable on only one cloud limits the addressable customer base. The architecture
decision was how to support both clouds without forking the application code.

---

## Decision

**Single application codebase; two parallel infrastructure tracks:**

| Layer | AWS | Azure |
|---|---|---|
| Kubernetes | EKS | AKS |
| Ingress | AWS Load Balancer Controller + ALB | Application Gateway Ingress Controller (AGIC) |
| Identity | IRSA (IAM Roles for Service Accounts) | Workload Identity (Azure AD federated credentials) |
| Secrets | AWS Secrets Manager + External Secrets Operator | Azure Key Vault + Azure Key Vault Provider for CSI Driver |
| Container registry | ECR | ACR (Premium) |
| Queue | SQS (production) / Redis (local + K8s) | Azure Service Bus (production) / Redis (local + K8s) |
| Object storage | S3 | Azure Blob Storage |

**Application code is cloud-agnostic.** All cloud-specific configuration is injected via
environment variables. No cloud SDK calls inside application code — cloud dependencies live
only in Terraform modules and Helm values files.

---

## Alternatives Considered

| Option | Description | Why Rejected |
|---|---|---|
| AWS only | Single cloud, full AWS native services | Limits to AWS-committed customers; Azure enterprise segment is significant |
| Abstraction layer | Single interface over both clouds | Adds significant complexity; the abstraction would leak for services with meaningful behavioral differences (SQS vs Service Bus) |
| Separate codebases | Fork and maintain two repos | Maintenance cost doubles; drift is inevitable |

---

## Consequences

**Positive:**
- Application code requires no changes between cloud deployments
- Helm values files and Terraform modules are the only cloud-specific artifacts
- Local development works identically across both tracks via docker-compose

**Negative:**
- Terraform modules must be maintained for both clouds (not shared)
- Testing both deployment tracks in CI doubles infra pipeline time
- Team must understand both AWS IAM/IRSA and Azure Workload Identity models
