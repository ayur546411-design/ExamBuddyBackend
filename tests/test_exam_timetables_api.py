"""Exam timetable API: admin import/edit/publish, branch-to-department mapping, and the student feed."""
import json
import os

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.endpoints.users import get_current_user
from app.db.session import get_db
from app.main import app
from app.models.department import Department
from app.models.exam_timetable import ExamTimetable, ExamTimetableEntry
from app.models.school import School
from app.models.user import UserRoleEnum
from app.services import exam_timetable_setup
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


@pytest.fixture(autouse=True)
def _reset_setup_flag(monkeypatch):
    monkeypatch.setattr(exam_timetable_setup, "_ready", False)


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


@pytest.mark.asyncio
async def test_tables_created_and_seeded_once_when_missing():
    """The live database may not have run the migration: the API creates the tables and seeds them once."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        for t in (School.__table__, Department.__table__):
            await conn.run_sync(t.create)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    async with Session() as s:
        s.add(School(id="s1", name="SoET", code="SOET"))
        s.add(Department(id="it", school_id="s1", name="Information Technology", code="IT"))
        await s.commit()

    async def _db():
        async with Session() as s:
            yield s

    app.dependency_overrides[get_db] = _db
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            r = await c.get(f"{B}/active", params={"department_id": "it", "semester_number": 7})
            assert r.status_code == 200, r.text
            first = r.json()
            papers = lambda body: sum(len(t["entries"]) for t in body)
            assert first and papers(first), "seeded IT papers expected"
            exam_timetable_setup._ready = False  # simulate a restart: must not seed again
            r2 = await c.get(f"{B}/active", params={"department_id": "it", "semester_number": 7})
            assert papers(r2.json()) == papers(first)
        async with Session() as s:
            from sqlalchemy import func, select
            assert (await s.execute(select(func.count()).select_from(ExamTimetable))).scalar() == 1
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


LIVE_DEPTS = [  # department rows as named on the live server
    ("chem", "Department of Chemical Engineering", "SET-D1"),
    ("civil", "Department of Civil Engineering", "SET-D2"),
    ("cse", "Department of Computer Science & Engineering", "SET-D3"),
    ("ece", "Department of Electronics and Communication Engineering", "SET-D4"),
    ("ee", "Electrical Engineering Branch", "SET-D6"),
    ("ipe", "Department of Industrial & Production Engineering", "SET-D7"),
    ("it", "Department of Information Technology", "SET-D8"),
    ("aids", "B.Tech. Artificial Intelligence & Data Science", "SET-D10"),
    ("vfx", "B.Tech. VFX & Animation", "SET-D11"),
    ("mech", "Department of Mechanical Engineering", "SET-D12"),
    ("csit", "Department of Computer Science & Information Technology", "SMCS-D1"),
    ("math", "Mathematics", "SMCS-D2"),
]


def test_matching_live_department_names():
    expected = {"CHE": "chem", "CE": "civil", "CSE": "cse", "ECE": "ece", "EE": "ee", "IPE": "ipe",
                "IT": "it", "AIDS": "aids", "AVFX": "vfx", "ME": "mech"}
    for key, dept in expected.items():
        assert match_department(key, LIVE_DEPTS) == dept, key
    with open(SEED, encoding="utf-8") as fh:
        keys = {e["branch_key"] for e in json.load(fh)["entries"]}
    assert keys <= set(expected), keys - set(expected)


@pytest.mark.asyncio
async def test_unmatched_papers_get_a_department_on_startup():
    """Papers seeded before matching understood "Department of ..." names get matched once the API starts."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        for t in (School.__table__, Department.__table__, ExamTimetable.__table__, ExamTimetableEntry.__table__):
            await conn.run_sync(t.create)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    async with Session() as s:
        s.add(School(id="s1", name="SoET", code="SOET"))
        s.add(Department(id="it", school_id="s1", name="Department of Information Technology", code="SET-D8"))
        s.add(Department(id="other", school_id="s1", name="Department of Civil Engineering", code="SET-D2"))
        await s.flush()
        n = await exam_timetable_setup.seed_bundled_timetable(s)
        from sqlalchemy import update as sa_update
        await s.execute(sa_update(ExamTimetableEntry).values(department_id=None))  # as on the live server
        # A paper an admin assigned by hand stays where it is.
        first = (await s.execute(select(ExamTimetableEntry).where(ExamTimetableEntry.branch_key == "IT").limit(1))).scalar_one()
        first.department_id = "other"
        await s.commit()
        assert n == 236

    async with Session() as s:
        await exam_timetable_setup.ensure_exam_tables(s)
    async with Session() as s:
        rows = (await s.execute(select(ExamTimetableEntry.department_id).where(ExamTimetableEntry.branch_key == "IT"))).scalars().all()
        assert rows.count("other") == 1 and rows.count("it") == len(rows) - 1 and len(rows) > 1
        civil = (await s.execute(select(ExamTimetableEntry.department_id).where(ExamTimetableEntry.branch_key == "CE"))).scalars().all()
        assert set(civil) == {"other"}
    await engine.dispose()


