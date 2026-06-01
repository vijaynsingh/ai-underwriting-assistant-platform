"""
RAG retrieval client — calls the document-ingestion service's hybrid search endpoint.

The document_retriever node calls this. On failure, the workflow degrades gracefully:
retrieval_degraded is set to True, human review is forced, and the synthesizer
proceeds with an empty chunk list.

In production, this call goes to the document-ingestion service via internal ClusterIP.
Locally it reaches the Docker Compose service on port 8002.
"""

from __future__ import annotations

from underwriting_agent.tools.base import BaseToolClient, ToolResult


class RetrievalClient(BaseToolClient):
    _api_name = "retrieval"

    async def search(
        self,
        query: str,
        line_of_business: str,
        top_k_semantic: int = 20,
        top_k_keyword: int = 20,
        top_n_final: int = 8,
        rrf_k: int = 60,
    ) -> ToolResult:
        return await self._post("/search", {
            "query": query,
            "line_of_business": line_of_business,
            "top_k_semantic": top_k_semantic,
            "top_k_keyword": top_k_keyword,
            "top_n_final": top_n_final,
            "rrf_k": rrf_k,
        })
