"""
Prometheus metric name constants and histogram bucket definitions.

All services import these constants to ensure metric names and label values
are identical across the platform. A typo in a metric name is a silent bug —
PromQL queries silently return no data instead of erroring.

Usage:
    from underwriting_shared.metrics import MetricNames, Labels, DURATION_BUCKETS
    from prometheus_client import Counter, Histogram

    assessments = Counter(
        MetricNames.ASSESSMENTS_TOTAL,
        "Total underwriting assessments processed",
        [Labels.STATUS, Labels.RECOMMENDATION, Labels.LOB],
    )
    node_duration = Histogram(
        MetricNames.WORKFLOW_NODE_DURATION_SECONDS,
        "Duration of each LangGraph workflow node",
        [Labels.NODE, Labels.STATUS],
        buckets=DURATION_BUCKETS,
    )
"""


class MetricNames:
    """Canonical Prometheus metric names. All prefixed with 'underwriting_'."""

    ASSESSMENTS_TOTAL = "underwriting_assessments_total"
    WORKFLOW_NODE_DURATION_SECONDS = "underwriting_workflow_node_duration_seconds"
    LLM_TOKEN_USAGE_TOTAL = "underwriting_llm_token_usage_total"
    EXTERNAL_API_CALL_DURATION_SECONDS = "underwriting_external_api_call_duration_seconds"
    HUMAN_REVIEW_QUEUE_DEPTH = "underwriting_human_review_queue_depth"
    RAG_RETRIEVAL_DURATION_SECONDS = "underwriting_rag_retrieval_duration_seconds"
    RAG_CHUNKS_RETRIEVED = "underwriting_rag_chunks_retrieved"
    DOCUMENT_INGESTION_TOTAL = "underwriting_document_ingestion_total"


class Labels:
    """Canonical Prometheus label names. Must be identical across all services."""

    STATUS = "status"
    RECOMMENDATION = "recommendation"
    LOB = "lob"               # line_of_business
    NODE = "node"             # LangGraph node name
    MODEL = "model"           # LLM model identifier
    TOKEN_TYPE = "token_type" # "prompt" | "completion"
    API = "api"               # external API name e.g. "mib", "rx_check", "ofac"
    STATUS_CODE = "status_code"
    SEARCH_TYPE = "search_type"  # "semantic" | "keyword" | "hybrid"


class LabelValues:
    """Canonical label value strings to prevent inconsistent casing."""

    # status
    STATUS_SUCCESS = "success"
    STATUS_FAILURE = "failure"
    STATUS_DEGRADED = "degraded"

    # recommendation
    REC_APPROVE = "approve"
    REC_DECLINE = "decline"
    REC_REFER = "refer"
    REC_PENDING_REVIEW = "pending_review"
    REC_FAILED = "failed"

    # token_type
    TOKEN_PROMPT = "prompt"
    TOKEN_COMPLETION = "completion"

    # search_type
    SEARCH_SEMANTIC = "semantic"
    SEARCH_KEYWORD = "keyword"
    SEARCH_HYBRID = "hybrid"


# Histogram buckets for all duration metrics (seconds).
# Covers the full range from fast DB queries (0.1s) to slow LLM calls (60s).
DURATION_BUCKETS = [0.1, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0, 60.0]
