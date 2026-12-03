"""Merge the two migration branches into one head

Revision ID: 013_merge_heads
Revises: 009_credits_integer_to_float, 012_doc_subject_year_index
Create Date: 2026-12-03

Migration 010 was created off 3bb92709766e instead of 009, which left two
heads (009 and 011/012). With two heads `alembic upgrade head` (Render's
build command) refuses to run. This empty merge joins them.

If a database had only one branch applied, upgrading runs the other branch's
migrations: 007 (index recreate, made idempotent), 008 (already guarded) and
009 (credits INTEGER -> FLOAT, a safe widening) or 010-012 (index/table creates).
"""
from typing import Sequence, Union


revision: str = "013_merge_heads"
down_revision: Union[str, Sequence[str], None] = ("009_credits_integer_to_float", "012_doc_subject_year_index")
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
