# Architecture Review History — Azure AI Foundry Track

This file consolidates all architecture correction logs from the Azure AI Foundry documentation suite. It records issues found during iterative Director-Level Architecture Reviews, the fixes applied, and the reasoning behind each correction.

**Why this exists:** Documenting the evolution of an architecture — including the mistakes that were found and corrected — is a sign of engineering rigor, not instability. These records show how the design was stress-tested before publication and help future maintainers understand why specific patterns exist.

**Source documents:**
- `docs/azure-foundry/AZUREFOUNDRY_INFRASTRUCTURE.md` (v1.0 → v1.3)
- `docs/azure-foundry/AZUREFOUNDRY_DESIGN.md` (v1.0 → v1.3)

---

## AZUREFOUNDRY_INFRASTRUCTURE.md

### Corrections Applied: v1.0 → v1.1

The following corrections were applied based on a Director-Level Architecture Review against v1.0. Issues are classified as Critical (deploy-time failures or factual Azure platform errors), Medium (ambiguities or gaps that would surface in technical review), and Optional (naming precision and structural improvements).

#### Critical Fixes

| ID | Issue | Fix Applied |
|----|-------|-------------|
| C1 | Azure SQL listed as an AI Foundry Connection | Removed. Azure AI Foundry Connections do not support Azure SQL as a native Connection type. Replaced with explicit explanation: Azure SQL is accessed via Workload Identity → Key Vault (`database--url`) → `mssql+aioodbc` connection string. Added clarifying note in Section 4.2 and Section 5. |
| C2 | "LangGraph-equivalent" label on underwriting-agent in traffic path | Removed. Updated to: "Azure AI Foundry Agent Service orchestration runtime." LangGraph is a LangChain product and is not used in this platform. |
| C3 | Cosmos DB Serverless + multi-region write in same account (incompatible) | Replaced with two-account design. Account A (`underwriting-review`): Provisioned throughput + multi-region write — required for reviewer HA. Account B (`underwriting-audit`): Serverless — appropriate for append-only, rarely-read audit event log. Explained why the two are incompatible on one account. |
| C4 | Service Bus RBAC missing from Managed Identity table | Added: `underwriting-api` → `Azure Service Bus Data Sender` (task queue + notifications). `underwriting-agent` → `Azure Service Bus Data Receiver` (task queue) + `Azure Service Bus Data Sender` (notifications). `document-ingestion` → `Azure Service Bus Data Receiver` (ingestion queue). Without these assignments, no messages can be sent or received. |
| C5 | NetworkPolicy not implemented — gap not acknowledged | Added Section 14.2: explicit acknowledgment of the gap, blast radius analysis per pod identity, planned fix (NetworkPolicy with Azure CNI `network_policy = "azure"`), and explanation of why it was deferred to next sprint. |

#### Medium Fixes

| ID | Issue | Fix Applied |
|----|-------|-------------|
| M1 | VNet diagram showed Azure SQL and Redis as subnet residents (PaaS services do not live in subnets) | Updated data subnet (10.0.3.0/24) label to "Reserved — no current workloads." Updated private-endpoints subnet label to show "(NIC)" for each service. Added explanatory note clarifying that PaaS services are accessed via private endpoint NICs in 10.0.4.0/24, not as subnet tenants. Updated NSG rules table accordingly. |
| M2 | `service-bus--connection-string` in Key Vault contradicted "zero static credentials" claim | Removed from Key Vault secrets table. Added note: all Service Bus access uses Managed Identity RBAC (`Azure Service Bus Data Sender` / `Azure Service Bus Data Receiver`). KEDA `TriggerAuthentication` uses the same Workload Identity mechanism. No Service Bus connection string exists. |
| M3 | West US Key Vault not described in DR scenario | Added Step 2b: `underwriting-keyvault-dr` pre-provisioned in West US during initial deployment. Automation Runbook writes to both East and West Key Vaults on every rotation. ESO in West US cluster is configured to read from West US Key Vault at deploy time. |
| M4 | Redis geo-replica promotion not described in DR scenario | Added Step 2c: explicit `az redis geo-replication unlink` command, promotion to standalone primary, `redis--url` secret update, ESO propagation via Reloader. |
| M5 | Argo Rollouts described as "traffic splitting" — incorrect for queue consumer | Reframed as blue/green deployment behavior with analysis templates. Clarified that `setWeight` controls pod count ratio, not HTTP traffic percentage. Value is automated quality gate (analysis templates) and in-flight task drain, not traffic splitting. |

