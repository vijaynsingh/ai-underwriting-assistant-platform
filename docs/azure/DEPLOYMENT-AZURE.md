# DEPLOYMENT-AZURE.md — Life Insurance Underwriter Assistant Platform

> Azure deployment guide. The local development workflow is identical to the AWS track
> (`DEPLOYMENT-AWS.md`) — both use the same `docker-compose.yml`. This document covers
> Azure-specific provisioning, deployment, and operations.

---

## 1. Overview: What Changes vs AWS

| Step | AWS track | Azure track |
|---|---|---|
| Container registry | ECR | ACR (Azure Container Registry) |
| Kubernetes cluster | EKS | AKS |
| Secrets | AWS Secrets Manager | Azure Key Vault |
| Object storage | S3 | Azure Blob Storage |
| Task queue (prod) | SQS | Azure Service Bus |
| TLS certificates | ACM (auto-managed by ALB) | cert-manager + Let's Encrypt |
| Infrastructure state | S3 + DynamoDB | Azure Storage Account |
| CI/CD credentials | GitHub OIDC → IAM Role | GitHub OIDC → Azure Service Principal |
| Helm values | `helm/values/aws-{env}.yaml` | `helm/values/azure-{env}.yaml` |
| Infra pipeline | `infra-plan-aws.yml` / `infra-apply-aws.yml` | `infra-plan-azure.yml` / `infra-apply-azure.yml` |
| App deploy pipeline | `app-deploy-aws.yml` | `app-deploy-azure.yml` |

Local development (`docker compose up`) is cloud-agnostic and unchanged.

---

## 2. Prerequisites

### Azure CLI and Tools

```bash
# Azure CLI
brew install azure-cli
az login

# kubectl (if not already installed)
brew install kubectl

# Helm
brew install helm

# Terraform
brew install terraform
```

### Azure Subscription Requirements

- An Azure subscription with Owner or Contributor role
- Azure AD permissions to create Service Principals and Managed Identities
- Resource providers registered:
  ```bash
  az provider register --namespace Microsoft.ContainerService     # AKS
  az provider register --namespace Microsoft.DBforPostgreSQL      # PostgreSQL Flexible
  az provider register --namespace Microsoft.Cache                # Redis
  az provider register --namespace Microsoft.Storage              # Blob Storage
  az provider register --namespace Microsoft.KeyVault             # Key Vault
  az provider register --namespace Microsoft.ServiceBus           # Service Bus
  az provider register --namespace Microsoft.ContainerRegistry    # ACR
  az provider register --namespace Microsoft.Network              # VNet, App Gateway
  ```

---

## 3. One-Time Azure Setup

### 3.1 Create Terraform State Backend

```bash
# Set variables
AZURE_SUBSCRIPTION_ID=$(az account show --query id -o tsv)
ORG_PREFIX="underwriting"           # change to your org prefix
LOCATION="eastus"

# Create resource group for Terraform state
az group create \
  --name "${ORG_PREFIX}-tfstate-rg" \
  --location "$LOCATION"

# Create storage account for state (name must be globally unique, 3-24 chars, lowercase)
STATE_ACCOUNT="${ORG_PREFIX}tfstate$(echo $AZURE_SUBSCRIPTION_ID | tr -d '-' | cut -c1-8)"
az storage account create \
  --name "$STATE_ACCOUNT" \
  --resource-group "${ORG_PREFIX}-tfstate-rg" \
  --location "$LOCATION" \
  --sku Standard_LRS \
  --kind StorageV2 \
  --min-tls-version TLS1_2 \
  --allow-blob-public-access false \
  --enable-hierarchical-namespace false

# Enable versioning and soft-delete (equivalent to S3 Object Lock)
az storage account blob-service-properties update \
  --account-name "$STATE_ACCOUNT" \
  --resource-group "${ORG_PREFIX}-tfstate-rg" \
  --enable-versioning true \
  --delete-retention-days 90

# Create container
az storage container create \
  --name "tfstate" \
  --account-name "$STATE_ACCOUNT"

echo "State backend storage account: $STATE_ACCOUNT"
```

### 3.2 Create GitHub Actions Service Principal

