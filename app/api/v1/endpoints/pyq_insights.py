"""
GET /api/v1/pyq-insights/subject/{subject_id}

Public, read-only. Returns the subject's most asked syllabus topics across its published
past papers, plus the paper list. Papers not analysed yet are analysed in the background;
until then the response says status "building" and the app retries later.
"""
from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.db.session import get_db
from app.models.document import Document, DocumentTypeEnum
from app.models.subject import Subject
from app.services import pyq_insights as insights

router = APIRouter()

_CACHE_READY = "public, max-age=300, s-maxage=3600"


@router.get("/subject/{subject_id}")
async def subject_insights(subject_id: str, background: BackgroundTasks, db: AsyncSession = Depends(get_db)):
    subject = await db.get(Subject, subject_id)
    if not subject:
        raise HTTPException(status_code=404, detail="Subject not found")

    syllabi = (await db.execute(
        select(Document).options(load_only(Document.id, Document.structured_json, Document.updated_at)).where(
            Document.subject_id == subject_id,
            Document.document_type == DocumentTypeEnum.syllabus,
            Document.status.in_(insights.PUBLIC_STATUSES),
        )
    )).scalars().all()
    topics = max((insights.syllabus_topics(d.structured_json) for d in syllabi), key=len, default=[])

    papers = (await db.execute(
        select(Document).options(load_only(
            Document.id, Document.title, Document.academic_year, Document.cloudinary_url,
            Document.file_size, Document.metadata_json, Document.structured_json, Document.created_at,
        )).where(
            Document.subject_id == subject_id,
            Document.document_type == DocumentTypeEnum.pyq,
            Document.status.in_(insights.PUBLIC_STATUSES),
        )
    )).scalars().all()

    paper_rows = sorted(
        (
            {
                "id": d.id,
                "title": d.title,
                "year": insights.paper_year(d),
                "exam_type": insights.paper_exam_type(d),
                "url": d.cloudinary_url,
                "file_size": d.file_size,
            }
            for d in papers
        ),
        key=lambda p: (-(p["year"] or 0), p["title"] or ""),
    )
    base = {
        "subject_id": subject_id,
        "subject_name": subject.name,
        "papers_total": len(papers),
        "papers": paper_rows,
        "years": sorted({p["year"] for p in paper_rows if p["year"]}, reverse=True),
    }

    if not papers:
        return {**base, "status": "no_papers", "papers_analyzed": 0, "topics": []}
    if not topics:
        return {**base, "status": "no_syllabus", "papers_analyzed": 0, "topics": []}

    syllabus_hash = insights.topics_hash(topics)
    result = insights.aggregate(papers, topics, syllabus_hash)
    pending = result["papers_analyzed"] < len(papers)
    if pending and not insights.is_running(subject_id):
        background.add_task(insights.analyse_subject, subject_id, topics, syllabus_hash)
    status = "building" if pending else "ready"
    body = {**base, "status": status, **result}
    if status == "ready":
        return JSONResponse(body, headers={"Cache-Control": _CACHE_READY})
    return JSONResponse(body, headers={"Cache-Control": "no-store"})
