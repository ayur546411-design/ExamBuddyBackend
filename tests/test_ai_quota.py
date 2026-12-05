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


# ── Rewarded ads (AdMob server-side verification) ────────────────────────────
import base64
from urllib.parse import urlencode

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from app.services import admob_ssv

REWARD = "/api/v1/ai/reward/admob"


def _signed_query(key, **params):
    base = {
        "ad_network": "5450213213286189855", "ad_unit": "3384620235", "custom_data": "",
        "reward_amount": "1", "reward_item": "question", "timestamp": "1700000000000",
        "transaction_id": "txn1", "user_id": "stu1",
    }
    base.update(params)
    message = urlencode(base)
    sig = key.sign(message.encode(), ec.ECDSA(hashes.SHA256()))
    sig64 = base64.urlsafe_b64encode(sig).decode().rstrip("=")
    return f"{message}&signature={sig64}&key_id=k1"


@pytest.fixture
def signer(monkeypatch):
    key = ec.generate_private_key(ec.SECP256R1())

    async def fake_get_key(key_id):
        return key.public_key() if key_id == "k1" else None

    monkeypatch.setattr(admob_ssv, "_get_key", fake_get_key)
    return key


@pytest.mark.asyncio
async def test_rewarded_ad_adds_a_question_capped_and_deduped(client, signer, monkeypatch):
    monkeypatch.setattr(ai_quota, "MAX_REWARDS_PER_DAY", 2)
    for _ in range(5):
        assert (await client.post(ASK, json={"question_text": "q"})).status_code == 200
    r = await client.post(ASK, json={"question_text": "q"})
    assert r.status_code == 429 and r.json()["detail"]["rewards_left"] == 2

    assert (await client.get(f"{REWARD}?{_signed_query(signer)}")).json()["granted"] is True
    # AdMob retries the same transaction: counted once
    assert (await client.get(f"{REWARD}?{_signed_query(signer)}")).json().get("duplicate") is True

    r = await client.post(ASK, json={"question_text": "q"})
    assert r.status_code == 200 and r.json()["remaining"] == 0 and r.json()["limit"] == 6

    usage = (await client.get("/api/v1/ai/usage")).json()
    assert usage["chat"]["limit"] == 6 and usage["rewards_left"] == 1

    await client.get(f"{REWARD}?{_signed_query(signer, transaction_id='txn2')}")
    third = (await client.get(f"{REWARD}?{_signed_query(signer, transaction_id='txn3')}")).json()
    assert third["granted"] is False          # daily cap of 2 reached
    assert (await client.get("/api/v1/ai/usage")).json()["chat"]["limit"] == 7


@pytest.mark.asyncio
async def test_reward_rejects_bad_signature_and_other_ad_units(client, signer):
    q = _signed_query(signer)
    tampered = q.replace("user_id=stu1", "user_id=stu2")
    assert (await client.get(f"{REWARD}?{tampered}")).status_code == 403
    other = (await client.get(f"{REWARD}?{_signed_query(signer, ad_unit='111', transaction_id='t9')}")).json()
    assert other["granted"] is False
    assert (await client.get(REWARD)).json() == {"ok": True}   # AdMob's URL check
