"""Add banners table for the app's Home banner slider

Revision ID: 014_add_banners_table
Revises: 013_merge_heads
Create Date: 2026-12-04
"""
from typing import Sequence, Union

from alembic import op


revision: str = "014_add_banners_table"
down_revision: Union[str, Sequence[str], None] = "013_merge_heads"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Idempotent: the API also creates this table on first use if a deploy skipped migrations.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS banners (
            id VARCHAR PRIMARY KEY,
            title VARCHAR,
            subtitle VARCHAR,
            tag VARCHAR,
            image_url VARCHAR,
            image_public_id VARCHAR,
            bg_color VARCHAR,
            cta_label VARCHAR,
            link_type VARCHAR NOT NULL DEFAULT 'none',
            link_value VARCHAR,
            department_id VARCHAR,
            semester_id VARCHAR,
            starts_at TIMESTAMPTZ,
            ends_at TIMESTAMPTZ,
            is_active BOOLEAN NOT NULL DEFAULT TRUE,
            sort_order INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMPTZ DEFAULT now(),
            updated_at TIMESTAMPTZ DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_banners_department_id ON banners (department_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_banners_semester_id ON banners (semester_id)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS banners")