```bash
# One service principal per environment (dev, staging, prod)
ENV="staging"   # repeat for dev and prod

SP_NAME="underwriting-github-actions-${ENV}"
SUBSCRIPTION_ID=$(az account show --query id -o tsv)
RESOURCE_GROUP="underwriting-${ENV}-rg"

# Create the Service Principal
SP=$(az ad sp create-for-rbac \
  --name "$SP_NAME" \
  --role Contributor \
  --scopes "/subscriptions/${SUBSCRIPTION_ID}/resourceGroups/${RESOURCE_GROUP}" \
  --json-auth)

CLIENT_ID=$(echo $SP | jq -r .clientId)
TENANT_ID=$(echo $SP | jq -r .tenantId)

echo "CLIENT_ID: $CLIENT_ID"
echo "TENANT_ID: $TENANT_ID"
# Do NOT store the client secret — we use OIDC Federated Identity instead

# Add Federated Identity Credential for GitHub Actions (OIDC — no secret needed)
az ad app federated-credential create \
  --id "$CLIENT_ID" \
  --parameters "{
    \"name\": \"github-actions-${ENV}\",
    \"issuer\": \"https://token.actions.githubusercontent.com\",
    \"subject\": \"repo:{YOUR_ORG}/{YOUR_REPO}:environment:${ENV}\",
    \"audiences\": [\"api://AzureADTokenExchange\"]
  }"

# Store CLIENT_ID, TENANT_ID, SUBSCRIPTION_ID as GitHub Secrets
# (no client secret — OIDC is credential-free)
# GitHub Secrets to set:
#   AZURE_CLIENT_ID_{ENV_UPPER}
#   AZURE_TENANT_ID
#   AZURE_SUBSCRIPTION_ID
```

### 3.3 Grant ACR Push Permission to GitHub Actions SP

```bash
ACR_NAME="underwriting${ENV}acr"   # set after Terraform creates ACR

az role assignment create \
  --assignee "$CLIENT_ID" \
  --role AcrPush \
  --scope "/subscriptions/${SUBSCRIPTION_ID}/resourceGroups/${RESOURCE_GROUP}/providers/Microsoft.ContainerRegistry/registries/${ACR_NAME}"
```

---

## 4. Provision Infrastructure (Terraform)

```bash
cd infra/terraform-azure

# Initialize backend for the target environment
terraform init \
  -backend-config="resource_group_name=${ORG_PREFIX}-tfstate-rg" \
  -backend-config="storage_account_name=${STATE_ACCOUNT}" \
  -backend-config="container_name=tfstate" \
  -backend-config="key=${ENV}/underwriting-platform.tfstate"

# Review plan
terraform plan -var-file="environments/${ENV}.tfvars"

# Apply (creates VNet, AKS, PostgreSQL Flexible, Redis, Blob Storage, ACR, Key Vault, Service Bus)
terraform apply -var-file="environments/${ENV}.tfvars"

# Capture outputs
AKS_CLUSTER=$(terraform output -raw aks_cluster_name)
RESOURCE_GROUP=$(terraform output -raw resource_group_name)
ACR_LOGIN_SERVER=$(terraform output -raw acr_login_server)
PG_HOST=$(terraform output -raw postgres_fqdn)
REDIS_HOST=$(terraform output -raw redis_hostname)
KEY_VAULT_URI=$(terraform output -raw key_vault_uri)
SERVICE_BUS_NAMESPACE=$(terraform output -raw service_bus_namespace)
```

**What Terraform creates:**

| Module | Resources |
|---|---|
| `modules/network` | VNet, 3 subnets, NSGs, NAT Gateway, public IP |
| `modules/aks` | AKS cluster, system + application node pools, AGIC add-on, Container Insights |
| `modules/security` | User-Assigned Managed Identities (per service), Key Vault, Federated Identity Credentials |
| `modules/data` | PostgreSQL Flexible Server, Azure Cache for Redis, Blob Storage account + containers, ACR, Service Bus namespace + queue |

---

## 5. Configure kubectl for AKS

```bash
az aks get-credentials \
  --resource-group "$RESOURCE_GROUP" \
  --name "$AKS_CLUSTER" \
  --overwrite-existing

kubectl get nodes   # verify cluster connectivity
```

---

## 6. Install Cluster Add-ons

These are installed once after the AKS cluster is provisioned. The AGIC and cert-manager
add-ons may be deployed via Terraform (AKS add-on API) or Helm — Helm gives more version
control.

