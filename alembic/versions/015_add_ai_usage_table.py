"""Add ai_usage table for the daily Ask AI allowance

Revision ID: 015_add_ai_usage_table
Revises: 014_add_banners_table
Create Date: 2026-12-04
"""
from typing import Sequence, Union

from alembic import op


revision: str = "015_add_ai_usage_table"
down_revision: Union[str, Sequence[str], None] = "014_add_banners_table"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Idempotent: the API also creates this table on first use if a deploy skipped migrations.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS ai_usage (
            user_id VARCHAR NOT NULL,
            day VARCHAR(10) NOT NULL,
            kind VARCHAR(16) NOT NULL,
            count INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (user_id, day, kind)
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS ai_usage")
