"""Most asked topics from past papers: aggregation helpers and the public endpoint."""
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.endpoints import pyq_insights as endpoint
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models.document import Document, DocumentTypeEnum
from app.models.subject import Subject
from app.services import pyq_insights as insights

SYLLABUS = {"Units": [
    {"Unit Name": "Unit 1", "Topics": ["ER model", {"name": "Normalization"}]},
    {"Unit Name": "Unit 2", "Topics": ["SQL joins", "normalization"]},
]}


def doc(**kw):
    base = dict(id="p", title="DBMS PYQ", academic_year=None, metadata_json=None, structured_json=None)
    base.update(kw)
    return Document(**base)


def test_syllabus_topics_flattens_and_dedupes():
    rows = insights.syllabus_topics(SYLLABUS)
    assert rows == [
        {"topic": "ER model", "unit": "Unit 1"},
        {"topic": "Normalization", "unit": "Unit 1"},
        {"topic": "SQL joins", "unit": "Unit 2"},
    ]
    assert insights.syllabus_topics(None) == []


def test_paper_year_from_year_title_or_structured():
    assert insights.paper_year(doc(academic_year="2023-2024")) == 2024
    assert insights.paper_year(doc(title="DBMS End-sem 2022")) == 2022
    assert insights.paper_year(doc(structured_json={"Year": "2019"})) == 2019
    assert insights.paper_year(doc()) is None


def test_aggregate_counts_only_current_syllabus_hash():
    topics = insights.syllabus_topics(SYLLABUS)
    h = insights.topics_hash(topics)
    papers = [
        doc(id="a", academic_year="2023", metadata_json={"topic_hits": {"syllabus_hash": h, "topics": ["Normalization", "normalization", "SQL joins", "Made up"]}}),
        doc(id="b", academic_year="2024", metadata_json={"topic_hits": {"syllabus_hash": h, "topics": ["Normalization"]}}),
        doc(id="c", academic_year="2021", metadata_json={"topic_hits": {"syllabus_hash": "old", "topics": ["ER model"]}}),
        doc(id="d"),
    ]
    out = insights.aggregate(papers, topics, h)
    assert out["papers_analyzed"] == 2
    assert out["topics"][0] == {"topic": "Normalization", "unit": "Unit 1", "count": 3, "years": [2024, 2023]}
    assert out["topics"][1]["topic"] == "SQL joins"
    assert all(t["topic"] != "ER model" for t in out["topics"])


@pytest_asyncio.fixture
async def client(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=[Subject.__table__, Document.__table__]))
    Session = async_sessionmaker(engine, expire_on_commit=False)

    async def _db():
        async with Session() as s:
            yield s

    started = []

    async def fake_analyse(subject_id, topics, h):
        started.append(subject_id)

    monkeypatch.setattr(insights, "analyse_subject", fake_analyse)
    app.dependency_overrides[get_db] = _db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        c.Session = Session
        c.started = started
        yield c
    app.dependency_overrides.clear()
    await engine.dispose()


def make_doc(id, kind, **kw):
    base = dict(id=id, school_id="s", department_id="d", subject_id="sub1", document_type=kind,
                cloudinary_url="https://x/y.pdf", title=id, status="active")
    base.update(kw)
    return Document(**base)


@pytest.mark.asyncio
async def test_endpoint_builds_then_ready(client):
    async with client.Session() as s:
        s.add(Subject(id="sub1", name="DBMS", code="IT301", school_id="s", semester_id="m3", department_id="d"))
        s.add(make_doc("syl", DocumentTypeEnum.syllabus, structured_json=SYLLABUS))
        s.add(make_doc("p2023", DocumentTypeEnum.pyq, academic_year="2023", metadata_json={"exam_type": "end-sem"}))
        await s.commit()

    r = await client.get("/api/v1/pyq-insights/subject/sub1")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "building" and body["papers_total"] == 1 and body["papers_analyzed"] == 0
    assert body["papers"][0]["year"] == 2023 and body["papers"][0]["exam_type"] == "end-sem"
    assert client.started == ["sub1"]

    h = insights.topics_hash(insights.syllabus_topics(SYLLABUS))
    async with client.Session() as s:
        p = await s.get(Document, "p2023")
        p.metadata_json = {"exam_type": "end-sem", "topic_hits": {"syllabus_hash": h, "topics": ["SQL joins", "SQL joins"]}}
        await s.commit()
    r = await client.get("/api/v1/pyq-insights/subject/sub1")
    body = r.json()
    assert body["status"] == "ready"
    assert body["topics"] == [{"topic": "SQL joins", "unit": "Unit 2", "count": 2, "years": [2023]}]
    assert "max-age" in r.headers["cache-control"]


@pytest.mark.asyncio
async def test_endpoint_no_papers_and_unknown_subject(client):
    async with client.Session() as s:
        s.add(Subject(id="sub1", name="DBMS", code="IT301", school_id="s", semester_id="m3", department_id="d"))
        await s.commit()
    assert (await client.get("/api/v1/pyq-insights/subject/sub1")).json()["status"] == "no_papers"
    assert (await client.get("/api/v1/pyq-insights/subject/nope")).status_code == 404


@pytest.mark.asyncio
async def test_analyse_subject_stores_hits_and_caps_retries(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=[Subject.__table__, Document.__table__]))
    Session = async_sessionmaker(engine, expire_on_commit=False)
    async with Session() as s:
        s.add(make_doc("ok", DocumentTypeEnum.pyq))
        s.add(make_doc("bad", DocumentTypeEnum.pyq))
        await s.commit()

    async def fake_source(d):
        if d.id == "bad":
            raise RuntimeError("quota")
        return "Q1 explain joins", None

    async def fake_gemini(topics, text, pdf):
        return ["SQL joins"]

    monkeypatch.setattr(insights, "AsyncSessionLocal", Session)
    monkeypatch.setattr(insights, "_paper_source", fake_source)
    monkeypatch.setattr(insights, "_ask_gemini", fake_gemini)
    topics = insights.syllabus_topics(SYLLABUS)
    h = insights.topics_hash(topics)
    for _ in range(insights.MAX_ATTEMPTS):
        await insights.analyse_subject("sub1", topics, h)

    async with Session() as s:
        ok = await s.get(Document, "ok")
        bad = await s.get(Document, "bad")
    assert ok.metadata_json["topic_hits"] == {"syllabus_hash": h, "topics": ["SQL joins"]}
    assert ok.extracted_text == "Q1 explain joins"
    assert bad.metadata_json["topic_hits"]["topics"] == [] and "quota" in bad.metadata_json["topic_hits"]["error"]
    assert "topic_hits_attempts" not in bad.metadata_json
    await engine.dispose()
