"""Add ai_rewards table (AdMob rewarded-ad transactions)

Revision ID: 017_add_ai_rewards_table
Revises: 016_add_content_requests_table
Create Date: 2026-12-05
"""
from typing import Sequence, Union

from alembic import op


revision: str = "017_add_ai_rewards_table"
down_revision: Union[str, Sequence[str], None] = "016_add_content_requests_table"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Idempotent: the API also creates this table on first use.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS ai_rewards (
            transaction_id VARCHAR PRIMARY KEY,
            user_id VARCHAR NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS ai_rewards")