```bash
# External Secrets Operator (syncs Key Vault → K8s Secrets)
helm repo add external-secrets https://charts.external-secrets.io
helm upgrade --install external-secrets external-secrets/external-secrets \
  --namespace external-secrets --create-namespace \
  --set installCRDs=true

# cert-manager (TLS certificate management via Let's Encrypt)
helm repo add jetstack https://charts.jetstack.io
helm upgrade --install cert-manager jetstack/cert-manager \
  --namespace cert-manager --create-namespace \
  --set installCRDs=true

# stakater/Reloader (rolling restart on Secret changes)
helm repo add stakater https://stakater.github.io/stakater-charts
helm upgrade --install reloader stakater/reloader \
  --namespace kube-system

# Prometheus Operator (in-cluster metrics)
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm upgrade --install kube-prometheus-stack prometheus-community/kube-prometheus-stack \
  --namespace monitoring --create-namespace \
  --values observability/prometheus-values.yaml
```

---

## 7. Load Secrets into Azure Key Vault

```bash
KEY_VAULT_NAME="underwriting-${ENV}-kv"

# Database credentials (Terraform creates the PostgreSQL server; grab the password from Terraform output)
az keyvault secret set \
  --vault-name "$KEY_VAULT_NAME" \
  --name "database--url" \
  --value "postgresql+asyncpg://underwriting:${DB_PASSWORD}@${PG_HOST}:5432/underwriting"

# OpenAI API key (embeddings + LLM synthesis)
az keyvault secret set \
  --vault-name "$KEY_VAULT_NAME" \
  --name "openai--api-key" \
  --value "sk-..."

# LangSmith API key
az keyvault secret set \
  --vault-name "$KEY_VAULT_NAME" \
  --name "langsmith--api-key" \
  --value "ls__..."

# Okta configuration
az keyvault secret set --vault-name "$KEY_VAULT_NAME" --name "okta--domain"    --value "https://yourorg.okta.com"
az keyvault secret set --vault-name "$KEY_VAULT_NAME" --name "okta--audience"  --value "api://underwriting"
az keyvault secret set --vault-name "$KEY_VAULT_NAME" --name "okta--jwks-uri"  --value "https://yourorg.okta.com/oauth2/v1/keys"

# Service Bus connection string (from Terraform output)
az keyvault secret set \
  --vault-name "$KEY_VAULT_NAME" \
  --name "service-bus--connection-string" \
  --value "$(terraform output -raw service_bus_connection_string)"

# Redis connection string
az keyvault secret set \
  --vault-name "$KEY_VAULT_NAME" \
  --name "redis--url" \
  --value "rediss://:${REDIS_KEY}@${REDIS_HOST}:6380/0"
```

---

## 8. Configure External Secrets Operator for Azure Key Vault

Create a `SecretStore` resource that tells External Secrets Operator how to reach Key Vault:

```yaml
# k8s/external-secrets/azure-secret-store.yaml
apiVersion: external-secrets.io/v1beta1
kind: SecretStore
metadata:
  name: azure-key-vault
  namespace: underwriting
spec:
  provider:
    azurekv:
      authType: WorkloadIdentity
      vaultUrl: "https://underwriting-staging-kv.vault.azure.net"
      serviceAccountRef:
        name: external-secrets-operator
```

```yaml
# k8s/external-secrets/underwriting-secrets.yaml
apiVersion: external-secrets.io/v1beta1
kind: ExternalSecret
metadata:
  name: underwriting-secrets
  namespace: underwriting
spec:
  refreshInterval: 60s
  secretStoreRef:
    name: azure-key-vault
    kind: SecretStore
  target:
    name: underwriting-secrets
    creationPolicy: Owner
  data:
    - secretKey: DATABASE_URL
      remoteRef:
        key: database--url
    - secretKey: OPENAI_API_KEY
      remoteRef:
        key: openai--api-key
    - secretKey: LANGSMITH_API_KEY
      remoteRef:
        key: langsmith--api-key
    - secretKey: AZURE_SERVICE_BUS_CONNECTION_STRING
      remoteRef:
        key: service-bus--connection-string
    - secretKey: REDIS_URL
      remoteRef:
        key: redis--url
```

```bash
kubectl apply -f k8s/external-secrets/
kubectl get externalsecret -n underwriting   # should show READY=True
```

---

## 9. Run Database Migrations

