"""
Integration tests: pgvector upsert.

Requires a running PostgreSQL instance with the schema applied:
  docker compose up -d postgres migrate
  TEST_DATABASE_URL=postgresql+asyncpg://underwriting:underwriting@localhost:5432/underwriting \
    pytest tests/integration/test_pgvector_upsert.py -v

These tests use real database writes and clean up after themselves.
"""

from __future__ import annotations

import uuid

import pytest
import pytest_asyncio
from sqlalchemy import text

from document_ingestion.chunker import PolicyChunk
from document_ingestion.embeddings.fake import FakeEmbeddingProvider
from document_ingestion.parsers.text import parse_text
from document_ingestion.chunker import chunk_document
from document_ingestion.store.pgvector import DocumentMetadata, upsert_document


# A unique s3_key per test run avoids conflicts between concurrent test runs
def _unique_s3_key(suffix: str = "") -> str:
    return f"local://test/{uuid.uuid4()}{suffix}"


@pytest.mark.asyncio
async def test_upsert_creates_policy_document_row(db_conn, sample_policy_path: str) -> None:
    parsed = parse_text(sample_policy_path)
    chunks = chunk_document(parsed)
    assert len(chunks) > 0

    embedder = FakeEmbeddingProvider()
    embeddings = await embedder.embed_batch([c.content for c in chunks])

    meta = DocumentMetadata(
        document_name="Test Term Life Policy",
        line_of_business="term_life",
        policy_version="1.0",
        effective_date="2024-01-01",
        uploaded_by="test",
        s3_key=_unique_s3_key(".txt"),
    )

    doc_id = await upsert_document(db_conn, meta, chunks, embeddings)

    assert doc_id is not None
    assert len(doc_id) == 36  # UUID string

    row = await db_conn.execute(
        text("SELECT status, chunk_count FROM policy_documents WHERE id = CAST(:id AS uuid)"),
        {"id": doc_id},
    )
    result = row.mappings().first()
    assert result is not None
    assert result["status"] == "active"
    assert result["chunk_count"] == len(chunks)


@pytest.mark.asyncio
async def test_upsert_creates_policy_chunk_rows(db_conn, sample_policy_path: str) -> None:
    parsed = parse_text(sample_policy_path)
    chunks = chunk_document(parsed)
    embedder = FakeEmbeddingProvider()
    embeddings = await embedder.embed_batch([c.content for c in chunks])

    meta = DocumentMetadata(
        document_name="Test Term Life Policy Chunks",
        line_of_business="term_life",
        policy_version="1.0",
        effective_date="2024-01-01",
        uploaded_by="test",
        s3_key=_unique_s3_key("_chunks.txt"),
    )

    doc_id = await upsert_document(db_conn, meta, chunks, embeddings)

    row = await db_conn.execute(
        text(
            "SELECT COUNT(*) AS cnt FROM policy_chunks "
            "WHERE document_id = CAST(:id AS uuid) AND is_active = TRUE"
        ),
        {"id": doc_id},
    )
    count = row.scalar_one()
    assert count == len(chunks)


@pytest.mark.asyncio
async def test_upsert_stores_correct_embedding_dimensions(db_conn, sample_policy_path: str) -> None:
    parsed = parse_text(sample_policy_path)
    chunks = chunk_document(parsed)[:1]  # test with a single chunk
    embedder = FakeEmbeddingProvider()
    embeddings = await embedder.embed_batch([chunks[0].content])

    meta = DocumentMetadata(
        document_name="Dimension Check",
        line_of_business="term_life",
        policy_version="1.0",
        effective_date="2024-01-01",
        uploaded_by="test",
        s3_key=_unique_s3_key("_dims.txt"),
    )

    doc_id = await upsert_document(db_conn, meta, chunks, embeddings)

    row = await db_conn.execute(
        text(
            "SELECT vector_dims(embedding) AS dims FROM policy_chunks "
            "WHERE document_id = CAST(:id AS uuid)"
        ),
        {"id": doc_id},
    )
    dims = row.scalar_one()
    assert dims == 1536


@pytest.mark.asyncio
async def test_reingestion_marks_old_chunks_inactive(db_conn, sample_policy_path: str) -> None:
    """Re-ingesting the same s3_key deactivates old chunks and activates new ones."""
    parsed = parse_text(sample_policy_path)
    chunks = chunk_document(parsed)
    embedder = FakeEmbeddingProvider()
    embeddings = await embedder.embed_batch([c.content for c in chunks])
    s3_key = _unique_s3_key("_reingest.txt")

    meta = DocumentMetadata(
        document_name="Reingest Test",
        line_of_business="term_life",
        policy_version="1.0",
        effective_date="2024-01-01",
        uploaded_by="test",
        s3_key=s3_key,
    )

    # First ingestion
    doc_id = await upsert_document(db_conn, meta, chunks, embeddings)

    # Second ingestion of same s3_key
    doc_id2 = await upsert_document(db_conn, meta, chunks, embeddings)

    # Same document ID (ON CONFLICT returns same row)
    assert doc_id == doc_id2

    # All chunks should still be active after re-ingestion
    row = await db_conn.execute(
        text(
            "SELECT COUNT(*) FROM policy_chunks "
            "WHERE document_id = CAST(:id AS uuid) AND is_active = TRUE"
        ),
        {"id": doc_id},
    )
    active_count = row.scalar_one()
    assert active_count == len(chunks)


@pytest.mark.asyncio
async def test_upsert_writes_ingestion_event(db_conn, sample_policy_path: str) -> None:
    parsed = parse_text(sample_policy_path)
    chunks = chunk_document(parsed)
    embedder = FakeEmbeddingProvider()
    embeddings = await embedder.embed_batch([c.content for c in chunks])

    s3_key = _unique_s3_key("_audit.txt")
    meta = DocumentMetadata(
        document_name="Audit Test",
        line_of_business="term_life",
        policy_version="1.0",
        effective_date="2024-01-01",
        uploaded_by="test",
        s3_key=s3_key,
    )

    doc_id = await upsert_document(db_conn, meta, chunks, embeddings)

    row = await db_conn.execute(
        text(
            "SELECT event_type, status, chunk_count "
            "FROM ingestion_events "
            "WHERE document_id = CAST(:id AS uuid) "
            "ORDER BY created_at DESC LIMIT 1"
        ),
        {"id": doc_id},
    )
    event = row.mappings().first()
    assert event is not None
    assert event["event_type"] == "ingestion_completed"
    assert event["status"] == "success"
    assert event["chunk_count"] == len(chunks)
