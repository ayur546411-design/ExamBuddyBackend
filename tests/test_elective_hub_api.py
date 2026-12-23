"""Elective Hub: admin switches it on per department, students browse and add other departments' subjects."""
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.endpoints.users import get_current_user
from app.db.session import get_db
from app.main import app
from app.models.department import Department
from app.models.document import Document
from app.models.school import School
from app.models.semester import Semester
from app.models.subject import Subject
from app.models.user import User, UserRoleEnum
from app.services import elective_hub as hub_service

B = "/api/v1/elective-hub"


class FakeUser:
    def __init__(self, uid, department_id, admin=False):
        self.id = uid
        self.full_name = "Admin" if admin else "Student"
        self.department_id = department_id
        self.role = UserRoleEnum.admin if admin else "student"
        self.is_admin = admin


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.setattr(hub_service, "_ready", False)


@pytest_asyncio.fixture
async def client():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        for t in (School.__table__, Department.__table__, Semester.__table__, Subject.__table__,
                  User.__table__, Document.__table__):
            await conn.run_sync(t.create)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    async with Session() as s:
        s.add(School(id="s1", name="School of Studies", code="SOS"))
        for did, name in (("bca", "BCA"), ("com", "Commerce"), ("eng", "English"), ("btech", "B.Tech IT")):
            s.add(Department(id=did, school_id="s1", name=name, code=did.upper()))
            s.add(Semester(id=f"{did}-1", department_id=did, semester_number=1))
        s.add(Subject(id="acc", school_id="s1", department_id="com", semester_id="com-1", name="Financial Accounting", code="COM101"))
        s.add(Subject(id="poe", school_id="s1", department_id="eng", semester_id="eng-1", name="Poetry", code="ENG101"))
        s.add(Subject(id="c", school_id="s1", department_id="bca", semester_id="bca-1", name="C Programming", code="BCA101"))
        s.add(User(id="stu", full_name="Asha", hashed_password="x", department_id="bca"))
        s.add(User(id="btech-stu", full_name="Ravi", hashed_password="x", department_id="btech"))
        s.add(Document(id="doc1", title="Accounting syllabus", document_type="syllabus", status="active",
                       school_id="s1", department_id="com", semester_id="com-1", subject_id="acc",
                       cloudinary_url="https://x/y.pdf"))
        await s.commit()

    async def _db():
        async with Session() as s:
            yield s

    state = {"user": FakeUser("admin", None, admin=True)}
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = lambda: state["user"]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        c.state = state
        yield c
    app.dependency_overrides.clear()
    await engine.dispose()


def as_student(client, uid="stu", dept="bca"):
    client.state["user"] = FakeUser(uid, dept)


def as_admin(client):
    client.state["user"] = FakeUser("admin", None, admin=True)


@pytest.mark.asyncio
async def test_off_by_default_and_student_is_refused(client):
    r = await client.get(f"{B}/status", params={"department_id": "bca"})
    assert r.status_code == 200 and r.json()["enabled"] is False

    as_student(client)
    r = await client.get(f"{B}/departments")
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_admin_turns_it_on_only_for_chosen_departments(client):
    r = await client.put(f"{B}/admin/departments", json={"department_ids": ["bca"], "enabled": True})
    assert r.status_code == 200 and r.json()["updated"] == 1

    rows = {d["id"]: d for d in (await client.get(f"{B}/admin/departments")).json()}
    assert rows["bca"]["enabled"] is True and rows["btech"]["enabled"] is False
    assert rows["bca"]["students"] == 1

    assert (await client.get(f"{B}/status", params={"department_id": "bca"})).json()["enabled"] is True
    assert (await client.get(f"{B}/status", params={"department_id": "btech"})).json()["enabled"] is False

    as_student(client, "btech-stu", "btech")
    assert (await client.get(f"{B}/departments")).status_code == 403

    as_student(client)
    assert (await client.put(f"{B}/admin/departments", json={"department_ids": ["btech"], "enabled": True})).status_code == 403


