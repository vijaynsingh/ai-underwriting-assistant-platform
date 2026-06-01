"""initial schema

Creates all core tables for the AI Underwriting Assistant Platform.
Uses raw SQL DDL via op.execute() for pgvector-specific constructs
(vector column type, HNSW index, GENERATED ALWAYS AS tsvector)
that SQLAlchemy ORM does not natively support.

Revision ID: 0001
Revises:
Create Date: 2026-04-25 00:00:00.000000+00:00
"""

from collections.abc import Sequence
from typing import Union

from alembic import op

revision: str = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ── PostgreSQL extensions ─────────────────────────────────────────────────
    # vector: pgvector — required for policy_chunks.embedding column
    # uuid-ossp: gen_random_uuid() is available in pg13+ without this extension,
    #            but we include it for compatibility and explicitness.
    op.execute('CREATE EXTENSION IF NOT EXISTS vector')
    op.execute('CREATE EXTENSION IF NOT EXISTS "uuid-ossp"')

    # ── users ─────────────────────────────────────────────────────────────────
    # Caches Okta identity for FK references and audit display.
    # Source of truth for identity remains Okta — this is a read-through cache.
    op.execute("""
        CREATE TABLE users (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            okta_sub        VARCHAR(255) NOT NULL UNIQUE,
            email           VARCHAR(255) NOT NULL UNIQUE,
            full_name       VARCHAR(255),
            role            VARCHAR(50)  NOT NULL DEFAULT 'underwriter',
            is_active       BOOLEAN      NOT NULL DEFAULT TRUE,
            created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
            updated_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW()
        )
    """)
    op.execute("CREATE INDEX idx_users_okta_sub ON users (okta_sub)")
    op.execute("CREATE INDEX idx_users_email    ON users (email)")

    # ── underwriting_applications ─────────────────────────────────────────────
    # One row per insurance application submitted by an underwriter.
    op.execute("""
        CREATE TABLE underwriting_applications (
            id                  UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            external_ref        VARCHAR(255) UNIQUE,
            applicant_id        VARCHAR(255) NOT NULL,
            applicant_name      VARCHAR(255) NOT NULL,
            applicant_dob       DATE,
            applicant_address   TEXT,
            applicant_ssn_hash  VARCHAR(64),
            line_of_business    VARCHAR(50)  NOT NULL,
            requested_limit     NUMERIC(14,2) NOT NULL,   -- face_amount stored here
            requested_premium   NUMERIC(12,2),
            effective_date      DATE         NOT NULL,
            riders              TEXT[],
            raw_application     JSONB        NOT NULL DEFAULT '{}',
            submitted_by        UUID         REFERENCES users(id),
            submitted_at        TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
            status              VARCHAR(50)  NOT NULL DEFAULT 'submitted',
            created_at          TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
            updated_at          TIMESTAMPTZ  NOT NULL DEFAULT NOW()
        )
    """)
    op.execute("""
        CREATE INDEX idx_applications_applicant_id
            ON underwriting_applications (applicant_id)
    """)
    op.execute("""
        CREATE INDEX idx_applications_lob_status
            ON underwriting_applications (line_of_business, status)
    """)
    op.execute("""
        CREATE INDEX idx_applications_submitted_by
            ON underwriting_applications (submitted_by)
    """)

    # ── underwriting_assessments ──────────────────────────────────────────────
    # AI assessment output for an application. One-to-one with agent_runs
    # but kept separate to allow multiple assessment attempts per application.
    op.execute("""
        CREATE TABLE underwriting_assessments (
            id                          UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            application_id              UUID        NOT NULL
                                            REFERENCES underwriting_applications(id),
            run_id                      UUID        NOT NULL UNIQUE,
            status                      VARCHAR(50) NOT NULL DEFAULT 'processing',
            recommendation              VARCHAR(50),
            confidence_score            NUMERIC(5,4),
            reasoning_narrative         TEXT,
            underwriting_class          VARCHAR(50),
            table_rating                VARCHAR(10),
            flat_extra_per_thousand     NUMERIC(8,2),
            suggested_conditions        TEXT[],
            composite_risk_score        NUMERIC(6,2),
            risk_flags                  TEXT[],
            risk_scores                 JSONB,
            rule_results                JSONB,
            blocker_rules_failed        BOOLEAN     NOT NULL DEFAULT FALSE,
            retrieved_chunk_ids         UUID[],
            policy_context_summary      TEXT,
            human_review_required       BOOLEAN     NOT NULL DEFAULT FALSE,
            human_review_reason         TEXT,
            reviewer_id                 UUID        REFERENCES users(id),
            reviewer_decision           VARCHAR(50),
            reviewer_notes              TEXT,
            reviewed_at                 TIMESTAMPTZ,
            failure_node                VARCHAR(100),
            failure_reason              VARCHAR(100),
            partial_results             JSONB,
            failed_at                   TIMESTAMPTZ,
            workflow_version            VARCHAR(50) NOT NULL DEFAULT '1.0.0',
            llm_model                   VARCHAR(100),
            prompt_tokens               INTEGER,
            completion_tokens           INTEGER,
            total_duration_ms           INTEGER,
            created_at                  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at                  TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    op.execute("""
        CREATE INDEX idx_assessments_application_id
            ON underwriting_assessments (application_id)
    """)
    op.execute("""
        CREATE INDEX idx_assessments_status
            ON underwriting_assessments (status)
    """)
    op.execute("""
        CREATE INDEX idx_assessments_reviewer_id
            ON underwriting_assessments (reviewer_id)
        WHERE reviewer_id IS NOT NULL
    """)

    # ── policy_documents ──────────────────────────────────────────────────────
    # Metadata for ingested policy documents. Chunks reference this table.
    op.execute("""
        CREATE TABLE policy_documents (
            id                  UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            s3_key              TEXT        NOT NULL UNIQUE,
            document_name       TEXT        NOT NULL,
            line_of_business    VARCHAR(50) NOT NULL,
            policy_version      VARCHAR(50) NOT NULL,
            effective_date      DATE        NOT NULL,
            expiry_date         DATE,
            uploaded_by         TEXT        NOT NULL,
            uploaded_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            status              VARCHAR(20) NOT NULL DEFAULT 'pending',
            chunk_count         INTEGER,
            file_size_bytes     BIGINT,
            content_type        VARCHAR(100),
            checksum            VARCHAR(64),
            created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    op.execute("""
        CREATE INDEX idx_policy_documents_lob_status
            ON policy_documents (line_of_business, status, effective_date DESC)
    """)

    # ── policy_chunks ─────────────────────────────────────────────────────────
    # Vector embeddings and full-text search index for RAG retrieval.
    # Metadata is denormalized from policy_documents for query performance —
    # pgvector pre-filters run against this table directly without a JOIN.
    op.execute("""
        CREATE TABLE policy_chunks (
            id               UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            document_id      UUID        NOT NULL
                                 REFERENCES policy_documents(id) ON DELETE CASCADE,
            chunk_index      INTEGER     NOT NULL,
            content          TEXT        NOT NULL,
            content_tsv      TSVECTOR    GENERATED ALWAYS AS
                                 (to_tsvector('english', content)) STORED,
            embedding        vector(1536) NOT NULL,
            -- Denormalized metadata (intentional — avoids JOIN on every ANN query)
            document_name    TEXT        NOT NULL,
            line_of_business VARCHAR(50) NOT NULL,
            policy_version   VARCHAR(50) NOT NULL,
            effective_date   DATE        NOT NULL,
            section_heading  TEXT,
            page_number      INTEGER,
            -- Lifecycle
            ingested_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            is_active        BOOLEAN     NOT NULL DEFAULT TRUE,
            UNIQUE (document_id, chunk_index)
        )
    """)

    # HNSW index for approximate nearest neighbour search (cosine distance).
    # m=16, ef_construction=64 are the standard production defaults.
    # Build time: ~30s per 100K chunks. Query p99: <10ms at 500K chunks.
    op.execute("""
        CREATE INDEX idx_policy_chunks_embedding
            ON policy_chunks
            USING hnsw (embedding vector_cosine_ops)
            WITH (m = 16, ef_construction = 64)
    """)

    # GIN index for full-text search (keyword leg of hybrid search).
    op.execute("""
        CREATE INDEX idx_policy_chunks_tsv
            ON policy_chunks
            USING gin (content_tsv)
    """)

    # Composite index for the mandatory metadata pre-filter on every query.
    op.execute("""
        CREATE INDEX idx_policy_chunks_lob_active
            ON policy_chunks (line_of_business, is_active, effective_date DESC)
    """)

    op.execute("""
        CREATE INDEX idx_policy_chunks_document
            ON policy_chunks (document_id, chunk_index)
    """)

    # ── agent_runs ────────────────────────────────────────────────────────────
    # Tracks LangGraph workflow run lifecycle and Redis checkpoint linkage.
    op.execute("""
        CREATE TABLE agent_runs (
            id               UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            run_id           UUID        NOT NULL UNIQUE,
            application_id   UUID        NOT NULL
                                 REFERENCES underwriting_applications(id),
            assessment_id    UUID        REFERENCES underwriting_assessments(id),
            status           VARCHAR(50) NOT NULL DEFAULT 'queued',
            current_node     VARCHAR(100),
            iteration_count  INTEGER     NOT NULL DEFAULT 0,
            error_message    TEXT,
            started_at       TIMESTAMPTZ,
            completed_at     TIMESTAMPTZ,
            created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    op.execute("""
        CREATE INDEX idx_agent_runs_application_id
            ON agent_runs (application_id)
    """)
    op.execute("""
        CREATE INDEX idx_agent_runs_status
            ON agent_runs (status)
        WHERE status NOT IN ('complete', 'failed')
    """)

    # ── audit_events ──────────────────────────────────────────────────────────
    # INSERT-ONLY table. The application DB role has no UPDATE or DELETE
    # on this table — enforced at the role level, not in application code.
    # Stores classified error categories, not raw exceptions.
    op.execute("""
        CREATE TABLE audit_events (
            id               UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            event_id         UUID        NOT NULL UNIQUE DEFAULT gen_random_uuid(),
            trace_id         VARCHAR(255),
            run_id           UUID,
            application_id   UUID,
            assessment_id    UUID,
            user_id          UUID        REFERENCES users(id),
            actor            VARCHAR(50) NOT NULL,
            event_type       VARCHAR(100) NOT NULL,
            node             VARCHAR(100),
            event_data       JSONB,
            created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
            -- No updated_at: this table is INSERT-only by design
        )
    """)
    op.execute("""
        CREATE INDEX idx_audit_events_run_id
            ON audit_events (run_id)
        WHERE run_id IS NOT NULL
    """)
    op.execute("""
        CREATE INDEX idx_audit_events_application_id
            ON audit_events (application_id)
        WHERE application_id IS NOT NULL
    """)
    op.execute("""
        CREATE INDEX idx_audit_events_created_at
            ON audit_events (created_at DESC)
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS audit_events CASCADE")
    op.execute("DROP TABLE IF EXISTS agent_runs CASCADE")
    op.execute("DROP TABLE IF EXISTS policy_chunks CASCADE")
    op.execute("DROP TABLE IF EXISTS policy_documents CASCADE")
    op.execute("DROP TABLE IF EXISTS underwriting_assessments CASCADE")
    op.execute("DROP TABLE IF EXISTS underwriting_applications CASCADE")
    op.execute("DROP TABLE IF EXISTS users CASCADE")
    op.execute("DROP EXTENSION IF EXISTS vector")