#### Optional Fixes

| ID | Issue | Fix Applied |
|----|-------|-------------|
| O1 | Azure RBAC role names did not match Azure built-in role names | Updated: "AI Search Index Reader" → `Search Index Data Reader`. "Azure OpenAI User" → `Cognitive Services OpenAI User`. These are the exact Azure built-in role names returned by `az role definition list`. |

---

### Corrections Applied: v1.1 → v1.2

The following corrections were applied based on a second Director-Level Architecture Review against v1.1. All issues were identified by cross-checking AZUREFOUNDRY_INFRASTRUCTURE.md and AZUREFOUNDRY_DESIGN.md against each other and against AZUREFOUNDRY_PLATFORM_BLUEPRINT.md as the source of truth.

#### Critical Fixes

| ID | Issue | Fix Applied |
|----|-------|-------------|
| C1 | Section 16 VNet talking point stated "the data subnet isolates Azure SQL and Redis" — directly contradicted the corrected VNet diagram in Section 3.1 (data subnet is Reserved, no current workloads) | Fixed. Section 16 VNet talking point updated: the data subnet (10.0.3.0/24) is reserved for future IaaS data workloads; Azure SQL, Redis, and all other data services are PaaS — their private endpoint NICs live in the private-endpoints subnet (10.0.4.0/24). |
| C2 | "Zero static credentials" principle violated — Azure SQL used a credential-based Key Vault pattern (Workload Identity → Key Vault `database--url` → `mssql+aioodbc` connection string with password), contradicting the principle stated six times across both documents | Fixed. Azure SQL Hyperscale now uses `Authentication=ActiveDirectoryMsi` — no SQL password, no `database--url` Key Vault secret, no connection string credential. The `mi-underwriting-agent` Managed Identity is granted `db_datareader` and `db_datawriter` database roles at provisioning time. Zero static credentials is now fully and correctly enforced. Updated: Sections 4.2, 5, 7.1, 8.1, 8.2, 11.2, 14.1, 16. |
| C3 | Cosmos DB listed as a Foundry Connection in Section 5 (`cosmos-connection` with Managed Identity auth) — Cosmos DB for NoSQL is not a native AI Foundry Connection type; same class of error as Azure SQL was in v1.0 | Removed. The `underwriting-agent` accesses Cosmos DB directly via Workload Identity — `mi-underwriting-agent` holds `Cosmos DB Built-in Data Contributor` on both accounts. No Foundry Connection, no connection string. Updated Section 5 Connections table and note. |

#### Medium Fixes

| ID | Issue | Fix Applied |
|----|-------|-------------|
| M1 | Azure SQL "vCores: 4 (General Purpose)" — General Purpose and Hyperscale are mutually exclusive Azure SQL service tiers in the vCore model | Fixed. Updated to "4 vCores, Hyperscale edition" in Section 7.1. |
| M2 | Redis use case included "human review workflow state cache" — undefined; Cosmos DB is the authoritative durable state store; no Redis role in human review workflow was ever specified | Removed. Section 7.2 updated: Redis use is JWKS caching on the API hot path only. |
| M3 | AI Search zone wording "Standard 2 replicas across all three zones" — 2 replicas cannot simultaneously occupy all 3 availability zones (minimum 3 replicas for full zone coverage) | Fixed. Section 16 talking point updated to "distributed across availability zones" with note that 3 replicas are required for full zone coverage. |
| M4 | Event Grid → Service Bus Data Sender RBAC missing — the `document-ingestion-queue` publisher (Event Grid system topic) requires `Azure Service Bus Data Sender` to publish Blob upload events; without it, no messages flow to `document-ingestion` | Added note in Section 7.3. Event Grid system topic System-Assigned Managed Identity requires `Azure Service Bus Data Sender` on `document-ingestion-queue`. Provisioned via Terraform on the Event Grid system topic resource. |

---

### Corrections Applied: v1.2 → v1.3

The following corrections were applied based on a Final Director-Level Architecture Review against v1.2. All issues were identified by cross-checking AZUREFOUNDRY_INFRASTRUCTURE.md and AZUREFOUNDRY_DESIGN.md against each other for internal consistency.

#### Critical Fixes

