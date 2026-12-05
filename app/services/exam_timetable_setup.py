"""
Creates the exam timetable tables on first use and loads the bundled timetable.

The live service doesn't always run `alembic upgrade head` on deploy (banners
and content requests work around that the same way), so the API makes sure its
tables exist. The bundled timetable is loaded only when the tables are created
here, so a timetable an admin deleted never comes back on a restart.
"""
import json
import logging
import os
from datetime import date

from sqlalchemy import inspect, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.department import Department
from app.models.exam_timetable import ExamTimetable, ExamTimetableEntry
from app.services.exam_timetable_matching import match_department

logger = logging.getLogger(__name__)

SEED_FILE = os.path.join(os.path.dirname(__file__), "..", "data", "exam_timetable_om516_2026.json")
_ADVISORY_LOCK_ID = 7_301_516  # any constant; keeps two workers from creating/seeding at once

_ready = False


def _missing_tables(sync_session) -> bool:
    insp = inspect(sync_session.connection())
    return not (insp.has_table(ExamTimetable.__tablename__) and insp.has_table(ExamTimetableEntry.__tablename__))


def _create_tables(sync_session) -> None:
    conn = sync_session.connection()
    ExamTimetable.__table__.create(conn, checkfirst=True)
    ExamTimetableEntry.__table__.create(conn, checkfirst=True)


async def seed_bundled_timetable(db: AsyncSession, published: bool = True) -> int:
    """Adds the bundled timetable with each branch matched to a department. Returns papers added."""
    if not os.path.exists(SEED_FILE):
        return 0
    with open(SEED_FILE, encoding="utf-8") as fh:
        data = json.load(fh)
    departments = [tuple(r) for r in (await db.execute(select(Department.id, Department.name, Department.code))).all()]
    meta = data["timetable"]
    tt = ExamTimetable(
        title=meta["title"], reference=meta.get("reference"), session=meta.get("session"),
        exam_time=meta.get("exam_time"), venue=meta.get("venue"), notes=meta.get("notes"),
        is_published=published,
    )
    db.add(tt)
    await db.flush()
    matched = {}
    for e in data["entries"]:
        key = e["branch_key"]
        if key not in matched:
            matched[key] = match_department(key, departments)
        db.add(ExamTimetableEntry(
            timetable_id=tt.id, department_id=matched[key], branch_key=key, branch_name=e["branch_name"],
            program=e.get("program"), semester_number=e["semester_number"],
            exam_date=date.fromisoformat(e["exam_date"]), course_code=e.get("course_code"),
            subject_name=e["subject_name"], student_count=e.get("student_count"),
        ))
    return len(data["entries"])


async def match_unassigned_entries(db: AsyncSession) -> int:
    """Gives papers with no department one, by branch name. Never changes a paper that has one."""
    departments = [tuple(r) for r in (await db.execute(select(Department.id, Department.name, Department.code))).all()]
    keys = (await db.execute(
        select(ExamTimetableEntry.branch_key).distinct().where(ExamTimetableEntry.department_id.is_(None))
    )).scalars().all()
    updated = 0
    for key in keys:
        dept_id = match_department(key, departments)
        if dept_id:
            res = await db.execute(
                update(ExamTimetableEntry)
                .where(ExamTimetableEntry.branch_key == key, ExamTimetableEntry.department_id.is_(None))
                .values(department_id=dept_id)
            )
            updated += res.rowcount or 0
    return updated


async def ensure_exam_tables(db: AsyncSession) -> None:
    global _ready
    if _ready:
        return
    try:
        if db.get_bind().dialect.name == "postgresql":
            await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _ADVISORY_LOCK_ID})
        if await db.run_sync(_missing_tables):
            await db.run_sync(_create_tables)
            added = await seed_bundled_timetable(db)
            logger.info(f"[ExamTimetable] created tables and loaded {added} papers")
        # Once per process: papers loaded before a department existed, or before
        # matching understood names like "Department of Information Technology".
        matched = await match_unassigned_entries(db)
        if matched:
            logger.info(f"[ExamTimetable] matched {matched} papers to departments")
        await db.commit()
        _ready = True
    except Exception as exc:
        await db.rollback()
        logger.exception(f"[ExamTimetable] ensure tables failed: {exc}")
        raise
