"""Add Elective Hub: per-department switch and students' added subjects

Revision ID: 019_elective_hub
Revises: 018_exam_timetables
Create Date: 2026-12-17

The API also creates these tables at runtime (app/services/elective_hub.py), so
skip whatever already exists.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "019_elective_hub"
down_revision: Union[str, Sequence[str], None] = "018_exam_timetables"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if not insp.has_table("elective_hub_settings"):
        op.create_table(
            "elective_hub_settings",
            sa.Column("department_id", sa.String(), primary_key=True),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("updated_by", sa.String(), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        )
    if not insp.has_table("user_elective_subjects"):
        op.create_table(
            "user_elective_subjects",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("user_id", sa.String(), nullable=False),
            sa.Column("subject_id", sa.String(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.UniqueConstraint("user_id", "subject_id", name="uq_user_elective_subject"),
        )
        op.create_index("ix_user_elective_subjects_user_id", "user_elective_subjects", ["user_id"])
        op.create_index("ix_user_elective_subjects_subject_id", "user_elective_subjects", ["subject_id"])


def downgrade() -> None:
    op.drop_table("user_elective_subjects")
    op.drop_table("elective_hub_settings")
