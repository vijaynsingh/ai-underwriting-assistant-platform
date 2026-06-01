# Screenshot Gallery

This directory contains screenshots demonstrating the functionality, architecture, observability, and operational capabilities of the AI Underwriting Assistant Platform.

The platform showcases a production-oriented implementation of Retrieval-Augmented Generation (RAG), LangGraph orchestration, human-in-the-loop review workflows, evaluation-driven AI decisioning, enterprise observability, and cloud deployment patterns.

> **Tip:** Click any screenshot to open the full-resolution image.

---

# 01 – Architecture Overview

[![Architecture Overview](01-architecture-overview.png)](01-architecture-overview.png)

High-level architecture of the platform showing:

* LangGraph workflow orchestration
* Retrieval-Augmented Generation (RAG)
* PostgreSQL + pgvector vector search
* GPT-4o synthesis
* Redis queue-based processing
* FastAPI microservices
* Prometheus and Grafana observability
* LangSmith tracing and evaluation

**Purpose**

Provide a single-page view of the complete platform architecture and core technology stack.

---

# 02 – Workflow Progress

[![Workflow Progress](02-workflow-progress.png)](02-workflow-progress.png)

Real-time execution view of the underwriting workflow.

Workflow stages:

1. intake_validator
2. document_retriever
3. risk_scorer
4. rule_validator
5. synthesizer
6. human_review_router
7. output_formatter

**Purpose**

Demonstrates deterministic workflow orchestration, state transitions, and execution visibility throughout an underwriting assessment.

---

# 03 – Human Review Required

[![Human Review Required](03-human-review-required.png)](03-human-review-required.png)

Human-in-the-loop review interface for elevated-risk underwriting assessments.

Features:

* Composite risk scoring
* Confidence scoring
* Risk flags
* Reasoning narrative
* Reviewer notes
* Approve / Refer / Decline workflow

**Purpose**

Demonstrates AI governance, human oversight, and decision accountability.

---

# 04 – Operations Dashboard

[![Operations Dashboard](04-operations-dashboard.png)](04-operations-dashboard.png)

Operational dashboard providing platform and underwriting analytics.

Metrics include:

* Total assessments
* Approval rate
* Decline rate
* Referral rate
* Human review rate
* Average confidence score
* Average risk score
* Line-of-business breakdown

**Purpose**

Provides operational visibility into platform performance and underwriting outcomes.

---

# 05 – Assessment Result

[![Assessment Result](05-assessment-result.png)](05-assessment-result.png)

Completed underwriting assessment with recommendation and supporting evidence.

Features:

* Recommendation outcome
* Underwriting class
* Risk score
* Confidence score
* Reasoning narrative
* Policy citations
* Source traceability

**Purpose**

Demonstrates explainable AI recommendations grounded in policy documentation.

---

# 06 – Grafana Observability

[![Grafana Observability](06-grafana-observability.png)](06-grafana-observability.png)

Grafana dashboard for monitoring platform performance and AI workflow behavior.

Metrics include:

* Workflow latency
* Node execution duration
* Success and failure rates
* LLM latency
* Token consumption
* Request status trends

**Purpose**

Illustrates production observability and operational monitoring practices.

---

# 07 – Prometheus Targets

[![Prometheus Targets](07-prometheus-targets.png)](07-prometheus-targets.png)

Prometheus service discovery and target monitoring.

Monitored services include:

* underwriting-api
* underwriting-agent
* document-ingestion
* prometheus

**Purpose**

Demonstrates service health monitoring and metrics collection.

---

# 08 – Prometheus Alerts

[![Prometheus Alerts](08-prometheus-alerts.png)](08-prometheus-alerts.png)

Alerting rules configured for critical underwriting platform components.

Example alerts:

* OFAC API failures
* Rules engine failures
* Elevated external API error rates
* Workflow service degradation

**Purpose**

Demonstrates operational readiness and proactive monitoring.

---

# 09 – Assessment Request / Response Payload

[![Assessment Request Response Payload](09-assessment-request-response-payload.png)](09-assessment-request-response-payload.png)

API request and response inspection view.

Displays:

* Submitted application data
* Assessment response payload
* Recommendation details
* Risk calculations
* Workflow metadata

**Purpose**

Provides transparency into platform APIs and assessment outputs.

---

# 10 – Docker Container Environment

[![Docker Container Environment](10-docker-container.png)](10-docker-container.png)

Local development environment running the complete platform using Docker Compose.

Services include:

* underwriting-api
* underwriting-agent
* document-ingestion
* PostgreSQL + pgvector
* Redis
* Prometheus
* Grafana

**Purpose**

Demonstrates reproducible local deployment and containerized development workflows.

---

# Platform Capabilities Demonstrated

Collectively, these screenshots demonstrate:

* Production-oriented RAG architecture
* LangGraph workflow orchestration
* Human-in-the-loop AI governance
* Explainable AI recommendations
* Citation-backed decision support
* Queue-based asynchronous processing
* Operational dashboards
* Monitoring and alerting
* Containerized deployment
* Cloud deployment readiness
* AI platform operationalization

For additional architecture, deployment, and design documentation, see:

* `../aws/`
* `../azure/`
* `../azure-foundry/`
* `../adr/`
* `../research/`

Together, these artifacts provide a complete view of the platform from architecture through deployment and operations.
