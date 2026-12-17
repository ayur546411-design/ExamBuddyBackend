"""
Elective Hub tables and the per-department on/off check.

The live service doesn't always run `alembic upgrade head` on deploy, so the API
creates its own tables on first use (same as banners, content requests and exam
timetables). Migration 019 creates the same tables for databases that do migrate.
"""
import logging
from typing import Optional, Set

from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.elective_hub import ElectiveHubSetting, UserElectiveSubject

logger = logging.getLogger(__name__)

_ready = False


def _create_tables(sync_session) -> None:
    conn = sync_session.connection()
    insp = inspect(conn)
    for table in (ElectiveHubSetting.__table__, UserElectiveSubject.__table__):
        if not insp.has_table(table.name):
            table.create(conn, checkfirst=True)


async def ensure_elective_hub_tables(db: AsyncSession) -> None:
    global _ready
    if _ready:
        return
    try:
        await db.run_sync(_create_tables)
        await db.commit()
    except Exception as exc:  # a second worker or the migration may have made them
        await db.rollback()
        logger.warning(f"[ElectiveHub] ensure tables skipped: {exc}")
    _ready = True


async def is_enabled(db: AsyncSession, department_id: Optional[str]) -> bool:
    if not department_id:
        return False
    row = await db.get(ElectiveHubSetting, department_id)
    return bool(row and row.enabled)


async def enabled_department_ids(db: AsyncSession) -> Set[str]:
    rows = (await db.execute(
        select(ElectiveHubSetting.department_id).where(ElectiveHubSetting.enabled == True)  # noqa: E712
    )).scalars().all()
    return set(rows)


async def student_has_subject(db: AsyncSession, user_id: str, department_id: str) -> bool:
    """True if this student added a subject from `department_id` to their Elective Hub."""
    from app.models.subject import Subject
    row = (await db.execute(
        select(UserElectiveSubject.id)
        .join(Subject, Subject.id == UserElectiveSubject.subject_id)
        .where(UserElectiveSubject.user_id == user_id, Subject.department_id == department_id)
        .limit(1)
    )).first()
    return row is not None


async def hub_allows_department(db: AsyncSession, user, department_id: Optional[str]) -> bool:
    """
    A student whose department has Elective Hub on may read other departments'
    subjects and material. Only called on the path that would otherwise refuse,
    so normal requests pay nothing.
    """
    own = getattr(user, "department_id", None)
    if not own or not department_id or own == department_id:
        return False
    try:
        await ensure_elective_hub_tables(db)
        return await is_enabled(db, own)
    except Exception as exc:
        logger.warning(f"[ElectiveHub] access check failed: {exc}")
        return False
