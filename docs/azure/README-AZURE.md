# README-AZURE.md — Azure Deployment Quickstart

> Azure-specific deployment guide for the AI Underwriting Assistant Platform.
> For local development (both tracks): see [README.md](README.md).
> For AWS deployment: see [README-AWS.md](README-AWS.md).

---

## Azure Stack at a Glance

| Component | Azure Service |
|---|---|
| Kubernetes | AKS (managed control plane) |
| Container registry | ACR (Azure Container Registry, Premium) |
| Secrets | Azure Key Vault |
| Object storage | Azure Blob Storage |
| Task queue (prod) | Azure Service Bus Standard |
| Pod identity | AKS Workload Identity (Managed Identity per ServiceAccount) |
| Ingress | Application Gateway + AGIC |
| TLS | cert-manager + Let's Encrypt |
| Infrastructure as code | `infra/terraform-azure/` |
| Helm values | `helm/values/azure-{env}.yaml` |
| CI/CD | `app-deploy-azure.yml`, `infra-plan-azure.yml`, `infra-apply-azure.yml` |

---

## Prerequisites

```bash
# Azure CLI
brew install azure-cli
az login

# kubectl
brew install kubectl

# Helm
brew install helm

# Terraform
brew install terraform

# Register required resource providers (one-time per subscription)
az provider register --namespace Microsoft.ContainerService
az provider register --namespace Microsoft.DBforPostgreSQL
az provider register --namespace Microsoft.Cache
az provider register --namespace Microsoft.Storage
az provider register --namespace Microsoft.KeyVault
az provider register --namespace Microsoft.ServiceBus
az provider register --namespace Microsoft.ContainerRegistry
az provider register --namespace Microsoft.Network
```

---

## 1. One-Time: Create Terraform State Backend

```bash
ORG_PREFIX="underwriting"
LOCATION="eastus"
SUBSCRIPTION_ID=$(az account show --query id -o tsv)

# Resource group for Terraform state
az group create --name "${ORG_PREFIX}-tfstate-rg" --location "$LOCATION"

# Storage account (globally unique name)
STATE_ACCOUNT="${ORG_PREFIX}tfstate$(echo $SUBSCRIPTION_ID | tr -d '-' | cut -c1-8)"
az storage account create \
  --name "$STATE_ACCOUNT" \
  --resource-group "${ORG_PREFIX}-tfstate-rg" \
  --location "$LOCATION" \
  --sku Standard_LRS \
  --min-tls-version TLS1_2 \
  --allow-blob-public-access false

# Enable versioning + soft-delete (equivalent to S3 Object Lock)
az storage account blob-service-properties update \
  --account-name "$STATE_ACCOUNT" \
  --resource-group "${ORG_PREFIX}-tfstate-rg" \
  --enable-versioning true \
  --delete-retention-days 90

az storage container create --name "tfstate" --account-name "$STATE_ACCOUNT"
echo "State backend: $STATE_ACCOUNT"
```

---

## 2. One-Time: Create GitHub Actions Service Principal

```bash
ENV="staging"
RESOURCE_GROUP="underwriting-${ENV}-rg"
CLIENT_ID=$(az ad app create --display-name "underwriting-github-actions-${ENV}" \
  --query appId -o tsv)

# Assign Contributor on resource group
az role assignment create \
  --assignee "$CLIENT_ID" \
  --role Contributor \
  --scope "/subscriptions/${SUBSCRIPTION_ID}/resourceGroups/${RESOURCE_GROUP}"

# Add Federated Identity Credential — OIDC, no client secret
az ad app federated-credential create --id "$CLIENT_ID" --parameters "{
  \"name\": \"github-actions-${ENV}\",
  \"issuer\": \"https://token.actions.githubusercontent.com\",
  \"subject\": \"repo:{YOUR_ORG}/{YOUR_REPO}:environment:${ENV}\",
  \"audiences\": [\"api://AzureADTokenExchange\"]
}"

TENANT_ID=$(az account show --query tenantId -o tsv)
echo "AZURE_CLIENT_ID_${ENV^^}: $CLIENT_ID"
echo "AZURE_TENANT_ID: $TENANT_ID"
echo "AZURE_SUBSCRIPTION_ID: $SUBSCRIPTION_ID"
# Store these as GitHub Secrets (no client secret — OIDC only)
```

---

## 3. Provision Azure Infrastructure

