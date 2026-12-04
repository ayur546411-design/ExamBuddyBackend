"""Daily Ask AI allowance: counted on the server, refunded on AI failure, admins unlimited."""
from datetime import datetime, timezone

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.endpoints import ai as ai_mod
from app.api.v1.endpoints.users import get_current_user
from app.db.session import get_db
from app.main import app
from app.models.user import UserRoleEnum
from app.services import ai_quota


class FakeUser:
    def __init__(self, uid="stu1", admin=False):
        self.id = uid
        self.full_name = "Test"
        self.role = UserRoleEnum.admin if admin else "student"
        self.is_admin = admin


@pytest_asyncio.fixture
async def client(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    Session = async_sessionmaker(engine, expire_on_commit=False)

    async def _db():
        async with Session() as s:
            yield s

    state = {"user": FakeUser(), "answer": "42"}

    async def fake_answer(q):
        return state["answer"]

    monkeypatch.setattr(ai_mod, "generate_answer", fake_answer)
    monkeypatch.setattr(ai_quota, "_table_ready", False)
    monkeypatch.setitem(ai_quota.LIMITS, "chat", 5)
    monkeypatch.setitem(ai_quota.LIMITS, "study", 2)
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = lambda: state["user"]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        c.state = state
        yield c
    app.dependency_overrides.clear()
    await engine.dispose()


ASK = "/api/v1/ai/solve"


@pytest.mark.asyncio
async def test_five_free_questions_then_429(client):
    for left in [4, 3, 2, 1, 0]:
        r = await client.post(ASK, json={"question_text": "What is 3NF?"})
        assert r.status_code == 200, r.text
        assert r.json()["remaining"] == left and r.json()["limit"] == 5
    r = await client.post(ASK, json={"question_text": "One more"})
    assert r.status_code == 429
    assert r.json()["detail"]["remaining"] == 0 and "midnight" in r.json()["detail"]["message"]
    u = (await client.get("/api/v1/ai/usage")).json()
    assert u["chat"] == {"used": 5, "limit": 5, "remaining": 0}


@pytest.mark.asyncio
async def test_study_bucket_is_separate_and_users_are_separate(client):
    assert (await client.post(ASK, json={"question_text": "x", "purpose": "study"})).json()["remaining"] == 1
    assert (await client.post(ASK, json={"question_text": "x", "purpose": "study"})).status_code == 200
    assert (await client.post(ASK, json={"question_text": "x", "purpose": "study"})).status_code == 429
    assert (await client.post(ASK, json={"question_text": "x"})).json()["remaining"] == 4
    client.state["user"] = FakeUser("stu2")
    assert (await client.post(ASK, json={"question_text": "x"})).json()["remaining"] == 4


@pytest.mark.asyncio
async def test_ai_failure_is_not_charged(client):
    client.state["answer"] = "I'm sorry, I couldn't generate an answer at this time. Please try again."
    r = await client.post(ASK, json={"question_text": "x"})
    assert r.status_code == 503
    assert (await client.get("/api/v1/ai/usage")).json()["chat"]["used"] == 0


@pytest.mark.asyncio
async def test_admin_unlimited_and_empty_rejected(client):
    client.state["user"] = FakeUser("adm", admin=True)
    for _ in range(7):
        r = await client.post(ASK, json={"question_text": "x"})
        assert r.status_code == 200 and r.json()["remaining"] is None
    assert (await client.post(ASK, json={"question_text": "  "})).status_code == 400


def test_day_and_reset_use_india_time():
    late = datetime(2026, 12, 4, 19, 0, tzinfo=timezone.utc)  # 00:30 IST on 5 Dec
    assert ai_quota.today(late) == "2026-12-05"
    assert ai_quota.resets_at(late).startswith("2026-12-06T00:00:00+05:30")
