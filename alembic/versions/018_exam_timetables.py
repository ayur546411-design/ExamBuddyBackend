"""Add exam timetables and seed the Dec 2026 B.Tech. end-semester timetable

Revision ID: 018_exam_timetables
Revises: 017_add_ai_rewards_table
Create Date: 2026-12-05

Seeds OM No. 516/Exam/2026 dated 13.11.2026 (B.Tech. VII, V and III semester)
from app/data/exam_timetable_om516_2026.json, published, with each branch
matched to a row in `departments` by name. Branches that don't match stay
without a department until an admin maps them in the dashboard.
"""
import json
import os
import sys
import uuid
from datetime import date
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "018_exam_timetables"
down_revision: Union[str, Sequence[str], None] = "017_add_ai_rewards_table"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

BACKEND_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SEED_FILE = os.path.join(BACKEND_ROOT, "app", "data", "exam_timetable_om516_2026.json")


def upgrade() -> None:
    # The API also creates these tables at runtime (app/services/exam_timetable_setup.py),
    # so skip whatever already exists.
    insp = sa.inspect(op.get_bind())
    if insp.has_table("exam_timetables") and insp.has_table("exam_timetable_entries"):
        return
    op.create_table(
        "exam_timetables",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("reference", sa.String(), nullable=True),
        sa.Column("session", sa.String(), nullable=True),
        sa.Column("exam_time", sa.String(), nullable=True),
        sa.Column("venue", sa.String(), nullable=True),
        sa.Column("notes", sa.String(), nullable=True),
        sa.Column("is_published", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_table(
        "exam_timetable_entries",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("timetable_id", sa.String(), sa.ForeignKey("exam_timetables.id", ondelete="CASCADE"), nullable=False),
        sa.Column("department_id", sa.String(), sa.ForeignKey("departments.id", ondelete="SET NULL"), nullable=True),
        sa.Column("branch_key", sa.String(), nullable=False),
        sa.Column("branch_name", sa.String(), nullable=False),
        sa.Column("program", sa.String(), nullable=True),
        sa.Column("semester_number", sa.Integer(), nullable=False),
        sa.Column("exam_date", sa.Date(), nullable=False),
        sa.Column("course_code", sa.String(), nullable=True),
        sa.Column("subject_name", sa.String(), nullable=False),
        sa.Column("student_count", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_exam_timetable_entries_timetable_id", "exam_timetable_entries", ["timetable_id"])
    op.create_index("ix_exam_tt_entries_dept_sem", "exam_timetable_entries", ["department_id", "semester_number"])

    _seed()


def _seed() -> None:
    if not os.path.exists(SEED_FILE):
        return
    if BACKEND_ROOT not in sys.path:
        sys.path.insert(0, BACKEND_ROOT)
    from app.services.exam_timetable_matching import match_department

    with open(SEED_FILE, encoding="utf-8") as fh:
        data = json.load(fh)

    bind = op.get_bind()
    departments = [tuple(r) for r in bind.execute(sa.text("SELECT id, name, code FROM departments")).fetchall()]
    matched = {}

    timetables = sa.table(
        "exam_timetables",
        sa.column("id", sa.String), sa.column("title", sa.String), sa.column("reference", sa.String),
        sa.column("session", sa.String), sa.column("exam_time", sa.String), sa.column("venue", sa.String),
        sa.column("notes", sa.String), sa.column("is_published", sa.Boolean),
    )
    entries = sa.table(
        "exam_timetable_entries",
        sa.column("id", sa.String), sa.column("timetable_id", sa.String), sa.column("department_id", sa.String),
        sa.column("branch_key", sa.String), sa.column("branch_name", sa.String), sa.column("program", sa.String),
        sa.column("semester_number", sa.Integer), sa.column("exam_date", sa.Date), sa.column("course_code", sa.String),
        sa.column("subject_name", sa.String), sa.column("student_count", sa.Integer),
    )

    meta = data["timetable"]
    tt_id = str(uuid.uuid4())
    op.bulk_insert(timetables, [{
        "id": tt_id, "title": meta["title"], "reference": meta.get("reference"), "session": meta.get("session"),
        "exam_time": meta.get("exam_time"), "venue": meta.get("venue"), "notes": meta.get("notes"),
        "is_published": True,
    }])

    rows = []
    for e in data["entries"]:
        key = e["branch_key"]
        if key not in matched:
            matched[key] = match_department(key, departments)
        rows.append({
            "id": str(uuid.uuid4()), "timetable_id": tt_id, "department_id": matched[key],
            "branch_key": key, "branch_name": e["branch_name"], "program": e.get("program"),
            "semester_number": e["semester_number"], "exam_date": date.fromisoformat(e["exam_date"]),
            "course_code": e.get("course_code"), "subject_name": e["subject_name"],
            "student_count": e.get("student_count"),
        })
    op.bulk_insert(entries, rows)


def downgrade() -> None:
    op.drop_index("ix_exam_tt_entries_dept_sem", table_name="exam_timetable_entries")
    op.drop_index("ix_exam_timetable_entries_timetable_id", table_name="exam_timetable_entries")
    op.drop_table("exam_timetable_entries")
    op.drop_table("exam_timetables")
