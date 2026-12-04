"""Add content_requests table for students asking for missing syllabus / papers

Revision ID: 016_add_content_requests_table
Revises: 015_add_ai_usage_table
Create Date: 2026-12-04
"""
from typing import Sequence, Union

from alembic import op


revision: str = "016_add_content_requests_table"
down_revision: Union[str, Sequence[str], None] = "015_add_ai_usage_table"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Idempotent: the API also creates this table on first use if a deploy skipped migrations.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS content_requests (
            id VARCHAR PRIMARY KEY,
            user_id VARCHAR,
            user_name VARCHAR,
            kind VARCHAR(16) NOT NULL DEFAULT 'syllabus',
            department_id VARCHAR NOT NULL,
            semester_number INTEGER,
            subject_id VARCHAR,
            message TEXT,
            status VARCHAR(16) NOT NULL DEFAULT 'open',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            resolved_at TIMESTAMPTZ
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_content_requests_user_id ON content_requests (user_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_content_requests_department_id ON content_requests (department_id)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS content_requests")
