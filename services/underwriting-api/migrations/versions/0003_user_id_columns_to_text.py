"""change user FK columns to TEXT

submitted_by, reviewer_id, and audit_events.user_id were UUID REFERENCES users(id).
In production, Okta sub claims are not UUIDs; in local dev, X-Dev-User is a plain
string.  Storing user identifiers as TEXT is more correct and removes the FK
constraint that required a populated users table.

Revision ID: 0003
Revises: 0002
Create Date: 2026-04-30 00:00:00.000000+00:00
"""

from collections.abc import Sequence
from typing import Union

from alembic import op

revision: str = "0003"
down_revision: Union[str, None] = "0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # underwriting_applications.submitted_by: UUID FK → TEXT
    op.execute("""
        ALTER TABLE underwriting_applications
            DROP CONSTRAINT IF EXISTS underwriting_applications_submitted_by_fkey
    """)
    op.execute("""
        ALTER TABLE underwriting_applications
            ALTER COLUMN submitted_by TYPE TEXT
            USING submitted_by::text
    """)

    # underwriting_assessments.reviewer_id: UUID FK → TEXT
    op.execute("""
        ALTER TABLE underwriting_assessments
            DROP CONSTRAINT IF EXISTS underwriting_assessments_reviewer_id_fkey
    """)
    op.execute("""
        DROP INDEX IF EXISTS idx_assessments_reviewer_id
    """)
    op.execute("""
        ALTER TABLE underwriting_assessments
            ALTER COLUMN reviewer_id TYPE TEXT
            USING reviewer_id::text
    """)
    op.execute("""
        CREATE INDEX idx_assessments_reviewer_id
            ON underwriting_assessments (reviewer_id)
        WHERE reviewer_id IS NOT NULL
    """)

    # audit_events.user_id: UUID FK → TEXT
    op.execute("""
        ALTER TABLE audit_events
            DROP CONSTRAINT IF EXISTS audit_events_user_id_fkey
    """)
    op.execute("""
        ALTER TABLE audit_events
            ALTER COLUMN user_id TYPE TEXT
            USING user_id::text
    """)


def downgrade() -> None:
    # Reversing TEXT → UUID requires all values to already be valid UUIDs.
    # In practice this migration is not reversed in production.
    op.execute("""
        ALTER TABLE underwriting_applications
            ALTER COLUMN submitted_by TYPE UUID
            USING submitted_by::uuid
    """)
    op.execute("""
        ALTER TABLE underwriting_assessments
            ALTER COLUMN reviewer_id TYPE UUID
            USING reviewer_id::uuid
    """)
    op.execute("""
        ALTER TABLE audit_events
            ALTER COLUMN user_id TYPE UUID
            USING user_id::uuid
    """)