def _cohort_payload():
    """Two Pharmacy programmes sharing Semester I, plus one alone in Semester III."""
    paper = lambda key, name, sem, day, code: {
        "branch_key": key, "branch_name": name, "program": name.split()[0], "semester_number": sem,
        "exam_date": f"2026-12-{day}", "course_code": code, "subject_name": code, "department_id": "d3",
    }
    return {
        "timetable": {"title": "Pharmacy", "is_published": True},
        "entries": [
            paper("BPHARM", "B.Pharm", 1, "20", "BP101"),
            paper("BPHARM", "B.Pharm", 1, "22", "BP102"),
            paper("MPHARM_PCOL", "M.Pharm Pharmacology", 1, "21", "MPL101"),
            paper("BPHARM", "B.Pharm", 3, "23", "BP301"),
        ],
    }


@pytest.mark.asyncio
async def test_programmes_listed_and_feed_filtered_by_programme(client):
    assert (await client.post(f"{B}/import", json=_cohort_payload())).status_code == 201

    progs = (await client.get(f"{B}/programmes", params={"department_id": "d3", "semester_number": 1})).json()
    assert [(p["programme_key"], p["entry_count"]) for p in progs] == [("BPHARM", 2), ("MPHARM_PCOL", 1)]
    all_progs = (await client.get(f"{B}/programmes", params={"department_id": "d3"})).json()
    assert {p["programme_key"]: p["semesters"] for p in all_progs} == {"BPHARM": [1, 3], "MPHARM_PCOL": [1]}

    codes = lambda feed: sorted(e["course_code"] for t in feed for e in t["entries"])
    feed = (await client.get(f"{B}/active", params={"department_id": "d3", "semester_number": 1,
                                                    "programme_key": "MPHARM_PCOL"})).json()
    assert codes(feed) == ["MPL101"]
    feed = (await client.get(f"{B}/active", params={"department_id": "d3", "programme_key": "BPHARM"})).json()
    assert codes(feed) == ["BP101", "BP102", "BP301"]


@pytest.mark.asyncio
async def test_no_programme_never_returns_a_mixed_list(client):
    """Older apps send no programme_key: shared semesters are hidden, the rest still shows."""
    assert (await client.post(f"{B}/import", json=_cohort_payload())).status_code == 201
    codes = lambda feed: sorted(e["course_code"] for t in feed for e in t["entries"])
    assert codes((await client.get(f"{B}/active", params={"department_id": "d3"})).json()) == ["BP301"]
    assert (await client.get(f"{B}/active", params={"department_id": "d3", "semester_number": 1})).json() == []


@pytest.mark.asyncio
async def test_btech_feed_unchanged_and_unpublished_programmes_hidden(client):
    assert (await client.post(f"{B}/import", json=seed_payload())).status_code == 201
    payload = _cohort_payload()
    payload["timetable"]["is_published"] = False
    assert (await client.post(f"{B}/import", json=payload)).status_code == 201

    feed = (await client.get(f"{B}/active", params={"department_id": "d0", "semester_number": 5})).json()
    assert [e["course_code"] for e in feed[0]["entries"]] == ["ITUETT1", "ITUETT2", "ITUETT3", "ITUETK3", "ITUETK4", "ITUETK7"]
    assert [p["programme_key"] for p in (await client.get(f"{B}/programmes", params={"department_id": "d0"})).json()] == ["IT"]
    # d3 (CSE) has B.Tech papers only; the draft Pharmacy rows stay out of both endpoints.
    assert [p["programme_key"] for p in (await client.get(f"{B}/programmes", params={"department_id": "d3"})).json()] == ["CSE"]