| ID | Issue | Fix Applied |
|----|-------|-------------|
| C1 | Section 8.2 rotation chain Step 5 contained `(Azure SQL)` in the `pool_recycle=1800` annotation — directly contradicted the immediately following paragraph "Azure SQL is exempt from this rotation chain" | Fixed. Step 5 annotation updated to `(Redis and remaining credential-based connections)`. Added clarifying sentence to the Azure SQL exempt paragraph: pool recycling for MI auth forces token refresh before the Entra ID access token expiry window, not credential rotation. |
| C2 | Section 3.3 Private DNS Zones table was missing two entries — Azure SQL Hyperscale (`privatelink.database.windows.net`) and Redis Premium (`privatelink.redis.cache.windows.net`) — both of which have private endpoints with NICs in 10.0.4.0/24, as stated throughout the document | Fixed. Added both rows to the Private DNS Zones table. |

#### Medium Fixes

| ID | Issue | Fix Applied |
|----|-------|-------------|
| M1 | Section 6.4 add-ons table: "Progressive canary delivery" for Argo Rollouts — stale label inconsistent with the corrected Section 9.3 framing (blue/green deployment with analysis templates for a queue consumer, not canary/traffic-splitting) | Fixed. Updated to "Blue/green deployment with analysis templates for underwriting-agent". |
| M2 | Section 7.1 Azure SQL vCores label: "4 (Hyperscale edition)" — the "Hyperscale edition" parenthetical was redundant; the service tier is already specified as Hyperscale in the row above | Fixed. Updated to "4". |

---

---

## AZUREFOUNDRY_DESIGN.md

### Corrections Applied: v1.0 → v1.1

The following corrections were applied based on a Director-Level Architecture Review against v1.0. All issues were identified against the AZUREFOUNDRY_PLATFORM_BLUEPRINT.md v2.0 as the authoritative source.

#### Critical Fixes

| ID | Issue | Fix Applied |
|----|-------|-------------|
| C1 | Azure SQL listed as an AI Foundry Connection (`azure-sql-underwriting`) | Removed. Azure AI Foundry Connections do not support Azure SQL natively. Azure SQL access is via Workload Identity → Key Vault (`database--url` secret via ESO) → `mssql+aioodbc` connection string. Updated Hub connections diagram and Platform Layers diagram. Added explicit clarifying note in Section 3. _(Superseded in v1.2: this access pattern was replaced by Managed Identity direct authentication using `Authentication=ActiveDirectoryMsi` — no Key Vault secret, no SQL password.)_ |
| C2 | Cosmos DB Serverless + multi-region write described as a single-account configuration (incompatible) | Replaced with two-account design. Account A (`underwriting-review`): Provisioned + multi-region write for reviewer HA. Account B (`underwriting-audit`): Serverless + single write region for cost-optimal append-only log. Explained why Serverless and multi-region write cannot coexist on one account. Updated Tradeoffs table (Section 13) and Technology Decisions (Section 14). |
| C3 | Argo Rollouts described as "traffic splitting" — incorrect framing for a queue consumer | Reframed as blue/green deployment behavior with automated analysis templates. `setWeight` controls pod count ratio for a queue consumer, not HTTP traffic percentage. Value is quality gate enforcement and in-flight task drain, not traffic splitting. Updated Section 12 and the Argo Rollouts entry in Section 14. |

#### Medium Fixes

| ID | Issue | Fix Applied |
|----|-------|-------------|
| M1 | Synthesizer and output_formatter presented as system nodes with unclear orchestration mechanism | Added explicit clarification in Section 4: Synthesizer and output_formatter run as function tools or inline orchestration code within the Agent Service Run context — they are not separate Agent Service Runs. Clarified how many total Runs a standard vs. human-review assessment involves. |
| M2 | Prompt Flow described as handling "ingestion flow" alongside evaluation harness | Removed "ingestion flow" claim. Added explicit note: Prompt Flow is used exclusively for the evaluation harness. Document ingestion is a standalone FastAPI service (`document-ingestion`, port 8002) with KEDA scaling. |
| M3 | "LangGraph-equivalent" label appeared implicitly in agent description framing | Removed all framing that referenced LangGraph as a comparison point. Agent Service is the orchestration runtime — no migration context needed. |

#### Optional Fixes

| ID | Issue | Fix Applied |
|----|-------|-------------|
| O1 | Technology Decisions section (Section 14): 10 uniform What/Why/Benefits/Tradeoffs entries sounded templated | Replaced with 3 conversational architectural decisions (Agent Service, data architecture, hybrid retrieval). Each written as a narrative of the problem, decision, and honest tradeoff. Removed uniform template formatting. |

---

### Corrections Applied: v1.1 → v1.2

