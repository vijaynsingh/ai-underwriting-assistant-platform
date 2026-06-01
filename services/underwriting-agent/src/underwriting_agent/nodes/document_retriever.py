"""
document_retriever node — RAG retrieval from pgvector via the document-ingestion service.

Retry policy: 2 retries, 1s/2s delay (DB timeout or connection errors).
Degradation: on failure after retries, proceed with empty chunks and force human review.
The synthesizer will note that policy context was unavailable.
"""

from __future__ import annotations

import time
from typing import Any

import structlog

from underwriting_agent.config import AgentSettings
from underwriting_agent.tools.retrieval_client import RetrievalClient
from underwriting_shared.metrics_registry import workflow_node_duration
from underwriting_shared.state import UnderwritingState, make_audit_entry

log = structlog.get_logger(__name__)


def _build_retrieval_query(state: UnderwritingState) -> str:
    applicant = state["applicant"]
    coverage = state["coverage_request"]
    lob = coverage.get("line_of_business", "")
    face_amount = coverage.get("face_amount", 0)
    parts = [
        f"{lob} underwriting guidelines",
        f"face amount {face_amount}",
        "eligibility medical underwriting financial justification exclusions conditions",
    ]
    nicotine = applicant.get("nicotine_status", "")
    if nicotine and nicotine != "never":
        parts.append(f"tobacco {nicotine} rate class")
    conditions = applicant.get("medical_conditions", [])
    if conditions:
        parts.append(" ".join(conditions[:3]))
    return " ".join(parts)


async def document_retriever_node(
    state: UnderwritingState,
    retrieval_client: RetrievalClient,
    settings: AgentSettings,
) -> dict[str, Any]:
    log.info("node_enter", node="document_retriever", application_id=state["application_id"])
    _t0 = time.perf_counter()

    query = _build_retrieval_query(state)
    lob = state["coverage_request"].get("line_of_business", "")

    result = await retrieval_client.search(
        query=query,
        line_of_business=lob,
        top_k_semantic=settings.rag_top_k_semantic,
        top_k_keyword=settings.rag_top_k_keyword,
        top_n_final=settings.rag_top_n_final,
        rrf_k=settings.rag_rrf_k,
    )

    if not result.success:
        workflow_node_duration.labels(node="document_retriever", status="degraded").observe(
            time.perf_counter() - _t0
        )
        log.warning("retrieval_degraded", error=result.error)
        return {
            "current_node": "document_retriever",
            "retrieval_query": query,
            "retrieved_chunks": [],
            "retrieval_degraded": True,
            "errors": [f"Retrieval degraded: {result.error}"],
            "audit_trail": [make_audit_entry(
                node="document_retriever",
                actor="system",
                action="retrieval_degraded",
                metadata={"error": result.error, "query": query},
            )],
        }

    chunks = result.data if isinstance(result.data, list) else result.data.get("chunks", [])
    workflow_node_duration.labels(node="document_retriever", status="success").observe(
        time.perf_counter() - _t0
    )
    log.info("retrieval_complete", chunk_count=len(chunks), query_len=len(query))

    return {
        "current_node": "document_retriever",
        "retrieval_query": query,
        "retrieved_chunks": chunks,
        "retrieval_degraded": False,
        "audit_trail": [make_audit_entry(
            node="document_retriever",
            actor="system",
            action="retrieval_complete",
            metadata={"chunk_count": len(chunks), "lob": lob},
        )],
    }
