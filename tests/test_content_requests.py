"""Content requests: students ask for a missing syllabus, admins see grouped counts."""
import types

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.v1.endpoints import content_requests as cr
from app.models.content_request import ContentRequest
from app.models.department import Department
from app.models.school import School
from app.models.subject import Subject


def user(uid, name="Student", admin=False):
    return types.SimpleNamespace(id=uid, full_name=name, role="admin" if admin else "student", is_admin=admin)


@pytest_asyncio.fixture
async def db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        for t in (School.__table__, Department.__table__):
            await conn.run_sync(lambda c, t=t: t.create(c, checkfirst=True))
    cr._table_ready = False
    Session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with Session() as s:
        s.add(School(id="sch1", name="School of Social Sciences", code="SSS"))
        s.add(Department(id="pol", school_id="sch1", name="Political Science", code="POL"))
        await s.commit()
        yield s
    await engine.dispose()


@pytest.mark.asyncio
async def test_request_dedupes_per_student_and_counts_everyone(db):
    body = cr.RequestCreate(kind="syllabus", department_id="pol", semester_number=1)
    a = await cr.create_request(body, db=db, current_user=user("u1", "Asha"))
    assert a.already_requested is False and a.request_count == 1

    again = await cr.create_request(body, db=db, current_user=user("u1", "Asha"))
    assert again.already_requested is True and again.id == a.id and again.request_count == 1

    b = await cr.create_request(body, db=db, current_user=user("u2", "Ravi"))
    assert b.request_count == 2

    other_sem = await cr.create_request(
        cr.RequestCreate(kind="syllabus", department_id="pol", semester_number=2), db=db, current_user=user("u1"))
    assert other_sem.request_count == 1

    mine = await cr.my_requests(db=db, current_user=user("u1"))
    assert {(m.semester_number, m.status) for m in mine} == {(1, "open"), (2, "open")}


@pytest.mark.asyncio
async def test_unknown_department_is_rejected(db):
    with pytest.raises(HTTPException) as exc:
        await cr.create_request(cr.RequestCreate(department_id="nope"), db=db, current_user=user("u1"))
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_admin_sees_groups_and_can_mark_done(db):
    body = cr.RequestCreate(kind="syllabus", department_id="pol", semester_number=1, message="please add")
    for uid in ("u1", "u2", "u3"):
        await cr.create_request(body, db=db, current_user=user(uid, uid.upper()))
    await cr.create_request(cr.RequestCreate(kind="pyq", department_id="pol", semester_number=1),
                            db=db, current_user=user("u1"))

    with pytest.raises(HTTPException) as exc:
        await cr.list_requests(db=db, current_user=user("u1"))
    assert exc.value.status_code == 403

    admin = user("a", "Admin", admin=True)
    groups = await cr.list_requests(status_filter="open", db=db, current_user=admin)
    assert [(g.kind, g.count) for g in groups] == [("syllabus", 3), ("pyq", 1)]
    top = groups[0]
    assert top.department_name == "Political Science" and top.school_name == "School of Social Sciences"
    assert len(top.requesters) == 3 and top.requesters[0].message == "please add"

    res = await cr.resolve_group(
        cr.GroupUpdate(kind="syllabus", department_id="pol", semester_number=1, status="done"),
        db=db, current_user=admin)
    assert res["updated"] == 3
    open_now = await cr.list_requests(status_filter="open", db=db, current_user=admin)
    assert [g.kind for g in open_now] == ["pyq"]

    # After it's done, a student can ask again (e.g. something is still missing)
    again = await cr.create_request(body, db=db, current_user=user("u1"))
    assert again.already_requested is False and again.request_count == 1