```bash
ENV="staging"

cd infra/terraform-azure

terraform init \
  -backend-config="resource_group_name=${ORG_PREFIX}-tfstate-rg" \
  -backend-config="storage_account_name=${STATE_ACCOUNT}" \
  -backend-config="container_name=tfstate" \
  -backend-config="key=${ENV}/underwriting-platform.tfstate"

terraform plan -var-file="environments/${ENV}.tfvars"
terraform apply -var-file="environments/${ENV}.tfvars"

# Capture outputs
AKS_CLUSTER=$(terraform output -raw aks_cluster_name)
RESOURCE_GROUP=$(terraform output -raw resource_group_name)
ACR_LOGIN_SERVER=$(terraform output -raw acr_login_server)
PG_HOST=$(terraform output -raw postgres_fqdn)
REDIS_HOST=$(terraform output -raw redis_hostname)
KEY_VAULT_NAME=$(terraform output -raw key_vault_name)
SERVICE_BUS_NAMESPACE=$(terraform output -raw service_bus_namespace)
```

**What Terraform creates:**

| Module | Resources |
|---|---|
| `modules/network` | VNet, 3 subnets (public/aks-nodes/data), NSGs, NAT Gateway |
| `modules/aks` | AKS cluster, system + application node pools, OIDC issuer, AGIC add-on |
| `modules/security` | User-Assigned Managed Identities (per service), Key Vault, Federated Identity Credentials |
| `modules/data` | PostgreSQL Flexible Server 16 + pgvector, Azure Cache for Redis, Blob Storage, ACR Premium, Service Bus |

---

## 4. Configure kubectl

```bash
az aks get-credentials \
  --resource-group "$RESOURCE_GROUP" \
  --name "$AKS_CLUSTER" \
  --overwrite-existing

kubectl get nodes   # verify
```

---

## 5. Install Cluster Add-ons

```bash
# External Secrets Operator (Key Vault → K8s Secrets)
helm repo add external-secrets https://charts.external-secrets.io
helm upgrade --install external-secrets external-secrets/external-secrets \
  --namespace external-secrets --create-namespace --set installCRDs=true

# cert-manager (TLS via Let's Encrypt)
helm repo add jetstack https://charts.jetstack.io
helm upgrade --install cert-manager jetstack/cert-manager \
  --namespace cert-manager --create-namespace --set installCRDs=true

# stakater/Reloader (rolling restart on Secret changes)
helm repo add stakater https://stakater.github.io/stakater-charts
helm upgrade --install reloader stakater/reloader --namespace kube-system

# Prometheus Operator
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm upgrade --install kube-prometheus-stack prometheus-community/kube-prometheus-stack \
  --namespace monitoring --create-namespace \
  --values observability/prometheus-values.yaml
```

> **Note:** AGIC is provisioned by Terraform as an AKS add-on (not a separate Helm chart).
> Verify it's running: `kubectl get pods -n kube-system | grep ingress-appgw`

---

## 6. Load Secrets into Azure Key Vault

```bash
# Database connection string
DB_PASSWORD=$(terraform output -raw postgres_admin_password)
az keyvault secret set --vault-name "$KEY_VAULT_NAME" \
  --name "database--url" \
  --value "postgresql+asyncpg://underwriting:${DB_PASSWORD}@${PG_HOST}:5432/underwriting"

# OpenAI API key (embeddings + LLM synthesis)
az keyvault secret set --vault-name "$KEY_VAULT_NAME" \
  --name "openai--api-key" --value "sk-..."

# LangSmith API key
az keyvault secret set --vault-name "$KEY_VAULT_NAME" \
  --name "langsmith--api-key" --value "ls__..."

# Okta
az keyvault secret set --vault-name "$KEY_VAULT_NAME" --name "okta--domain"   --value "https://yourorg.okta.com"
az keyvault secret set --vault-name "$KEY_VAULT_NAME" --name "okta--audience" --value "api://underwriting"
az keyvault secret set --vault-name "$KEY_VAULT_NAME" --name "okta--jwks-uri" --value "https://yourorg.okta.com/oauth2/v1/keys"

# Redis URL (note: TLS port 6380, rediss:// scheme required for Azure Cache)
REDIS_KEY=$(terraform output -raw redis_primary_access_key)
az keyvault secret set --vault-name "$KEY_VAULT_NAME" \
  --name "redis--url" \
  --value "rediss://:${REDIS_KEY}@${REDIS_HOST}:6380/0"

# Service Bus connection string
az keyvault secret set --vault-name "$KEY_VAULT_NAME" \
  --name "service-bus--connection-string" \
  --value "$(terraform output -raw service_bus_connection_string)"
```

**Important:** Key Vault secret names cannot contain `/` — use `--` as the delimiter.
The naming convention `service--key` (double dash) must be consistent across all secrets.

---

## 7. Configure External Secrets Operator

```bash
# Apply SecretStore (Key Vault provider) and ExternalSecret (maps KV secrets → K8s Secret)
kubectl apply -f k8s/external-secrets/azure-secret-store.yaml
kubectl apply -f k8s/external-secrets/underwriting-secrets.yaml

# Verify sync
kubectl get externalsecret -n underwriting
# Should show: READY=True, SYNCED=True
```

---

## 8. Run Database Migrations

