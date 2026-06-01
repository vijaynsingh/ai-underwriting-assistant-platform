"""
Ingestion pipeline orchestrator.

Flow (per CLAUDE.md):
  local file / S3 download
    → parse (PDF / DOCX / TXT)
    → chunk (RecursiveCharacterTextSplitter, 400 tok / 50 overlap)
    → embed (OpenAI text-embedding-3-small or FakeEmbeddingProvider)
    → upsert (policy_documents + policy_chunks, atomically)
    → audit record (ingestion_events)

Failure handling:
  - parse_failed  → write ingestion_events row, re-raise
  - embed_failed  → write ingestion_events row, re-raise
  - db_failed     → write ingestion_events row (best-effort), re-raise

The caller (FastAPI background task or future SQS consumer) decides
whether to retry or dead-letter based on the raised exception.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass

from structlog.contextvars import bind_contextvars

from document_ingestion.chunker import chunk_document
from document_ingestion.embeddings.base import EmbeddingProvider
from document_ingestion.parsers.factory import get_parser
from document_ingestion.store.pgvector import (
    DocumentMetadata,
    upsert_document,
    write_ingestion_failure,
)
from underwriting_shared.logging import get_logger
from underwriting_shared.metrics_registry import (
    document_ingestion_duration,
    document_ingestion_total,
)

log = get_logger(__name__)


@dataclass
class IngestionRequest:
    source_path: str           # absolute or relative file path (local dev)
    document_name: str
    line_of_business: str      # must match LineOfBusiness literal
    policy_version: str
    effective_date: str        # YYYY-MM-DD
    uploaded_by: str = "system"
    expiry_date: str | None = None


@dataclass
class IngestionResult:
    document_id: str
    document_name: str
    chunk_count: int
    duration_ms: int
    status: str = "active"


async def run_ingestion(
    request: IngestionRequest,
    embedder: EmbeddingProvider,
    conn,  # AsyncConnection
) -> IngestionResult:
    """
    Execute the full ingestion pipeline for one document.

    `conn` is an open AsyncConnection from the caller (FastAPI dependency
    or test fixture). The upsert step manages its own transaction internally.
    """
    bind_contextvars(source_path=request.source_path)
    t0 = time.monotonic()
    doc_id: str | None = None

    try:
        # ── Step 1: Parse ─────────────────────────────────────────────────────
        log.info("ingestion_parse_started", message=f"Parsing {request.source_path}")
        parser = get_parser(request.source_path)
        try:
            parsed = parser.parse(request.source_path)
        except Exception as exc:
            log.error("ingestion_parse_failed", message=str(exc))
            document_ingestion_total.labels(
                status="parse_failed", lob=request.line_of_business
            ).inc()
            await write_ingestion_failure(
                conn,
                doc_id=None,
                error_category="parse_failed",
                error_message=_safe_error(exc),
                s3_key=request.source_path,
            )
            raise

        log.info(
            "ingestion_parse_completed",
            message=f"Parsed {len(parsed.blocks)} blocks from {parsed.content_type}",
            block_count=len(parsed.blocks),
        )

        # ── Step 2: Chunk ─────────────────────────────────────────────────────
        chunks = chunk_document(parsed)
        if not chunks:
            raise ValueError(f"Document produced zero chunks: {request.source_path}")

        log.info("ingestion_chunked", message=f"Produced {len(chunks)} chunks", chunk_count=len(chunks))

        # ── Step 3: Embed ─────────────────────────────────────────────────────
        log.info("ingestion_embed_started", message=f"Embedding {len(chunks)} chunks")
        try:
            embeddings = await embedder.embed_batch([c.content for c in chunks])
        except Exception as exc:
            log.error("ingestion_embed_failed", message=str(exc))
            document_ingestion_total.labels(
                status="embed_failed", lob=request.line_of_business
            ).inc()
            await write_ingestion_failure(
                conn,
                doc_id=None,
                error_category="embed_failed",
                error_message=_safe_error(exc),
                s3_key=request.source_path,
            )
            raise

        log.info("ingestion_embed_completed", message=f"Embedded {len(embeddings)} vectors")

        # ── Step 4: Upsert ────────────────────────────────────────────────────
        meta = DocumentMetadata(
            document_name=request.document_name,
            line_of_business=request.line_of_business,
            policy_version=request.policy_version,
            effective_date=request.effective_date,
            expiry_date=request.expiry_date,
            uploaded_by=request.uploaded_by,
            s3_key=_make_s3_key(request.source_path),
            file_size_bytes=parsed.file_size_bytes,
            content_type=parsed.content_type,
            checksum=parsed.checksum,
        )

        try:
            doc_id = await upsert_document(conn, meta, chunks, embeddings)
        except Exception as exc:
            log.error("ingestion_db_failed", message=str(exc))
            # Best-effort audit write (may fail if DB is totally down)
            try:
                await write_ingestion_failure(
                    conn,
                    doc_id=None,
                    error_category="db_failed",
                    error_message=_safe_error(exc),
                    s3_key=request.source_path,
                )
            except Exception:
                pass
            raise

        duration_ms = int((time.monotonic() - t0) * 1000)
        document_ingestion_total.labels(status="active", lob=request.line_of_business).inc()
        document_ingestion_duration.labels(lob=request.line_of_business).observe(
            duration_ms / 1000.0
        )
        log.info(
            "ingestion_completed",
            message=f"Ingested {len(chunks)} chunks in {duration_ms}ms",
            document_id=doc_id,
            chunk_count=len(chunks),
            duration_ms=duration_ms,
        )

        return IngestionResult(
            document_id=doc_id,
            document_name=request.document_name,
            chunk_count=len(chunks),
            duration_ms=duration_ms,
        )

    finally:
        bind_contextvars(source_path=None)  # clear for next request


def _make_s3_key(source_path: str) -> str:
    """
    For local dev, use local://{absolute_path} as the s3_key.
    In production this would be the real S3 object key.
    """
    abs_path = os.path.abspath(source_path)
    return f"local://{abs_path}"


def _safe_error(exc: Exception) -> str:
    """Sanitised error string — no raw stack traces in audit records."""
    return f"{type(exc).__name__}: {str(exc)[:200]}"
