"""Add composite index on documents (subject_id, academic_year)

Revision ID: 012_doc_subject_year_index
Revises: 011_add_admin_users_table
Create Date: 2026-12-03

Subject-level paper lists filter by subject_id and sort/filter by
academic_year. Recommended in Technical_Debt_and_Recommendations.pdf
(the doc calls the column exam_year; the real column is academic_year).

IF NOT EXISTS keeps this safe to run if the index was created by hand.
"""
from typing import Sequence, Union
from alembic import op


revision: str = "012_doc_subject_year_index"
down_revision: Union[str, Sequence[str], None] = "011_add_admin_users_table"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_doc_subj_year "
        "ON documents (subject_id, academic_year)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_doc_subj_year")
