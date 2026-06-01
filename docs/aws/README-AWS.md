# README-AWS.md — AWS Deployment Quickstart

> AWS-specific deployment guide for the AI Underwriting Assistant Platform.
> For local development (both tracks): see [README.md](README.md).
> For Azure deployment: see [README-AZURE.md](README-AZURE.md).

---

## AWS Stack at a Glance

| Component | AWS Service |
|---|---|
| Kubernetes | EKS (managed control plane) |
| Container registry | ECR |
| Secrets | AWS Secrets Manager |
| Object storage | S3 |
| Task queue (prod) | SQS |
| Pod identity | IRSA (IAM Roles for Service Accounts) |
| Ingress | ALB + AWS Load Balancer Controller |
| TLS | ACM (auto-managed via ALB) |
| Infrastructure as code | `infra/terraform-aws/` |
| Helm values | `helm/values/aws-{env}.yaml` |
| CI/CD | `app-deploy-aws.yml`, `infra-plan-aws.yml`, `infra-apply-aws.yml` |

---

## Prerequisites

```bash
# AWS CLI
brew install awscli
aws configure   # or use AWS SSO

# kubectl
brew install kubectl

# Helm
brew install helm

# Terraform
brew install terraform
```

---

## 1. Provision AWS Infrastructure

```bash
cd infra/terraform-aws

# Initialize state backend (S3 + DynamoDB)
terraform init \
  -backend-config="bucket={org}-tfstate-{account_id}" \
  -backend-config="key=staging/underwriting-platform.tfstate" \
  -backend-config="region=us-east-1" \
  -backend-config="encrypt=true" \
  -backend-config="dynamodb_table=terraform-state-locks" \
  -backend-config="kms_key_id=alias/terraform-state"

# Review
terraform plan -var-file="environments/staging.tfvars"

# Apply (creates VPC, EKS, RDS, ElastiCache, S3, ECR, IAM/IRSA)
terraform apply -var-file="environments/staging.tfvars"

# Capture outputs
EKS_CLUSTER=$(terraform output -raw cluster_name)
AWS_REGION="us-east-1"
ECR_REGISTRY=$(terraform output -raw ecr_registry_url)
```

**What Terraform creates:**

| Module | Resources |
|---|---|
| `modules/network` | VPC, 3 subnet tiers (public/private/isolated), NAT Gateway, Internet Gateway |
| `modules/eks` | EKS cluster, system + application node groups, OIDC provider for IRSA |
| `modules/security` | IRSA roles (per service), External Secrets role, ALB Controller role |
| `modules/data` | RDS PostgreSQL 16 + pgvector, ElastiCache Redis, S3 (documents + audit), ECR |

---

## 2. Configure kubectl

```bash
aws eks update-kubeconfig \
  --region "$AWS_REGION" \
  --name "$EKS_CLUSTER"

kubectl get nodes   # verify
```

---

## 3. Install Cluster Add-ons

```bash
# External Secrets Operator (Secrets Manager → K8s Secrets)
helm repo add external-secrets https://charts.external-secrets.io
helm upgrade --install external-secrets external-secrets/external-secrets \
  --namespace external-secrets --create-namespace --set installCRDs=true

# AWS Load Balancer Controller (provisions ALB from Ingress resources)
helm repo add eks https://aws.github.io/eks-charts
helm upgrade --install aws-load-balancer-controller eks/aws-load-balancer-controller \
  --namespace kube-system \
  --set clusterName="$EKS_CLUSTER" \
  --set serviceAccount.annotations."eks\.amazonaws\.com/role-arn"="$(terraform output -raw alb_controller_role_arn)"

# stakater/Reloader (rolling restart on Secret changes)
helm repo add stakater https://stakater.github.io/stakater-charts
helm upgrade --install reloader stakater/reloader --namespace kube-system

# Prometheus Operator
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm upgrade --install kube-prometheus-stack prometheus-community/kube-prometheus-stack \
  --namespace monitoring --create-namespace \
  --values observability/prometheus-values.yaml
```

---

## 4. Load Secrets into AWS Secrets Manager