```bash
# Get AKS credentials (if not already set)
az aks get-credentials --resource-group "$RESOURCE_GROUP" --name "$AKS_CLUSTER"

# Run migrations via a one-off Kubernetes Job (same pattern as AWS track)
kubectl run db-migrate \
  --image="${ACR_LOGIN_SERVER}/underwriting-api:${IMAGE_TAG}" \
  --restart=Never \
  --namespace=underwriting \
  --env="DATABASE_URL=${DATABASE_URL}" \
  --command -- python -m alembic upgrade head

kubectl logs db-migrate -n underwriting
kubectl delete pod db-migrate -n underwriting
```

---

## 10. Deploy Application with Helm

```bash
IMAGE_TAG="1.0.0"   # or the git SHA from CI

# Deploy all three services
for SERVICE in underwriting-api underwriting-agent document-ingestion; do
  helm upgrade --install "$SERVICE" helm/charts/$SERVICE \
    --namespace underwriting \
    --create-namespace \
    --values helm/values/azure-${ENV}.yaml \
    --set image.tag="${IMAGE_TAG}" \
    --wait \
    --timeout 5m
done

# Verify
kubectl get pods -n underwriting
kubectl get ingress -n underwriting
```

**Expected output:**
```
NAME                                READY   STATUS    RESTARTS
underwriting-api-xxx                1/1     Running   0
underwriting-agent-xxx              1/1     Running   0
document-ingestion-xxx              1/1     Running   0
```

---

## 11. Ingest Policy Documents

Ingestion uses Azure Blob Storage instead of S3. The `document-ingestion` service
automatically detects the cloud provider from environment variables:

```bash
# Upload a policy document to Azure Blob Storage
az storage blob upload \
  --account-name "$AZURE_STORAGE_ACCOUNT_NAME" \
  --container-name "documents" \
  --name "term-life-guidelines-2024.pdf" \
  --file "data/sample_docs/term_life_guidelines_2024.txt" \
  --overwrite

# Trigger ingestion via API (same endpoint as AWS track)
curl -s -X POST "https://api.underwriting.{domain}/v1/documents/ingest" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $(az account get-access-token --query accessToken -o tsv)" \
  -d '{"blob_name": "term-life-guidelines-2024.pdf", "line_of_business": "term_life"}'
```

---

## 12. Health Checks and Smoke Test

```bash
API_URL="https://api.underwriting.{domain}"

# Health check
curl -s "$API_URL/health" | jq .

# Submit a sample assessment (same as AWS track)
curl -s -X POST "$API_URL/v1/underwriting/submit" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer {okta_token}" \
  -d @data/sample_application.json | jq .

# Poll for result
ASSESSMENT_ID="<id from submit response>"
curl -s "$API_URL/v1/underwriting/status/$ASSESSMENT_ID" \
  -H "Authorization: Bearer {okta_token}" | jq .recommendation
```

---

## 13. CI/CD Pipeline Setup (Azure Track)

### Required GitHub Secrets

| Secret | Value |
|---|---|
| `AZURE_CLIENT_ID_DEV` | Service Principal client ID for dev |
| `AZURE_CLIENT_ID_STAGING` | Service Principal client ID for staging |
| `AZURE_CLIENT_ID_PROD` | Service Principal client ID for prod |
| `AZURE_TENANT_ID` | Azure AD tenant ID (shared across envs) |
| `AZURE_SUBSCRIPTION_ID` | Azure subscription ID |
| `ACR_LOGIN_SERVER` | `underwriting{env}.azurecr.io` |
| `AKS_CLUSTER_NAME_STAGING` | AKS cluster name for staging |
| `AKS_RESOURCE_GROUP_STAGING` | Resource group for staging AKS |
| `AZURE_TF_STATE_STORAGE_ACCOUNT` | Storage account name for Terraform state |
| `OPENAI_API_KEY` | Required for faithfulness LLM-as-judge in CI evals |
| `LANGSMITH_API_KEY` | Required for eval experiment tracking |

### Pipeline Files

```
.github/workflows/
  app-ci.yml               ← shared (cloud-agnostic lint/test/build)
  app-deploy-azure.yml     ← ACR push + AKS Helm deploy + eval gate
  infra-plan-azure.yml     ← Terraform plan on PRs touching infra/terraform-azure/
  infra-apply-azure.yml    ← Terraform apply on merge to main
```

See [CICD-AZURE.md](CICD-AZURE.md) for the full pipeline walkthrough.

---

## 14. Rollback

```bash
# Helm rollback — same command as AWS track
helm rollback underwriting-api --namespace underwriting
helm rollback underwriting-agent --namespace underwriting
helm rollback document-ingestion --namespace underwriting

# Verify rollback
kubectl rollout status deployment/underwriting-api -n underwriting
```