The following corrections were applied based on a second Director-Level Architecture Review against v1.1. All issues were identified by reviewing AZUREFOUNDRY_DESIGN.md and AZUREFOUNDRY_INFRASTRUCTURE.md against each other and against AZUREFOUNDRY_PLATFORM_BLUEPRINT.md as source of truth.

#### Critical Fixes

| ID | Issue | Fix Applied |
|----|-------|-------------|
| C1 | "Zero static credentials" principle violated — Azure SQL used a credential-based Key Vault pattern (`database--url` secret with password in connection string), contradicting the principle stated six times across both documents | Fixed. Azure SQL Hyperscale now uses `Authentication=ActiveDirectoryMsi` — no SQL password, no connection string credential, no `database--url` secret in Key Vault. The `mi-underwriting-agent` Managed Identity is granted `db_datareader` and `db_datawriter` database roles at provisioning. Zero static credentials is now fully and correctly enforced. Updated: Section 3 Hub connections note, Section 10 identity model. |
| C2 | Cosmos DB listed as a Foundry Connection in INFRA Section 5 (`cosmos-connection` with Managed Identity auth) — Cosmos DB is not a native AI Foundry Connection type; same class of error as Azure SQL was in v1.0 | Fixed in INFRA. Cosmos DB access is via Workload Identity directly — the Managed Identity holds `Cosmos DB Built-in Data Contributor`. No Foundry Connection. INFRA Section 5 Connections table and note updated. |
| C3 | INFRA Section 16 VNet talking point stated "the data subnet isolates Azure SQL and Redis" — directly contradicted the corrected VNet diagram showing the data subnet as Reserved with no current workloads | Fixed in INFRA Section 16. |

#### Medium Fixes

| ID | Issue | Fix Applied |
|----|-------|-------------|
| M1 | Argo Rollouts Mermaid in Section 8 showed "10%→50%→100%" — traffic percentage language inconsistent with the corrected Section 12 framing (not traffic splitting for a queue consumer) | Fixed. Mermaid node updated to "Argo Rollouts — Blue/Green · Pod drain · Analysis templates". |
| M2 | Azure SQL "General Purpose" label in INFRA Section 7.1 — General Purpose and Hyperscale are mutually exclusive Azure SQL service tiers | Fixed in INFRA Section 7.1. Updated to "4 vCores, Hyperscale edition". |
| M3 | Redis "human review workflow state cache" listed in INFRA Section 7.2 — undefined use case; Cosmos DB is the authoritative durable state store for human review | Fixed in INFRA Section 7.2. Redis use clarified as JWKS caching only. |
| M4 | AI Search zone wording "Standard 2 replicas across all three zones" — 2 replicas cannot simultaneously cover all 3 availability zones | Fixed in INFRA Section 16. Updated to "distributed across availability zones" with note that 3 replicas are the minimum for full zone coverage. |
| M5 | Event Grid Service Bus Data Sender RBAC missing — the `document-ingestion-queue` publisher (Event Grid) requires `Azure Service Bus Data Sender` on that queue | Added note in INFRA Section 7.3. |

---

### Corrections Applied: v1.2 → v1.3

The following corrections were applied based on a Final Director-Level Architecture Review against v1.2. All issues were identified by cross-checking AZUREFOUNDRY_DESIGN.md and AZUREFOUNDRY_INFRASTRUCTURE.md against each other for internal consistency.

#### Critical Fixes

None in AZUREFOUNDRY_DESIGN.md at v1.2 — critical fixes in this round were confined to AZUREFOUNDRY_INFRASTRUCTURE.md (Section 8.2 rotation chain contradiction and Section 3.3 Private DNS table gap).

#### Medium Fixes

| ID | Issue | Fix Applied |
|----|-------|-------------|
| M1 | Section 4 bot table column header "Agent Run" implied each row corresponds to a separate Agent Service API Run call — misleading framing that contradicts the orchestration clarification paragraph directly below the table | Fixed. Column renamed to "Logical Stage". Added blockquote clarification note before the table: "Run 1–5 labels are logical workflow stages, not separate Agent Service API Run calls. A standard assessment typically executes within one or two Agent Service Runs; multiple bots may operate inside a single Run." |
| M2 | Section 15 v1.1 appendix C1 entry described Azure SQL access as "Workload Identity → Key Vault (`database--url`) → `mssql+aioodbc` connection string" without noting this pattern was superseded | Fixed. Added inline note to C1: _(Superseded in v1.2: this access pattern was replaced by Managed Identity direct authentication using `Authentication=ActiveDirectoryMsi` — no Key Vault secret, no SQL password.)_ |
