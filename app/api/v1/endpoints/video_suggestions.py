"""
GET /api/v1/video-suggestions/subject/{subject_id}

Public, read-only. YouTube lectures for each syllabus unit of a subject, picked for that
unit's topics. Until they are built (in the background) the response has status "building"
and every unit still carries a ready YouTube search link, so the app always has something.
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
from app.services import video_suggestions as vs

router = APIRouter()


@router.get("/subject/{subject_id}")
async def subject_videos(subject_id: str, background: BackgroundTasks, db: AsyncSession = Depends(get_db)):
    subject = await db.get(Subject, subject_id)
    if not subject:
        raise HTTPException(status_code=404, detail="Subject not found")
    subject_name = subject.name

    syllabi = (await db.execute(
        select(Document).options(load_only(Document.id, Document.structured_json, Document.metadata_json)).where(
            Document.subject_id == subject_id,
            Document.document_type == DocumentTypeEnum.syllabus,
            Document.status.in_(vs.PUBLIC_STATUSES),
        )
    )).scalars().all()
    best = max(syllabi, key=lambda d: len(vs.syllabus_units(d.structured_json)), default=None)
    units = vs.syllabus_units(best.structured_json) if best else []

    base = {"subject_id": subject_id, "subject_name": subject_name}
    if not units:
        return {**base, "status": "no_syllabus", "source": None, "units": []}

    current_hash = vs.units_hash(units)
    data = vs.stored(best, current_hash)
    if data and not vs.is_stale(data):
        body = {**base, "status": "ready", "source": data.get("source"), "units": data.get("units", [])}
        return JSONResponse(body, headers={"Cache-Control": "public, max-age=600, s-maxage=3600"})

    if not vs.is_running(subject_id):
        background.add_task(vs.build_and_store, subject_id, best.id, subject_name, units, current_hash)
    # Serve what we have (old suggestions while refreshing, or search links) right away.
    units_out = data.get("units", []) if data else vs.search_only(units, subject_name)
    body = {**base, "status": "building", "source": data.get("source") if data else "search", "units": units_out}
    return JSONResponse(body, headers={"Cache-Control": "no-store"})