**Helm history:**
```bash
helm history underwriting-api --namespace underwriting
```

---

## 15. Troubleshooting

### Pod cannot reach Azure Key Vault

```bash
# Check Workload Identity annotation on the pod's ServiceAccount
kubectl describe serviceaccount underwriting-api -n underwriting
# Should show: azure.workload.identity/client-id annotation

# Check External Secrets status
kubectl describe externalsecret underwriting-secrets -n underwriting
# Look for: Status.Conditions — Ready=True
```

### Application Gateway returns 502

```bash
# Check AGIC is running
kubectl get pods -n kube-system | grep agic

# Check Application Gateway backend health in Azure Portal
az network application-gateway show-backend-health \
  --resource-group "$RESOURCE_GROUP" \
  --name "underwriting-${ENV}-appgw"

# Check pod readiness
kubectl get pods -n underwriting
kubectl describe pod underwriting-api-xxx -n underwriting
```

### PostgreSQL connection refused

```bash
# Verify private DNS zone resolves within VNet
kubectl run dns-test --image=busybox --restart=Never -n underwriting \
  --command -- nslookup {pg-server-name}.postgres.database.azure.com
kubectl delete pod dns-test -n underwriting

# Check NSG rules allow AKS subnet → data subnet on port 5432
az network nsg rule list \
  --resource-group "$RESOURCE_GROUP" \
  --nsg-name "underwriting-${ENV}-data-nsg" \
  --output table
```

### Redis SSL connection error

Azure Cache for Redis requires TLS on port 6380 (not plain 6379 like local dev).
Ensure `REDIS_URL` uses `rediss://` (double-s) scheme and port 6380:
```
REDIS_URL=rediss://:PASSWORD@HOST:6380/0
```

### OpenAI quota exceeded (429)

Same as the AWS track — add billing credits at `platform.openai.com/settings/billing`.
Not cloud-specific.

---

## 16. Production Readiness Checklist (Azure)

- [ ] AKS cluster created with zone-redundant node pools (`--zones 1 2 3`)
- [ ] PostgreSQL Flexible Server with zone-redundant HA standby enabled
- [ ] Azure Cache for Redis Premium tier with geo-replication enabled
- [ ] Key Vault soft-delete and purge protection enabled
- [ ] All Key Vault secrets loaded (database, OpenAI, LangSmith, Okta, Service Bus, Redis)
- [ ] External Secrets Operator configured — `ExternalSecret` shows Ready=True
- [ ] Managed Identities created with least-privilege Key Vault + Blob Storage roles
- [ ] Federated Identity Credentials set on GitHub Actions Service Principals (no client secrets)
- [ ] ACR Premium SKU with private endpoint enabled, public access disabled
- [ ] Azure Service Bus DLQ alerts configured in Azure Monitor
- [ ] cert-manager ClusterIssuer created pointing to Let's Encrypt production
- [ ] Application Gateway WAF policy enabled in Prevention mode
- [ ] Azure Monitor Container Insights enabled on AKS cluster
- [ ] Log Analytics Workspace receiving structured JSON logs
- [ ] Terraform state in Azure Storage with versioning + soft-delete enabled
- [ ] `infra-apply-azure.yml` requires manual approval for prod environment
- [ ] Blob Storage containers have immutability policy on `audit` container (90 days)
- [ ] Pod Disruption Budgets set for all three services (maxUnavailable: 1)
- [ ] Horizontal Pod Autoscaler configured for `underwriting-api` (min: 2, max: 10)

---

## 17. Azure vs AWS Deployment — Interview Reference

> "The Azure deployment track is architecturally parallel to AWS — same application code,
> same Helm charts, same CI test pipeline. The three infrastructure substitutions that matter
> most in a regulated environment are: AKS Workload Identity instead of IRSA for pod-level
> least privilege; Azure Key Vault instead of Secrets Manager + KMS (one service handles both);
> and AGIC + Application Gateway instead of the AWS Load Balancer Controller + ALB, which gives
> us native WAF integration required for a PCI/HIPAA-adjacent insurance platform.
> The Helm deploy command is identical: `helm upgrade --install` — only the `--values` file
> changes from `helm/values/aws-staging.yaml` to `helm/values/azure-staging.yaml`.
> Both clouds are in active use; we promote independently via separate GitHub Actions pipelines."
