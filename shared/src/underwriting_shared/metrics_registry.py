"""
Prometheus metric instances for all services.

All metric objects are module-level singletons. Python's module cache ensures
each Counter/Histogram is registered exactly once per process, regardless of
how many times this module is imported.

Services import the metrics they need directly:
    from underwriting_shared.metrics_registry import (
        assessments_total,
        workflow_node_duration,
        llm_token_usage,
        external_api_duration,
    )

Do NOT create new metric instances in service code — that causes
`ValueError: Duplicated timeseries` in any environment where this module
is imported more than once (e.g. multi-worker Uvicorn, test suite reloads).

Label names and values must match MetricNames / Labels / LabelValues constants
in metrics.py so Grafana queries and alert rules remain consistent.
"""

from prometheus_client import Counter, Gauge, Histogram

from underwriting_shared.metrics import DURATION_BUCKETS

# ── Business metrics ──────────────────────────────────────────────────────────

assessments_total = Counter(
    "underwriting_assessments_total",
    "Total underwriting assessments processed",
    ["status", "recommendation", "lob"],
)

assessment_latency = Histogram(
    "underwriting_assessment_latency_seconds",
    "End-to-end assessment duration from workflow start to DB write",
    ["lob", "recommendation"],
    buckets=DURATION_BUCKETS,
)

human_review_total = Counter(
    "underwriting_human_review_total",
    "Assessments routed to human review queue",
    ["lob", "reason"],
)

workflow_failures_total = Counter(
    "underwriting_workflow_failures_total",
    "Terminal workflow failures by failure reason and node",
    ["failure_reason", "failure_node", "lob"],
)

# ── Agent workflow metrics ────────────────────────────────────────────────────

workflow_node_duration = Histogram(
    "underwriting_workflow_node_duration_seconds",
    "Duration of each LangGraph workflow node",
    ["node", "status"],
    buckets=DURATION_BUCKETS,
)

workflow_node_retries = Counter(
    "underwriting_workflow_node_retries_total",
    "Total retries per workflow node",
    ["node"],
)

# ── LLM metrics ───────────────────────────────────────────────────────────────

llm_requests_total = Counter(
    "underwriting_llm_requests_total",
    "Total LLM requests by provider and model",
    ["provider", "model", "status"],
)

llm_latency = Histogram(
    "underwriting_llm_latency_seconds",
    "LLM call duration (from request send to first complete response)",
    ["provider", "model"],
    buckets=DURATION_BUCKETS,
)

llm_token_usage = Counter(
    "underwriting_llm_token_usage_total",
    "Total LLM tokens consumed",
    ["model", "token_type"],
)

# ── External API metrics ──────────────────────────────────────────────────────

external_api_duration = Histogram(
    "underwriting_external_api_call_duration_seconds",
    "Duration of external API calls (MIB, Rx Check, OFAC, etc.)",
    ["api", "status_code"],
    buckets=DURATION_BUCKETS,
)

external_api_failures = Counter(
    "underwriting_external_api_failures_total",
    "Total failed external API calls after all retries exhausted",
    ["api"],
)

# ── Document ingestion metrics ────────────────────────────────────────────────

document_ingestion_total = Counter(
    "underwriting_document_ingestion_total",
    "Total document ingestion attempts",
    ["status", "lob"],
)

document_ingestion_duration = Histogram(
    "underwriting_document_ingestion_duration_seconds",
    "End-to-end document ingestion duration (parse + embed + upsert)",
    ["lob"],
    buckets=DURATION_BUCKETS,
)

# ── RAG retrieval metrics ─────────────────────────────────────────────────────

rag_retrieval_duration = Histogram(
    "underwriting_rag_retrieval_duration_seconds",
    "Hybrid search duration per leg and combined",
    ["search_type"],
    buckets=DURATION_BUCKETS,
)

rag_chunks_retrieved = Histogram(
    "underwriting_rag_chunks_retrieved",
    "Number of chunks returned by hybrid search",
    ["lob"],
    buckets=[1, 2, 4, 6, 8, 10, 15, 20],
)

# ── Operational gauges ────────────────────────────────────────────────────────

human_review_queue_depth = Gauge(
    "underwriting_human_review_queue_depth",
    "Current number of assessments waiting for human review",
    ["lob"],
)
