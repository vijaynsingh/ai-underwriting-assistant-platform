"""
document-ingestion — Phase 2 implementation.

Endpoints:
  GET  /health                   liveness probe
  GET  /ready                    readiness probe (DB check)
  POST /ingest                   trigger ingestion from a local file path
  GET  /documents                list all ingested documents
  GET  /documents/{doc_id}       single document status
  POST /search                   hybrid search (RAG smoke test / agent use)
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from typing import Any, Optional

from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.responses import JSONResponse
from prometheus_client import make_asgi_app
from pydantic import BaseModel
from sqlalchemy import text
from structlog.contextvars import clear_contextvars

from document_ingestion.config import get_settings
from document_ingestion.db.session import engine, get_conn
from document_ingestion.embeddings.factory import get_embedding_provider
from document_ingestion.pipeline import IngestionRequest, IngestionResult, run_ingestion
from document_ingestion.retrieval.hybrid import hybrid_search
from underwriting_shared.logging import configure_logging, get_logger
from underwriting_shared.models import LineOfBusiness

log = get_logger(__name__)
settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):  # type: ignore[no-untyped-def]
    configure_logging(
        settings.service_name,
        settings.service_version,
        settings.environment,
        settings.log_level,
    )
    log.info(
        "service_startup",
        message=f"{settings.service_name} v{settings.service_version} starting",
    )
    yield
    log.info("service_shutdown", message=f"{settings.service_name} shutting down")
    await engine.dispose()
    clear_contextvars()


app = FastAPI(
    title="Document Ingestion",
    description="Policy document ingestion and RAG retrieval — AI Underwriting Assistant Platform",
    version=settings.service_version,
    lifespan=lifespan,
    docs_url="/docs" if settings.environment == "local" else None,
    redoc_url="/redoc" if settings.environment == "local" else None,
)

app.mount("/metrics", make_asgi_app())


# ── Request / Response models ─────────────────────────────────────────────────


class IngestRequest(BaseModel):
    source_path: str
    document_name: str
    line_of_business: LineOfBusiness
    policy_version: str
    effective_date: str          # YYYY-MM-DD
    expiry_date: Optional[str] = None
    uploaded_by: str = "system"


class IngestResponse(BaseModel):
    document_id: str
    document_name: str
    chunk_count: int
    duration_ms: int
    status: str


class SearchRequest(BaseModel):
    query: str
    line_of_business: LineOfBusiness
    top_k: int = 8


class SearchResult(BaseModel):
    chunk_id: str
    document_name: str
    content: str
    section_heading: Optional[str]
    page_number: Optional[int]
    effective_date: str
    policy_version: str
    line_of_business: str
    rrf_score: float
    rank: int
    citation: str


# ── Endpoints ─────────────────────────────────────────────────────────────────


@app.get("/health", response_model=None)
async def health() -> JSONResponse:
    return JSONResponse({
        "status": "ok",
        "service": settings.service_name,
        "version": settings.service_version,
        "environment": settings.environment,
    })


@app.get("/ready", response_model=None)
async def readiness() -> JSONResponse:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        db_status: dict[str, Any] = {"status": "ok"}
    except Exception as exc:
        log.warning("readiness_db_unreachable", message=str(exc))
        return JSONResponse(
            {"status": "error", "database": {"status": "unreachable"}},
            status_code=503,
        )
    return JSONResponse({
        "status": "ok",
        "service": settings.service_name,
        "version": settings.service_version,
        "database": db_status,
    })


@app.post("/ingest", response_model=IngestResponse)
async def ingest_document(request: IngestRequest) -> IngestResponse:
    """
    Trigger ingestion from a local file path.

    In production this endpoint would be replaced (or augmented) by an SQS
    consumer that receives S3 EventBridge notifications. For Phase 2 local
    development it reads directly from the filesystem.

    The operation runs synchronously so the response contains the final result.
    For large corpora, move to BackgroundTasks or a task queue (Phase 3).
    """
    if not os.path.exists(request.source_path):
        raise HTTPException(
            status_code=422,
            detail=f"File not found: {request.source_path}",
        )

    embedder = get_embedding_provider(settings)
    pipeline_req = IngestionRequest(
        source_path=request.source_path,
        document_name=request.document_name,
        line_of_business=request.line_of_business,
        policy_version=request.policy_version,
        effective_date=request.effective_date,
        expiry_date=request.expiry_date,
        uploaded_by=request.uploaded_by,
    )

    try:
        async with engine.connect() as conn:
            result: IngestionResult = await run_ingestion(pipeline_req, embedder, conn)
    except Exception as exc:
        log.error("ingest_endpoint_failed", message=str(exc))
        raise HTTPException(status_code=500, detail=f"Ingestion failed: {type(exc).__name__}")

    return IngestResponse(
        document_id=result.document_id,
        document_name=result.document_name,
        chunk_count=result.chunk_count,
        duration_ms=result.duration_ms,
        status=result.status,
    )


@app.get("/documents", response_model=None)
async def list_documents() -> JSONResponse:
    """List all policy documents with their ingestion status."""
    async with engine.connect() as conn:
        rows = await conn.execute(
            text("""
                SELECT
                    id::text, document_name, line_of_business,
                    policy_version, effective_date::text,
                    status, chunk_count,
                    uploaded_at::text, updated_at::text
                FROM policy_documents
                ORDER BY uploaded_at DESC
                LIMIT 100
            """)
        )
        docs = [dict(r._mapping) for r in rows]

    return JSONResponse({"documents": docs, "total": len(docs)})


@app.get("/documents/{document_id}", response_model=None)
async def get_document(document_id: str) -> JSONResponse:
    """Get status and metadata for a single document."""
    async with engine.connect() as conn:
        row = await conn.execute(
            text("""
                SELECT
                    id::text, document_name, line_of_business,
                    policy_version, effective_date::text,
                    status, chunk_count, file_size_bytes,
                    checksum, uploaded_at::text, updated_at::text
                FROM policy_documents
                WHERE id = CAST(:doc_id AS uuid)
            """),
            {"doc_id": document_id},
        )
        doc = row.mappings().first()

    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    return JSONResponse(dict(doc))


@app.post("/search", response_model=list[SearchResult])
async def search(request: SearchRequest) -> list[SearchResult]:
    """
    Hybrid RAG search endpoint.

    Runs pgvector ANN + PostgreSQL FTS with RRF fusion.
    Used by the underwriting-agent in Phase 3 and as a smoke test here.
    """
    embedder = get_embedding_provider(settings)

    async with engine.connect() as conn:
        chunks = await hybrid_search(
            conn=conn,
            embedder=embedder,
            query=request.query,
            line_of_business=request.line_of_business,
            top_k_semantic=settings.rag_top_k_semantic,
            top_k_keyword=settings.rag_top_k_keyword,
            top_n_final=request.top_k,
            rrf_k=settings.rag_rrf_k,
        )

    return [
        SearchResult(
            chunk_id=c.chunk_id,
            document_name=c.document_name,
            content=c.content,
            section_heading=c.section_heading,
            page_number=c.page_number,
            effective_date=c.effective_date,
            policy_version=c.policy_version,
            line_of_business=c.line_of_business,
            rrf_score=c.rrf_score,
            rank=c.rank,
            citation=c.citation(),
        )
        for c in chunks
    ]
