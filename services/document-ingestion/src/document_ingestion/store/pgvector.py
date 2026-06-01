"""
pgvector upsert logic.

Stores a document and its chunks in policy_documents and policy_chunks.

Re-ingestion safety (per CLAUDE.md):
  When the same s3_key is re-ingested:
    1. policy_documents row is updated to status='processing'
    2. All existing chunks for that document_id are marked is_active=FALSE
    3. New chunks are upserted with ON CONFLICT DO UPDATE (restores is_active=TRUE)
  Steps 2 and 3 run inside a single transaction so queries never see a window
  where a document has zero active chunks.

Vector formatting:
  pgvector accepts CAST('[0.1, 0.2, ...]' AS vector(1536)).
  We use ANSI CAST() syntax rather than PostgreSQL-specific :: to avoid
  SQLAlchemy parameter-binding conflicts with the :: operator.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date as _date

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from document_ingestion.chunker import PolicyChunk


def _to_date(value: str | None) -> _date | None:
    """Convert an ISO date string to datetime.date — asyncpg requires a native date object."""
    if not value:
        return None
    return _date.fromisoformat(value)


@dataclass
class DocumentMetadata:
    document_name: str
    line_of_business: str
    policy_version: str
    effective_date: str      # YYYY-MM-DD
    uploaded_by: str
    s3_key: str              # local:// path or real S3 key
    expiry_date: str | None = None
    file_size_bytes: int = 0
    content_type: str = "txt"
    checksum: str = ""


async def upsert_document(
    conn: AsyncConnection,
    meta: DocumentMetadata,
    chunks: list[PolicyChunk],
    embeddings: list[list[float]],
) -> str:
    """
    Atomically upsert a document and all its chunks.

    Returns the document_id (UUID string).
    """
    if len(chunks) != len(embeddings):
        raise ValueError(
            f"chunks ({len(chunks)}) and embeddings ({len(embeddings)}) must be same length"
        )

    start = time.monotonic()

    async with conn.begin():
        doc_id = await _upsert_policy_document(conn, meta)
        await _deactivate_existing_chunks(conn, doc_id)
        await _insert_chunks(conn, doc_id, meta, chunks, embeddings)
        await _finalise_document(conn, doc_id, len(chunks))
        await _write_ingestion_event(
            conn,
            doc_id=doc_id,
            event_type="ingestion_completed",
            status="success",
            chunk_count=len(chunks),
            duration_ms=int((time.monotonic() - start) * 1000),
        )

    return doc_id


async def write_ingestion_failure(
    conn: AsyncConnection,
    doc_id: str | None,
    error_category: str,
    error_message: str,
    s3_key: str,
) -> None:
    """Records a failed ingestion attempt. Called outside the main transaction."""
    async with conn.begin():
        if doc_id:
            await conn.execute(
                text(
                    "UPDATE policy_documents "
                    "SET status = :status, updated_at = NOW() "
                    "WHERE id = CAST(:id AS uuid)"
                ),
                {"status": f"{error_category}_failed", "id": doc_id},
            )
        await _write_ingestion_event(
            conn,
            doc_id=doc_id,
            event_type="ingestion_failed",
            status=error_category,
            error_message=error_message,
            chunk_count=None,
            duration_ms=None,
            source_path=s3_key,
        )


# ── Private helpers ───────────────────────────────────────────────────────────


async def _upsert_policy_document(conn: AsyncConnection, meta: DocumentMetadata) -> str:
    row = await conn.execute(
        text("""
            INSERT INTO policy_documents (
                s3_key, document_name, line_of_business, policy_version,
                effective_date, expiry_date, uploaded_by, status,
                file_size_bytes, content_type, checksum
            ) VALUES (
                :s3_key, :document_name, :lob, :policy_version,
                CAST(:effective_date AS date),
                CAST(:expiry_date AS date),
                :uploaded_by, 'processing',
                :file_size_bytes, :content_type, :checksum
            )
            ON CONFLICT (s3_key) DO UPDATE SET
                status        = 'processing',
                document_name = EXCLUDED.document_name,
                policy_version = EXCLUDED.policy_version,
                effective_date = EXCLUDED.effective_date,
                expiry_date   = EXCLUDED.expiry_date,
                checksum      = EXCLUDED.checksum,
                updated_at    = NOW()
            RETURNING id::text
        """),
        {
            "s3_key": meta.s3_key,
            "document_name": meta.document_name,
            "lob": meta.line_of_business,
            "policy_version": meta.policy_version,
            "effective_date": _to_date(meta.effective_date),
            "expiry_date": _to_date(meta.expiry_date),
            "uploaded_by": meta.uploaded_by,
            "file_size_bytes": meta.file_size_bytes,
            "content_type": meta.content_type,
            "checksum": meta.checksum,
        },
    )
    return row.scalar_one()


async def _deactivate_existing_chunks(conn: AsyncConnection, doc_id: str) -> None:
    await conn.execute(
        text(
            "UPDATE policy_chunks SET is_active = FALSE "
            "WHERE document_id = CAST(:doc_id AS uuid)"
        ),
        {"doc_id": doc_id},
    )


async def _insert_chunks(
    conn: AsyncConnection,
    doc_id: str,
    meta: DocumentMetadata,
    chunks: list[PolicyChunk],
    embeddings: list[list[float]],
) -> None:
    for chunk, embedding in zip(chunks, embeddings):
        vector_str = "[" + ",".join(f"{v:.8f}" for v in embedding) + "]"
        await conn.execute(
            text("""
                INSERT INTO policy_chunks (
                    document_id, chunk_index, content, embedding,
                    document_name, line_of_business, policy_version,
                    effective_date, section_heading, page_number, is_active
                ) VALUES (
                    CAST(:document_id AS uuid),
                    :chunk_index,
                    :content,
                    CAST(:embedding AS vector(1536)),
                    :document_name,
                    :lob,
                    :policy_version,
                    CAST(:effective_date AS date),
                    :section_heading,
                    :page_number,
                    TRUE
                )
                ON CONFLICT (document_id, chunk_index) DO UPDATE SET
                    content         = EXCLUDED.content,
                    embedding       = EXCLUDED.embedding,
                    section_heading = EXCLUDED.section_heading,
                    page_number     = EXCLUDED.page_number,
                    is_active       = TRUE,
                    ingested_at     = NOW()
            """),
            {
                "document_id": doc_id,
                "chunk_index": chunk.chunk_index,
                "content": chunk.content,
                "embedding": vector_str,
                "document_name": meta.document_name,
                "lob": meta.line_of_business,
                "policy_version": meta.policy_version,
                "effective_date": _to_date(meta.effective_date),
                "section_heading": chunk.section_heading,
                "page_number": chunk.page_number,
            },
        )


async def _finalise_document(conn: AsyncConnection, doc_id: str, chunk_count: int) -> None:
    await conn.execute(
        text(
            "UPDATE policy_documents "
            "SET status = 'active', chunk_count = :count, updated_at = NOW() "
            "WHERE id = CAST(:id AS uuid)"
        ),
        {"count": chunk_count, "id": doc_id},
    )


async def _write_ingestion_event(
    conn: AsyncConnection,
    *,
    doc_id: str | None,
    event_type: str,
    status: str,
    chunk_count: int | None = None,
    duration_ms: int | None = None,
    error_message: str | None = None,
    source_path: str | None = None,
) -> None:
    await conn.execute(
        text("""
            INSERT INTO ingestion_events (
                document_id, event_type, status,
                chunk_count, error_message, duration_ms, source_path
            ) VALUES (
                CAST(:doc_id AS uuid),
                :event_type, :status,
                :chunk_count, :error_message, :duration_ms, :source_path
            )
        """),
        {
            "doc_id": doc_id,
            "event_type": event_type,
            "status": status,
            "chunk_count": chunk_count,
            "error_message": error_message,
            "duration_ms": duration_ms,
            "source_path": source_path,
        },
    )
