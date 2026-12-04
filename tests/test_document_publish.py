import pytest
from fastapi import HTTPException

from app.api.v1.endpoints import documents as docs
from app.models.document import Document, DocumentTypeEnum
from app.models.user import UserRoleEnum


class FakeUser:
    def __init__(self, admin=True):
        self.id = "admin-1"
        self.role = UserRoleEnum.admin if admin else "student"
        self.is_admin = admin
        self.department_id = "d1"


class FakeSession:
    def __init__(self, doc):
        self.doc = doc
        self.commits = 0

    async def get(self, model, key):
        return self.doc if self.doc and self.doc.id == key else None

    def add(self, obj):
        pass

    async def commit(self):
        self.commits += 1

    async def refresh(self, obj):
        pass

    async def rollback(self):
        pass


def make_doc(units=None, status="draft", text="Unit 1 text"):
    return Document(
        id="doc-1", title="DBMS Syllabus", document_type=DocumentTypeEnum.syllabus,
        status=status, cloudinary_url="https://example.com/a.pdf", extracted_text=text,
        structured_json={"Subject Name": "DBMS", "Units": units or []}, metadata_json={},
        school_id="s", department_id="d1",
    )


@pytest.mark.asyncio
async def test_publish_sets_published():
    doc = make_doc(units=[{"Unit Name": "Intro", "Topics": ["ER model"]}])
    result = await docs.publish_document("doc-1", None, db=FakeSession(doc), current_user=FakeUser())
    assert result.status == "published"


@pytest.mark.asyncio
async def test_publish_empty_syllabus_needs_force():
    doc = make_doc()
    with pytest.raises(HTTPException) as err:
        await docs.publish_document("doc-1", None, db=FakeSession(doc), current_user=FakeUser())
    assert err.value.status_code == 400
    result = await docs.publish_document(
        "doc-1", docs.PublishRequest(force_publish_incomplete=True), db=FakeSession(doc), current_user=FakeUser()
    )
    assert result.status == "published"


@pytest.mark.asyncio
async def test_unpublish_sets_draft_and_students_are_blocked():
    doc = make_doc(status="published")
    with pytest.raises(HTTPException) as err:
        await docs.unpublish_document("doc-1", db=FakeSession(doc), current_user=FakeUser(admin=False))
    assert err.value.status_code == 403
    result = await docs.unpublish_document("doc-1", db=FakeSession(doc), current_user=FakeUser())
    assert result.status == "draft"


@pytest.mark.asyncio
async def test_missing_document_is_404():
    with pytest.raises(HTTPException) as err:
        await docs.publish_document("nope", None, db=FakeSession(None), current_user=FakeUser())
    assert err.value.status_code == 404


class FakeBackground:
    def __init__(self):
        self.tasks = []

    def add_task(self, fn, *args):
        self.tasks.append((fn, args))


@pytest.mark.asyncio
async def test_reprocess_queues_then_completes(monkeypatch):
    doc = make_doc()
    session = FakeSession(doc)
    bg = FakeBackground()
    resp = await docs.reprocess_document("doc-1", bg, db=session, current_user=FakeUser())
    assert resp["status"] == "queued" and len(bg.tasks) == 1
    status = await docs.get_processing_status("doc-1", db=session, current_user=FakeUser())
    assert status["status"] == "queued"

    # A second request while queued is refused.
    with pytest.raises(HTTPException) as err:
        await docs.reprocess_document("doc-1", FakeBackground(), db=session, current_user=FakeUser())
    assert err.value.status_code == 409

    async def fake_extract(text, doc_type):
        return {"Subjects": [
            {"Subject Name": "Other", "Units": []},
            {"Subject Name": "DBMS", "Units": [{"Unit Name": "Intro", "Topics": ["ER model", "Keys"]}]},
        ]}

    class FakeSessionCtx:
        async def __aenter__(self):
            return session

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(docs, "extract_structured_data_from_pdf_text", fake_extract)
    monkeypatch.setattr(docs, "AsyncSessionLocal", lambda: FakeSessionCtx())
    await docs._reprocess_document_task("doc-1")

    status = await docs.get_processing_status("doc-1", db=session, current_user=FakeUser())
    assert status["status"] == "completed" and status["progress"] == 100
    assert doc.structured_json.get("Subject Name") == "DBMS"
    assert len(doc.structured_json["Units"]) == 1


@pytest.mark.asyncio
async def test_reprocess_failure_is_reported(monkeypatch):
    doc = make_doc()
    session = FakeSession(doc)

    async def fake_extract(text, doc_type):
        return {"error": "quota exceeded"}

    class FakeSessionCtx:
        async def __aenter__(self):
            return session

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(docs, "extract_structured_data_from_pdf_text", fake_extract)
    monkeypatch.setattr(docs, "AsyncSessionLocal", lambda: FakeSessionCtx())
    await docs._reprocess_document_task("doc-1")
    status = await docs.get_processing_status("doc-1", db=session, current_user=FakeUser())
    assert status["status"] == "failed"
    assert "quota" in status["error_message"]
