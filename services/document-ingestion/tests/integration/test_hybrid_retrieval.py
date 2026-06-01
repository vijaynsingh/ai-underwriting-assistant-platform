"""
Integration tests: hybrid retrieval (semantic + FTS + RRF).

Requires a running PostgreSQL instance with the schema applied.
Seeds test data via upsert, then exercises the hybrid_search function.

Run:
  docker compose up -d postgres migrate
  TEST_DATABASE_URL=postgresql+asyncpg://underwriting:underwriting@localhost:5432/underwriting \
    pytest tests/integration/test_hybrid_retrieval.py -v
"""

from __future__ import annotations

import uuid

import pytest

from document_ingestion.chunker import PolicyChunk, chunk_document
from document_ingestion.embeddings.fake import FakeEmbeddingProvider
from document_ingestion.parsers.text import parse_text
from document_ingestion.retrieval.hybrid import CitationReadyChunk, hybrid_search
from document_ingestion.store.pgvector import DocumentMetadata, upsert_document


def _unique_lob_prefix() -> str:
    """Use auto LOB with a unique doc name to keep tests isolated."""
    return f"test-{uuid.uuid4().hex[:8]}"


async def _seed_document(db_conn, sample_policy_path: str, lob: str = "term_life") -> str:
    """Helper: ingest the sample fixture and return document_id."""
    parsed = parse_text(sample_policy_path)
    chunks = chunk_document(parsed)
    embedder = FakeEmbeddingProvider()
    embeddings = await embedder.embed_batch([c.content for c in chunks])
    meta = DocumentMetadata(
        document_name=f"Test Policy {uuid.uuid4().hex[:6]}",
        line_of_business=lob,
        policy_version="1.0",
        effective_date="2024-01-01",
        uploaded_by="test",
        s3_key=f"local://test/{uuid.uuid4()}",
    )
    return await upsert_document(db_conn, meta, chunks, embeddings)


@pytest.mark.asyncio
async def test_hybrid_search_returns_results(db_conn, sample_policy_path: str) -> None:
    await _seed_document(db_conn, sample_policy_path)

    embedder = FakeEmbeddingProvider()
    results = await hybrid_search(
        conn=db_conn,
        embedder=embedder,
        query="liability coverage limits",
        line_of_business="term_life",
        top_k_semantic=10,
        top_k_keyword=10,
        top_n_final=5,
    )

    assert isinstance(results, list)
    assert len(results) > 0
    assert all(isinstance(r, CitationReadyChunk) for r in results)


@pytest.mark.asyncio
async def test_hybrid_search_respects_top_n_limit(db_conn, sample_policy_path: str) -> None:
    await _seed_document(db_conn, sample_policy_path)

    embedder = FakeEmbeddingProvider()
    results = await hybrid_search(
        conn=db_conn,
        embedder=embedder,
        query="collision deductible",
        line_of_business="term_life",
        top_n_final=3,
    )

    assert len(results) <= 3


@pytest.mark.asyncio
async def test_hybrid_search_ranks_are_sequential(db_conn, sample_policy_path: str) -> None:
    await _seed_document(db_conn, sample_policy_path)

    embedder = FakeEmbeddingProvider()
    results = await hybrid_search(
        conn=db_conn,
        embedder=embedder,
        query="bodily injury property damage",
        line_of_business="term_life",
        top_n_final=5,
    )

    ranks = [r.rank for r in results]
    assert ranks == list(range(1, len(results) + 1))


@pytest.mark.asyncio
async def test_hybrid_search_rrf_scores_descending(db_conn, sample_policy_path: str) -> None:
    await _seed_document(db_conn, sample_policy_path)

    embedder = FakeEmbeddingProvider()
    results = await hybrid_search(
        conn=db_conn,
        embedder=embedder,
        query="exclusions not covered",
        line_of_business="term_life",
        top_n_final=5,
    )

    if len(results) >= 2:
        scores = [r.rrf_score for r in results]
        assert scores == sorted(scores, reverse=True)


@pytest.mark.asyncio
async def test_hybrid_search_citation_format(db_conn, sample_policy_path: str) -> None:
    await _seed_document(db_conn, sample_policy_path)

    embedder = FakeEmbeddingProvider()
    results = await hybrid_search(
        conn=db_conn,
        embedder=embedder,
        query="deductible applies",
        line_of_business="term_life",
        top_n_final=3,
    )

    if results:
        citation = results[0].citation()
        assert "[" in citation
        assert "effective" in citation
        assert "2024" in citation


@pytest.mark.asyncio
async def test_hybrid_search_lob_filter_isolation(db_conn, sample_policy_path: str) -> None:
    """Chunks ingested as 'term_life' must not appear in 'ul' search results."""
    await _seed_document(db_conn, sample_policy_path, lob="term_life")

    embedder = FakeEmbeddingProvider()
    results = await hybrid_search(
        conn=db_conn,
        embedder=embedder,
        query="universal life premium flexibility death benefit",
        line_of_business="ul",  # different LOB
        top_n_final=5,
    )

    for r in results:
        assert r.line_of_business == "ul"


@pytest.mark.asyncio
async def test_hybrid_search_empty_query_returns_empty(db_conn) -> None:
    embedder = FakeEmbeddingProvider()
    results = await hybrid_search(
        conn=db_conn,
        embedder=embedder,
        query="",
        line_of_business="term_life",
    )
    assert results == []


@pytest.mark.asyncio
async def test_hybrid_search_result_has_required_fields(db_conn, sample_policy_path: str) -> None:
    await _seed_document(db_conn, sample_policy_path)

    embedder = FakeEmbeddingProvider()
    results = await hybrid_search(
        conn=db_conn,
        embedder=embedder,
        query="coverage agreement",
        line_of_business="term_life",
        top_n_final=1,
    )

    if results:
        r = results[0]
        assert r.chunk_id
        assert r.document_name
        assert r.content
        assert r.effective_date
        assert r.policy_version
        assert r.line_of_business == "term_life"
        assert 0.0 < r.rrf_score
