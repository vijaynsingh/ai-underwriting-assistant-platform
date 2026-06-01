"""
Hybrid retrieval: pgvector ANN + PostgreSQL FTS, fused with Reciprocal Rank Fusion.

Architecture (per CLAUDE.md):
  Two search legs run in parallel:
    1. Semantic leg  — pgvector cosine similarity ANN (top_k_semantic results)
    2. Keyword leg   — PostgreSQL tsvector / ts_rank_cd FTS (top_k_keyword results)
  Fusion — Reciprocal Rank Fusion (k=60) over the merged rank lists
  Output — top_n_final citation-ready chunks

Why RRF over score normalisation:
  Raw pgvector cosine distances and ts_rank_cd scores are on incompatible
  scales. RRF only needs rank position, not score magnitude, so it's robust
  to scale differences and empirically outperforms score fusion on retrieval
  benchmarks without requiring distribution knowledge at query time.

Pre-filter mandatory:
  line_of_business = :lob AND is_active = TRUE is applied before both legs.
  This prevents a ul query from retrieving term_life policy clauses.
  Correctness in a multi-LOB corpus depends on this filter being present.

Top-8 for LLM context:
  8 chunks × ~400 tokens ≈ 3 200 tokens of retrieved context. This fits
  within the system prompt budget alongside application data and instructions,
  with room for prompt caching on the system + policy context block.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from document_ingestion.embeddings.base import EmbeddingProvider
from underwriting_shared.metrics_registry import rag_chunks_retrieved, rag_retrieval_duration


@dataclass
class CitationReadyChunk:
    """Output of hybrid_search — citation strings assembled from metadata."""

    chunk_id: str
    document_name: str
    content: str
    section_heading: str | None
    page_number: int | None
    effective_date: str
    policy_version: str
    line_of_business: str
    rrf_score: float
    rank: int

    def citation(self) -> str:
        """
        Renders the standard citation string per CLAUDE.md:
          [{document_name}, §{section_heading}, effective {effective_date}, p.{page_number}]
        """
        section = f"§{self.section_heading}" if self.section_heading else "§—"
        page = f"p.{self.page_number}" if self.page_number else "p.—"
        return f"[{self.document_name}, {section}, effective {self.effective_date}, {page}]"


async def hybrid_search(
    conn: AsyncConnection,
    embedder: EmbeddingProvider,
    query: str,
    line_of_business: str,
    top_k_semantic: int = 20,
    top_k_keyword: int = 20,
    top_n_final: int = 8,
    rrf_k: int = 60,
) -> list[CitationReadyChunk]:
    """
    Execute hybrid search and return top_n_final citation-ready chunks.

    Both legs are awaited concurrently (asyncio.gather) to minimise latency.
    The query is embedded once and reused for the semantic leg.
    """
    if not query.strip():
        return []

    _t0 = time.perf_counter()

    # Embed query (single text, wrapped in a list for the batch API)
    query_embeddings = await embedder.embed_batch([query])
    query_vector_str = "[" + ",".join(f"{v:.8f}" for v in query_embeddings[0]) + "]"

    _sem_t0 = time.perf_counter()
    semantic_task = _semantic_search(conn, query_vector_str, line_of_business, top_k_semantic)
    _kw_t0 = time.perf_counter()
    keyword_task = _keyword_search(conn, query, line_of_business, top_k_keyword)

    semantic_rows, keyword_rows = await asyncio.gather(semantic_task, keyword_task)

    rag_retrieval_duration.labels(search_type="semantic").observe(time.perf_counter() - _sem_t0)
    rag_retrieval_duration.labels(search_type="keyword").observe(time.perf_counter() - _kw_t0)

    fused = _rrf_fusion(semantic_rows, keyword_rows, k=rrf_k, top_n=top_n_final)

    _total = time.perf_counter() - _t0
    rag_retrieval_duration.labels(search_type="hybrid").observe(_total)
    rag_chunks_retrieved.labels(lob=line_of_business).observe(len(fused))

    return fused


# ── Private helpers ───────────────────────────────────────────────────────────


async def _semantic_search(
    conn: AsyncConnection,
    query_vector_str: str,
    lob: str,
    top_k: int,
) -> list[dict]:
    result = await conn.execute(
        text("""
            SELECT
                id::text             AS chunk_id,
                document_name,
                content,
                section_heading,
                page_number,
                effective_date::text AS effective_date,
                policy_version,
                line_of_business,
                1 - (embedding <=> CAST(:qv AS vector(1536))) AS score
            FROM policy_chunks
            WHERE line_of_business = :lob
              AND is_active = TRUE
            ORDER BY embedding <=> CAST(:qv AS vector(1536))
            LIMIT :top_k
        """),
        {"qv": query_vector_str, "lob": lob, "top_k": top_k},
    )
    return [dict(r._mapping) for r in result]


async def _keyword_search(
    conn: AsyncConnection,
    query_text: str,
    lob: str,
    top_k: int,
) -> list[dict]:
    result = await conn.execute(
        text("""
            SELECT
                pc.id::text             AS chunk_id,
                pc.document_name,
                pc.content,
                pc.section_heading,
                pc.page_number,
                pc.effective_date::text AS effective_date,
                pc.policy_version,
                pc.line_of_business,
                ts_rank_cd(pc.content_tsv, q, 32) AS score
            FROM policy_chunks pc,
                 plainto_tsquery('english', :query_text) AS q
            WHERE pc.line_of_business = :lob
              AND pc.is_active = TRUE
              AND pc.content_tsv @@ q
            ORDER BY score DESC
            LIMIT :top_k
        """),
        {"query_text": query_text, "lob": lob, "top_k": top_k},
    )
    return [dict(r._mapping) for r in result]


def _rrf_fusion(
    semantic: list[dict],
    keyword: list[dict],
    k: int,
    top_n: int,
) -> list[CitationReadyChunk]:
    """
    Reciprocal Rank Fusion.

    RRF_score(d) = Σ_i  1 / (k + rank_i(d))

    Both legs contribute equally. Chunks appearing in both legs receive
    a higher combined score than chunks appearing in only one.
    """
    scores: dict[str, float] = {}
    row_data: dict[str, dict] = {}

    for rank, row in enumerate(semantic, start=1):
        cid = row["chunk_id"]
        scores[cid] = scores.get(cid, 0.0) + 1.0 / (k + rank)
        row_data[cid] = row

    for rank, row in enumerate(keyword, start=1):
        cid = row["chunk_id"]
        scores[cid] = scores.get(cid, 0.0) + 1.0 / (k + rank)
        row_data.setdefault(cid, row)

    sorted_ids = sorted(scores, key=lambda x: scores[x], reverse=True)

    results: list[CitationReadyChunk] = []
    for final_rank, cid in enumerate(sorted_ids[:top_n], start=1):
        r = row_data[cid]
        results.append(
            CitationReadyChunk(
                chunk_id=r["chunk_id"],
                document_name=r["document_name"],
                content=r["content"],
                section_heading=r["section_heading"],
                page_number=r["page_number"],
                effective_date=str(r["effective_date"]),
                policy_version=r["policy_version"],
                line_of_business=r["line_of_business"],
                rrf_score=scores[cid],
                rank=final_rank,
            )
        )

    return results
