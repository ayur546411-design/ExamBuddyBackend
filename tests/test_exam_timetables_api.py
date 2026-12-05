"""Exam timetable API: admin import/edit/publish, branch-to-department mapping, and the student feed."""
import json
import os

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.endpoints.users import get_current_user
from app.db.session import get_db
from app.main import app
from app.models.department import Department
from app.models.exam_timetable import ExamTimetable, ExamTimetableEntry
from app.models.school import School
from app.models.user import UserRoleEnum
from app.services.exam_timetable_matching import match_department

SEED = os.path.join(os.path.dirname(__file__), "..", "app", "data", "exam_timetable_om516_2026.json")
DEPTS = [
    "Information Technology", "VFX", "AI&DS", "Computer Science & Engineering",
    "Computer Science & Information Technology", "Civil Engineering", "Mechanical Engineering",
    "Chemical Engineering", "Electronics & Communication Engineering",
    "Industrial & Production Engineering", "Electical Engineering",
]
B = "/api/v1/exam-timetables"


class FakeUser:
    def __init__(self, admin):
        self.id = "u1"
        self.role = UserRoleEnum.admin if admin else "student"
        self.is_admin = admin


@pytest_asyncio.fixture
async def client():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        for t in (School.__table__, Department.__table__, ExamTimetable.__table__, ExamTimetableEntry.__table__):
            await conn.run_sync(t.create)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    async with Session() as s:
        s.add(School(id="s1", name="SoET", code="SOET"))
        for i, name in enumerate(DEPTS):
            s.add(Department(id=f"d{i}", school_id="s1", name=name, code=f"C{i}"))
        await s.commit()

    async def _db():
        async with Session() as s:
            yield s

    state = {"admin": True}
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = lambda: FakeUser(state["admin"])
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        c.state = state
        yield c
    app.dependency_overrides.clear()
    await engine.dispose()


def seed_payload(published=True):
    with open(SEED, encoding="utf-8") as fh:
        data = json.load(fh)
    data["timetable"]["is_published"] = published
    return data


def test_matching_names_and_ambiguity():
    rows = [(f"d{i}", n, None) for i, n in enumerate(DEPTS)]
    assert match_department("IT", rows) == "d0"      # not "Computer Science & Information Technology"
    assert match_department("AVFX", rows) == "d1"
    assert match_department("AIDS", rows) == "d2"
    assert match_department("EE", rows) == "d10"     # misspelt department name still matches
    assert match_department("IT", rows + [("dx", "Information Technology", None)]) is None
    assert match_department("UNKNOWN", rows) is None


@pytest.mark.asyncio
async def test_import_matches_every_branch_and_student_sees_own_department(client):
    r = await client.post(f"{B}/import", json=seed_payload())
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["entry_count"] == 236 and body["unmatched_count"] == 0
    assert len(body["branches"]) == 10

    feed = (await client.get(f"{B}/active", params={"department_id": "d0", "semester_number": 5})).json()
    assert [e["course_code"] for e in feed[0]["entries"]] == ["ITUETT1", "ITUETT2", "ITUETT3", "ITUETK3", "ITUETK4", "ITUETK7"]
    assert all(e["department_id"] == "d0" for e in feed[0]["entries"])
    assert (await client.get(f"{B}/active", params={"department_id": "d4"})).json() == []


@pytest.mark.asyncio
async def test_students_cannot_manage(client):
    client.state["admin"] = False
    assert (await client.post(f"{B}/import", json=seed_payload())).status_code == 403
    assert (await client.get(f"{B}/")).status_code == 403


@pytest.mark.asyncio
async def test_publish_edit_and_branch_mapping(client):
    tid = (await client.post(f"{B}/import", json=seed_payload(published=False))).json()["id"]
    assert (await client.get(f"{B}/active", params={"department_id": "d0"})).json() == []
    await client.patch(f"{B}/{tid}", json={"is_published": True})
    assert len((await client.get(f"{B}/active", params={"department_id": "d0"})).json()[0]["entries"]) == 20

    r = await client.post(f"{B}/{tid}/entries", json={"branch_key": "IT", "branch_name": "Information Technology",
                                                    "semester_number": 5, "exam_date": "2026-12-26", "subject_name": "TEST"})
    assert r.status_code == 201 and r.json()["department_id"] == "d0"
    eid = r.json()["id"]
    assert (await client.patch(f"{B}/{tid}/entries/{eid}", json={"subject_name": ""})).status_code == 400
    assert (await client.patch(f"{B}/{tid}/entries/{eid}", json={"exam_date": "2026-12-27"})).json()["exam_date"] == "2026-12-27"
    assert (await client.delete(f"{B}/{tid}/entries/{eid}")).status_code == 204

    assert (await client.put(f"{B}/{tid}/branches/AVFX", json={"department_id": None})).json()["unmatched_count"] == 6
    assert (await client.put(f"{B}/{tid}/branches/AVFX", json={"department_id": "nope"})).status_code == 400
    assert (await client.post(f"{B}/{tid}/rematch")).json()["unmatched_count"] == 0

    assert (await client.delete(f"{B}/{tid}")).status_code == 204
    assert (await client.get(f"{B}/")).json() == []
