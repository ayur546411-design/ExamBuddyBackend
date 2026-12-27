"""Public signup must always create a student, whatever role the request asks for."""
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.session import get_db
from app.main import app
from app.models.department import Department
from app.models.school import School
from app.models.user import User, UserRoleEnum

URL = "/api/v1/auth/onboard"
STUDENT = {"full_name": "Asha", "school_id": "s1", "department_id": "bca"}


@pytest_asyncio.fixture
async def ctx():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        for t in (School.__table__, Department.__table__, User.__table__):
            await conn.run_sync(t.create)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    async with Session() as s:
        s.add(School(id="s1", name="School of Studies", code="SOS"))
        s.add(Department(id="bca", school_id="s1", name="BCA", code="BCA"))
        await s.commit()

    async def _db():
        async with Session() as s:
            yield s

    app.dependency_overrides[get_db] = _db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c, Session
    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [{}, {"role": "student"}, {"role": "admin"}, {"role": None}, {"role": "admin", "is_admin": True}])
async def test_onboard_always_creates_a_student(ctx, extra):
    client, Session = ctx
    res = await client.post(URL, json={**STUDENT, **extra})
    assert res.status_code == 201
    assert res.json()["access_token"]
    async with Session() as s:
        user = (await s.execute(select(User))).scalar_one()
    assert user.role == UserRoleEnum.student
    assert not user.is_admin