```bash
IMAGE_TAG="latest"

kubectl run db-migrate \
  --image="${ACR_LOGIN_SERVER}/underwriting-api:${IMAGE_TAG}" \
  --restart=Never --namespace=underwriting \
  --env="DATABASE_URL=$(az keyvault secret show \
    --vault-name "$KEY_VAULT_NAME" --name "database--url" \
    --query value -o tsv)" \
  --command -- python -m alembic upgrade head

kubectl logs db-migrate -n underwriting -f
kubectl delete pod db-migrate -n underwriting
```

---

## 9. Deploy with Helm

```bash
IMAGE_TAG="${GITHUB_SHA:-latest}"

# Log in to ACR
az acr login --name "$ACR_LOGIN_SERVER"

for SERVICE in underwriting-api underwriting-agent document-ingestion; do
  helm upgrade --install "$SERVICE" helm/charts/$SERVICE \
    --namespace underwriting \
    --create-namespace \
    --values helm/values/azure-staging.yaml \
    --set image.tag="${IMAGE_TAG}" \
    --wait \
    --timeout 5m
done

kubectl get pods -n underwriting
kubectl get ingress -n underwriting   # shows App Gateway frontend IP
```

---

## 10. Ingest Policy Documents

```bash
# Upload to Azure Blob Storage
az storage blob upload \
  --account-name "$(terraform output -raw storage_account_name)" \
  --container-name "documents" \
  --name "term-life-guidelines-2024.txt" \
  --file "data/sample_docs/term_life_guidelines_2024.txt"

# Get the App Gateway public IP
APP_GW_IP=$(kubectl get ingress -n underwriting underwriting-ingress \
  -o jsonpath='{.status.loadBalancer.ingress[0].ip}')

# Trigger ingestion
curl -s -X POST "https://${APP_GW_IP}/v1/documents/ingest" \
  -H "Content-Type: application/json" \
  -H "X-Dev-User: underwriter" \
  -d '{"blob_name": "term-life-guidelines-2024.txt", "line_of_business": "term_life"}'
```

---

## 11. Submit a Sample Assessment

```bash
curl -s -X POST "https://${APP_GW_IP}/v1/applications" \
  -H "Content-Type: application/json" \
  -H "X-Dev-User: underwriter" \
  -d @data/sample_application.json | jq .

ASSESSMENT_ID="<id from response>"
curl -s "https://${APP_GW_IP}/v1/applications/${ASSESSMENT_ID}/assessment" \
  -H "X-Dev-User: underwriter" | jq '.recommendation, .confidence_score'
```

---

## 12. CI/CD Setup — GitHub Secrets Required

| Secret | Value |
|---|---|
| `AZURE_CLIENT_ID_STAGING` | Service Principal client ID for staging |
| `AZURE_CLIENT_ID_PROD` | Service Principal client ID for prod |
| `AZURE_TENANT_ID` | Azure AD tenant ID |
| `AZURE_SUBSCRIPTION_ID` | Azure subscription ID |
| `ACR_LOGIN_SERVER` | `underwritingstaging.azurecr.io` |
| `AKS_CLUSTER_NAME_STAGING` | AKS cluster name |
| `AKS_RESOURCE_GROUP_STAGING` | Resource group for AKS |
| `AZURE_TF_STATE_STORAGE_ACCOUNT` | Terraform state storage account name |
| `OPENAI_API_KEY` | Required for post-deploy evals |
| `LANGSMITH_API_KEY` | Required for eval experiment tracking |

No client secret — GitHub Actions uses OIDC Federated Identity Credentials only.

Pipeline files:
- `app-ci.yml` — shared; cloud-agnostic (no Azure credentials)
- `app-deploy-azure.yml` — ACR push, AKS Helm deploy, eval gate, rollback
- `infra-plan-azure.yml` — Terraform plan on PRs touching `infra/terraform-azure/`
- `infra-apply-azure.yml` — Terraform apply on merge to main

See [CICD-AZURE.md](CICD-AZURE.md) for the full pipeline walkthrough.

---

## 13. Rollback

```bash
# Automatic via app-deploy-azure.yml on eval failure
# Manual:
helm rollback underwriting-api --namespace underwriting
helm rollback underwriting-agent --namespace underwriting
helm rollback document-ingestion --namespace underwriting
```

---

## 14. Observability

| URL | What it shows |
|---|---|
| `http://localhost:3000` (port-forward) | Grafana dashboard (18 panels) |
| `http://localhost:9090` (port-forward) | Prometheus metrics |
| `smith.langchain.com` | LangSmith traces — project `staging-underwriting-agent` |
| Azure Portal → Monitor | Container Insights (AKS node metrics), Log Analytics |
| Azure Portal → Service Bus | Queue depth + DLQ depth |

