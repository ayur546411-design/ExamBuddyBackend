"""Banner slider API: admin CRUD with image upload, and the student feed."""
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.endpoints import banners as banners_mod
from app.api.v1.endpoints.users import get_current_user
from app.db.session import get_db
from app.main import app
from app.models.banner import Banner
from app.models.user import UserRoleEnum


class FakeUser:
    def __init__(self, admin):
        self.id = "u1"
        self.role = UserRoleEnum.admin if admin else "student"
        self.is_admin = admin


@pytest_asyncio.fixture
async def client(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Banner.__table__.create)
    Session = async_sessionmaker(engine, expire_on_commit=False)

    async def _db():
        async with Session() as s:
            yield s

    async def fake_upload(data, name, folder="", resource_type="raw"):
        return {"url": f"https://res.cloudinary.com/demo/{name}.png", "public_id": name}

    monkeypatch.setattr(banners_mod, "upload_file_to_cloudinary", fake_upload)
    monkeypatch.setattr(banners_mod, "_table_ready", True)
    state = {"admin": True}
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = lambda: FakeUser(state["admin"])
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        c.state = state
        yield c
    app.dependency_overrides.clear()
    await engine.dispose()


PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 100
B = "/api/v1/banners"


@pytest.mark.asyncio
async def test_create_with_image_and_student_feed(client):
    r = await client.post(f"{B}/", data={"title": "Date sheet out", "tag": "Important", "link_type": "url",
                                        "link_value": "https://ggu.ac.in/datesheet"},
                          files={"image": ("b.png", PNG, "image/png")})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["image_url"].startswith("https://res.cloudinary.com/") and body["status"] == "live"

    feed = (await client.get(f"{B}/active")).json()
    assert [b["title"] for b in feed] == ["Date sheet out"]
    assert "department_id" not in feed[0]


@pytest.mark.asyncio
async def test_image_only_banner_and_validation(client):
    ok = await client.post(f"{B}/", data={}, files={"image": ("b.jpg", PNG, "image/jpeg")})
    assert ok.status_code == 201
    empty = await client.post(f"{B}/", data={"title": "  "})
    assert empty.status_code == 400
    bad_type = await client.post(f"{B}/", data={"title": "x"}, files={"image": ("a.gif", PNG, "image/gif")})
    assert bad_type.status_code == 400
    big = await client.post(f"{B}/", data={"title": "x"}, files={"image": ("a.png", b"0" * (2 * 1024 * 1024 + 1), "image/png")})
    assert big.status_code == 400
    bad_link = await client.post(f"{B}/", data={"title": "x", "link_type": "url", "link_value": "javascript:alert(1)"})
    assert bad_link.status_code == 400


@pytest.mark.asyncio
async def test_audience_schedule_and_order(client):
    now = datetime.now(timezone.utc)
    await client.post(f"{B}/", data={"title": "All"})
    await client.post(f"{B}/", data={"title": "IT only", "department_id": "it"})
    await client.post(f"{B}/", data={"title": "Later", "starts_at": (now + timedelta(days=2)).isoformat()})
    await client.post(f"{B}/", data={"title": "Off", "is_active": "false"})

    it = [b["title"] for b in (await client.get(f"{B}/active", params={"department_id": "it"})).json()]
    other = [b["title"] for b in (await client.get(f"{B}/active", params={"department_id": "cse"})).json()]
    assert it == ["All", "IT only"] and other == ["All"]

    listing = (await client.get(f"{B}/")).json()
    status = {b["title"]: b["status"] for b in listing}
    assert status == {"All": "live", "IT only": "live", "Later": "scheduled", "Off": "off"}

    ids = [b["id"] for b in listing]
    reordered = (await client.post(f"{B}/reorder", json={"ids": list(reversed(ids))})).json()
    assert [b["title"] for b in reordered][0] == listing[-1]["title"]


@pytest.mark.asyncio
async def test_update_delete_limits_and_students_blocked(client):
    for i in range(5):
        assert (await client.post(f"{B}/", data={"title": f"B{i}"})).status_code == 201
    sixth = await client.post(f"{B}/", data={"title": "B5"})
    assert sixth.status_code == 400  # max 5 live

    bid = (await client.get(f"{B}/")).json()[0]["id"]
    upd = await client.put(f"{B}/{bid}", data={"is_active": "false", "subtitle": "hidden"},
                           files={"image": ("n.png", PNG, "image/png")})
    assert upd.status_code == 200 and upd.json()["status"] == "off" and upd.json()["image_url"]
    assert (await client.delete(f"{B}/{bid}")).status_code == 204
    assert (await client.delete(f"{B}/{bid}")).status_code == 404

    client.state["admin"] = False
    assert (await client.get(f"{B}/")).status_code == 403
    assert (await client.post(f"{B}/", data={"title": "x"})).status_code == 403
    assert (await client.get(f"{B}/active")).status_code == 200