@pytest.mark.asyncio
async def test_unknown_department_in_toggle_is_rejected(client):
    r = await client.put(f"{B}/admin/departments", json={"department_ids": ["nope"], "enabled": True})
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_student_browses_searches_adds_and_removes(client):
    await client.put(f"{B}/admin/departments", json={"department_ids": ["bca"], "enabled": True})
    as_student(client)

    depts = (await client.get(f"{B}/departments")).json()
    assert {d["id"] for d in depts} == {"com", "eng"}  # not own, not departments with no subjects

    sems = (await client.get(f"{B}/departments/com/subjects")).json()
    assert sems[0]["semester_number"] == 1
    acc = sems[0]["subjects"][0]
    assert acc["name"] == "Financial Accounting" and acc["has_syllabus"] is True and acc["added"] is False

    found = (await client.get(f"{B}/search", params={"q": "poet"})).json()
    assert [s["id"] for s in found] == ["poe"]
    assert (await client.get(f"{B}/search", params={"q": "program"})).json() == []  # own department left out

    r = await client.post(f"{B}/my-subjects", json={"subject_id": "acc"})
    assert r.status_code == 201 and r.json()["added"] is True
    r = await client.post(f"{B}/my-subjects", json={"subject_id": "acc"})  # adding twice is fine
    assert r.status_code == 201
    await client.post(f"{B}/my-subjects", json={"subject_id": "poe"})

    mine = (await client.get(f"{B}/my-subjects")).json()
    assert [s["id"] for s in mine] == ["acc", "poe"]
    assert mine[0]["department_name"] == "Commerce"

    assert (await client.post(f"{B}/my-subjects", json={"subject_id": "c"})).status_code == 400  # own subject
    assert (await client.post(f"{B}/my-subjects", json={"subject_id": "zzz"})).status_code == 404

    assert (await client.delete(f"{B}/my-subjects/acc")).status_code == 204
    assert [s["id"] for s in (await client.get(f"{B}/my-subjects")).json()] == ["poe"]

    as_admin(client)
    rows = {d["id"]: d for d in (await client.get(f"{B}/admin/departments")).json()}
    assert rows["bca"]["students_using"] == 1 and rows["bca"]["subjects_added"] == 1


@pytest.mark.asyncio
async def test_hub_opens_other_departments_in_subjects_and_documents(client):
    as_student(client)
    assert (await client.get("/api/v1/subjects/", params={"department_id": "com"})).status_code == 403
    assert (await client.get("/api/v1/semesters/", params={"department_id": "com"})).status_code == 403
    assert (await client.get("/api/v1/documents/doc1")).status_code == 404

    as_admin(client)
    await client.put(f"{B}/admin/departments", json={"department_ids": ["bca"], "enabled": True})
    as_student(client)
    r = await client.get("/api/v1/subjects/", params={"department_id": "com"})
    assert r.status_code == 200 and [s["id"] for s in r.json()] == ["acc"]
    assert (await client.get("/api/v1/semesters/", params={"department_id": "com"})).status_code == 200
    assert (await client.get("/api/v1/documents/doc1")).status_code == 200

    # B.Tech is still off
    as_student(client, "btech-stu", "btech")
    assert (await client.get("/api/v1/subjects/", params={"department_id": "com"})).status_code == 403


@pytest.mark.asyncio
async def test_limit_on_added_subjects(client, monkeypatch):
    from app.api.v1.endpoints import elective_hub as ep
    monkeypatch.setattr(ep, "MAX_SUBJECTS_PER_STUDENT", 1)
    await client.put(f"{B}/admin/departments", json={"department_ids": ["bca"], "enabled": True})
    as_student(client)
    assert (await client.post(f"{B}/my-subjects", json={"subject_id": "acc"})).status_code == 201
    r = await client.post(f"{B}/my-subjects", json={"subject_id": "poe"})
    assert r.status_code == 400 and "up to 1" in r.json()["detail"]


@pytest.mark.asyncio
async def test_student_without_saved_department_uses_the_one_the_app_sends(client):
    """Signup doesn't save the department on the user row, so the app sends it."""
    await client.put(f"{B}/admin/departments", json={"department_ids": ["bca"], "enabled": True})
    as_student(client, "stu", None)
    own = {"student_department_id": "bca"}

    depts = await client.get(f"{B}/departments", params=own)
    assert depts.status_code == 200 and {d["id"] for d in depts.json()} == {"com", "eng"}
    r = await client.get(f"{B}/departments/com/subjects", params=own)
    assert r.status_code == 200 and r.json()[0]["subjects"][0]["id"] == "acc"
    r = await client.get(f"{B}/search", params={"q": "program", **own})
    assert r.status_code == 200 and r.json() == []  # own department left out

    assert (await client.post(f"{B}/my-subjects", params=own, json={"subject_id": "acc"})).status_code == 201
    r = await client.post(f"{B}/my-subjects", params=own, json={"subject_id": "c"})
    assert r.status_code == 400 and "your own department" in r.json()["detail"]
    assert [s["id"] for s in (await client.get(f"{B}/my-subjects", params=own)).json()] == ["acc"]

    # Nothing sent and nothing saved, or a department that has it off
    assert (await client.get(f"{B}/departments")).status_code == 400
    assert (await client.get(f"{B}/departments", params={"student_department_id": "btech"})).status_code == 403


@pytest.mark.asyncio
async def test_department_from_the_app_wins_over_the_saved_one(client):
    await client.put(f"{B}/admin/departments", json={"department_ids": ["bca"], "enabled": True})
    as_student(client, "btech-stu", "btech")
    assert (await client.get(f"{B}/departments")).status_code == 403
    assert (await client.get(f"{B}/departments", params={"student_department_id": "bca"})).status_code == 200
