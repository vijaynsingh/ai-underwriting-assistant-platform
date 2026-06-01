"""ingestion_events table

Separate audit table for document ingestion pipeline events.
Kept distinct from audit_events (which tracks workflow decisions) because
ingestion events have different retention, querying, and alerting patterns.

Revision ID: 0002
Revises: 0001
Create Date: 2026-04-25 00:01:00.000000+00:00
"""

from collections.abc import Sequence
from typing import Union

from alembic import op

revision: str = "0002"
down_revision: Union[str, None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE ingestion_events (
            id              UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            document_id     UUID        REFERENCES policy_documents(id) ON DELETE SET NULL,
            event_type      VARCHAR(50) NOT NULL,
            status          VARCHAR(50) NOT NULL,
            source_path     TEXT,
            chunk_count     INTEGER,
            error_message   TEXT,
            error_category  VARCHAR(50),
            duration_ms     INTEGER,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)

    op.execute("""
        CREATE INDEX idx_ingestion_events_document_id
            ON ingestion_events (document_id)
        WHERE document_id IS NOT NULL
    """)

    op.execute("""
        CREATE INDEX idx_ingestion_events_status
            ON ingestion_events (status, created_at DESC)
    """)

    op.execute("""
        CREATE INDEX idx_ingestion_events_created_at
            ON ingestion_events (created_at DESC)
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS ingestion_events CASCADE")