```bash
ENV="staging"
PREFIX="production/underwriting/${ENV}"

aws secretsmanager create-secret \
  --name "${PREFIX}/shared" \
  --secret-string '{
    "openai_api_key": "sk-...",
    "langsmith_api_key": "ls__...",
    "okta_domain": "https://yourorg.okta.com",
    "okta_audience": "api://underwriting",
    "okta_jwks_uri": "https://yourorg.okta.com/oauth2/v1/keys"
  }'

# Database credentials (Terraform creates RDS; grab password from Secrets Manager rotation)
aws secretsmanager create-secret \
  --name "${PREFIX}/database" \
  --secret-string "{\"url\": \"postgresql+asyncpg://underwriting:PASSWORD@$(terraform output -raw rds_endpoint):5432/underwriting\"}"
```

---

## 5. Run Database Migrations

```bash
IMAGE_TAG="latest"   # or git SHA

kubectl run db-migrate \
  --image="${ECR_REGISTRY}/underwriting-api:${IMAGE_TAG}" \
  --restart=Never \
  --namespace=underwriting \
  --env="DATABASE_URL=$(aws secretsmanager get-secret-value \
    --secret-id "${PREFIX}/database" \
    --query SecretString --output text | jq -r .url)" \
  --command -- python -m alembic upgrade head

kubectl logs db-migrate -n underwriting -f
kubectl delete pod db-migrate -n underwriting
```

---

## 6. Deploy with Helm

```bash
IMAGE_TAG="${GITHUB_SHA:-latest}"

for SERVICE in underwriting-api underwriting-agent document-ingestion; do
  helm upgrade --install "$SERVICE" helm/charts/$SERVICE \
    --namespace underwriting \
    --create-namespace \
    --values helm/values/aws-staging.yaml \
    --set image.tag="${IMAGE_TAG}" \
    --wait \
    --timeout 5m
done

kubectl get pods -n underwriting
kubectl get ingress -n underwriting   # shows ALB DNS name
```

---

## 7. Ingest Policy Documents

```bash
# Upload to S3
aws s3 cp data/sample_docs/term_life_guidelines_2024.txt \
  s3://underwriting-documents-staging/term-life-guidelines-2024.txt

# Trigger ingestion
ALB_DNS=$(kubectl get ingress -n underwriting underwriting-ingress \
  -o jsonpath='{.status.loadBalancer.ingress[0].hostname}')

curl -s -X POST "https://${ALB_DNS}/v1/documents/ingest" \
  -H "Content-Type: application/json" \
  -H "X-Dev-User: underwriter" \
  -d '{"s3_key": "term-life-guidelines-2024.txt", "line_of_business": "term_life"}'
```

---

## 8. Submit a Sample Assessment

```bash
# Submit
curl -s -X POST "https://${ALB_DNS}/v1/applications" \
  -H "Content-Type: application/json" \
  -H "X-Dev-User: underwriter" \
  -d @data/sample_application.json | jq .

# Poll for result
ASSESSMENT_ID="<id from response>"
curl -s "https://${ALB_DNS}/v1/applications/${ASSESSMENT_ID}/assessment" \
  -H "X-Dev-User: underwriter" | jq '.recommendation, .confidence_score'
```

---

## 9. CI/CD Setup — GitHub Secrets Required

| Secret | Value |
|---|---|
| `AWS_ACCOUNT_ID` | 12-digit AWS account ID |
| `TF_STATE_BUCKET` | S3 bucket name for Terraform state |
| `OPENAI_API_KEY` | Required for post-deploy evals (LLM-as-judge) |
| `LANGSMITH_API_KEY` | Required for eval experiment tracking |

**GitHub Actions OIDC trust policy** (set in IAM, not in GitHub):
```json
{
  "Condition": {
    "StringLike": {
      "token.actions.githubusercontent.com:sub": "repo:{ORG}/{REPO}:environment:staging"
    }
  }
}
```

No static AWS access keys in GitHub Secrets — OIDC federation only.

Pipeline files:
- `app-ci.yml` — shared; cloud-agnostic (no AWS credentials)
- `app-deploy-aws.yml` — ECR push, EKS Helm deploy, eval gate, rollback
- `infra-plan-aws.yml` — Terraform plan on PRs touching `infra/terraform-aws/`
- `infra-apply-aws.yml` — Terraform apply on merge to main

