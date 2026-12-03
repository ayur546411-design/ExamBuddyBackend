"""Allow subject codes to be reused across departments.

Revision ID: 007_scope_subject_code_uniqueness
Revises: 006_add_notifications_table
"""
from typing import Sequence, Union

from alembic import op

revision: str = '007_subject_code_scope'
down_revision: Union[str, Sequence[str], None] = ('006_add_notifications_table', '3bb92709766e')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # IF EXISTS / IF NOT EXISTS so this is safe on a database where it already ran
    # (needed since migration 013 merges this branch back into the main line).
    op.execute('DROP INDEX IF EXISTS ix_subjects_code')
    op.execute('CREATE INDEX IF NOT EXISTS ix_subjects_code ON subjects (code)')


def downgrade() -> None:
    op.drop_index('ix_subjects_code', table_name='subjects')
    op.create_index('ix_subjects_code', 'subjects', ['code'], unique=True)