```bash
kubectl port-forward svc/kube-prometheus-stack-grafana 3000:80 -n monitoring
kubectl port-forward svc/kube-prometheus-stack-prometheus 9090:9090 -n monitoring
```

---

## 15. Azure Troubleshooting

### Pod cannot access Key Vault (Workload Identity)
```bash
# Check Workload Identity annotation on ServiceAccount
kubectl describe serviceaccount underwriting-api -n underwriting
# Should show: azure.workload.identity/client-id annotation

# Check External Secrets status
kubectl describe externalsecret underwriting-secrets -n underwriting
# Look for: Status.Conditions — Ready=True

# Test credential acquisition from a debug pod
kubectl run identity-test --image=mcr.microsoft.com/azure-cli --restart=Never \
  -n underwriting --command -- az keyvault secret list \
    --vault-name "$KEY_VAULT_NAME"
```

### Application Gateway returns 502
```bash
# Check AGIC is running
kubectl get pods -n kube-system | grep ingress-appgw

# Check backend health in Azure Portal (or CLI)
az network application-gateway show-backend-health \
  --resource-group "$RESOURCE_GROUP" \
  --name "underwriting-${ENV}-appgw"

# Check pod readiness
kubectl describe pod -n underwriting -l app=underwriting-api
```

### Redis connection error (SSL required)
Azure Cache for Redis requires TLS. Ensure `REDIS_URL` uses `rediss://` (double-s) and port 6380:
```bash
# Check the secret value
kubectl get secret underwriting-secrets -n underwriting \
  -o jsonpath='{.data.REDIS_URL}' | base64 -d
# Should start with: rediss://
```

### PostgreSQL connection refused
```bash
# Verify private DNS zone resolves within AKS VNet
kubectl run dns-test --image=busybox --restart=Never -n underwriting \
  --command -- nslookup "${PG_HOST}"
kubectl delete pod dns-test -n underwriting

# Check NSG allows aks-nodes subnet → data subnet on port 5432
az network nsg rule list \
  --resource-group "$RESOURCE_GROUP" \
  --nsg-name "underwriting-${ENV}-data-nsg" --output table
```

### AGIC not provisioning Application Gateway routes
```bash
# AGIC requires App Gateway to be WAF_v2 SKU (not Standard_v2)
az network application-gateway show \
  --resource-group "$RESOURCE_GROUP" \
  --name "underwriting-${ENV}-appgw" \
  --query 'sku.name'
# Must return: WAF_v2
```

---

## 16. Production Readiness Checklist (Azure)

- [ ] AKS cluster with zone-redundant node pools (`--zones 1 2 3`)
- [ ] PostgreSQL Flexible Server with zone-redundant HA standby enabled
- [ ] Azure Cache for Redis Premium tier with geo-replication enabled (prod)
- [ ] Key Vault soft-delete + purge protection enabled
- [ ] All Key Vault secrets loaded (database, OpenAI, LangSmith, Okta, Service Bus, Redis)
- [ ] External Secrets Operator — `ExternalSecret` shows Ready=True for all services
- [ ] AKS Workload Identity enabled on cluster; Federated Identity Credentials created
- [ ] Managed Identities with least-privilege Key Vault + Blob Storage roles
- [ ] ACR Premium SKU with private endpoint; public access disabled
- [ ] AGIC provisioned; App Gateway SKU confirmed WAF_v2
- [ ] WAF policy in Prevention mode on App Gateway
- [ ] cert-manager ClusterIssuer pointing to Let's Encrypt production
- [ ] Azure Service Bus DLQ alert configured (depth > 0)
- [ ] Azure Monitor Container Insights enabled
- [ ] Log Analytics Workspace receiving structured JSON logs
- [ ] Terraform state in Azure Storage with versioning + soft-delete
- [ ] `infra-apply-azure.yml` requires manual approval for prod environment
- [ ] Blob Storage `audit` container has immutability policy (90 days)
- [ ] Pod Disruption Budgets (maxUnavailable: 1) for all services
- [ ] HPA for `underwriting-api` (min: 2, max: 10)
- [ ] GitHub Actions Federated Identity Credentials scoped to exact repo + environment (no wildcard)

---

## Further Reading

| Document | Purpose |
|---|---|
| [INFRASTRUCTURE-AZURE.md](INFRASTRUCTURE-AZURE.md) | Full Azure architecture: VNet, AKS, Workload Identity, AGIC, Key Vault, Blob Storage |
| [DEPLOYMENT-AZURE.md](DEPLOYMENT-AZURE.md) | Detailed deploy, test, debug, and validate guide |
| [CICD-AZURE.md](CICD-AZURE.md) | CI/CD pipeline walkthrough, eval gate, rollback, security model |
| [DESIGN-AZURE.md](DESIGN-AZURE.md) | System design: LangGraph workflow, RAG, API, Azure infrastructure section |