See [CICD-AWS.md](CICD-AWS.md) for the full pipeline walkthrough.

---

## 10. Rollback

```bash
# Automatic via app-deploy-aws.yml on eval failure
# Manual:
helm rollback underwriting-api --namespace underwriting
helm rollback underwriting-agent --namespace underwriting
helm rollback document-ingestion --namespace underwriting
```

---

## 11. Observability

| URL | What it shows |
|---|---|
| `http://localhost:3000` (port-forward) | Grafana dashboard (18 panels) |
| `http://localhost:9090` (port-forward) | Prometheus metrics |
| `smith.langchain.com` | LangSmith traces — project `staging-underwriting-agent` |
| AWS CloudWatch | ALB access logs, EKS node metrics |

```bash
# Port-forward Grafana
kubectl port-forward svc/kube-prometheus-stack-grafana 3000:80 -n monitoring

# Port-forward Prometheus
kubectl port-forward svc/kube-prometheus-stack-prometheus 9090:9090 -n monitoring
```

---

## 12. AWS Troubleshooting

### Pod cannot access Secrets Manager (IRSA)
```bash
# Check IRSA annotation on ServiceAccount
kubectl describe serviceaccount underwriting-api -n underwriting
# Should show: eks.amazonaws.com/role-arn annotation

# Test from a debug pod
kubectl run aws-test --image=amazon/aws-cli --restart=Never -n underwriting \
  --command -- aws secretsmanager get-secret-value \
    --secret-id production/underwriting/staging/shared
```

### ALB not provisioned after Ingress created
```bash
# Check AWS LB Controller is running
kubectl get pods -n kube-system | grep aws-load-balancer-controller

# Check controller logs for errors
kubectl logs -n kube-system deployment/aws-load-balancer-controller
```

### RDS connection refused
```bash
# Check security group allows EKS → RDS on port 5432
aws ec2 describe-security-groups \
  --filters "Name=group-name,Values=underwriting-rds-sg" \
  --query 'SecurityGroups[].IpPermissions'
```

### EKS nodes not joining
```bash
# Check node group status
aws eks describe-nodegroup \
  --cluster-name "$EKS_CLUSTER" \
  --nodegroup-name application
```

---

## 13. Production Readiness Checklist (AWS)

- [ ] EKS cluster in 3 AZs with multi-AZ node groups
- [ ] RDS Multi-AZ enabled for staging + prod
- [ ] ElastiCache Redis with Multi-AZ and automatic failover
- [ ] IRSA roles created and annotations correct on all ServiceAccounts
- [ ] External Secrets Operator ClusterSecretStore installed and healthy
- [ ] ALB Controller running and ALB provisioned for Ingress
- [ ] ACM certificate attached to ALB (TLS on port 443)
- [ ] WAF WebACL with `AWSManagedRulesCommonRuleSet` attached to ALB
- [ ] SQS queue (at-least-once delivery) replacing Redis for production task queue
- [ ] S3 buckets with versioning + Object Lock (COMPLIANCE mode, 90-day retention) on audit bucket
- [ ] Terraform state S3 bucket with Object Lock + DynamoDB lock table
- [ ] GitHub Actions OIDC trust policies scoped to exact repo + branch
- [ ] `infra-apply-aws.yml` requires manual approval for prod environment
- [ ] Pod Disruption Budgets set (maxUnavailable: 1) for all services
- [ ] HPA configured for `underwriting-api` (min: 2, max: 10)

---

## Further Reading

| Document | Purpose |
|---|---|
| [INFRASTRUCTURE-AWS.md](INFRASTRUCTURE-AWS.md) | Full AWS architecture: VPC, EKS, IRSA, ALB, Secrets Manager, S3 |
| [DEPLOYMENT-AWS.md](DEPLOYMENT-AWS.md) | Detailed deploy, test, debug, and validate guide |
| [CICD-AWS.md](CICD-AWS.md) | CI/CD pipeline walkthrough, eval gate, rollback, security model |
| [DESIGN-AWS.md](DESIGN-AWS.md) | System design: LangGraph workflow, RAG, API, reliability, evaluation |
