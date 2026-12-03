"""
Read-only admin endpoints behind the dashboard's Processing, Errors and
Audit Log pages. There is no job or audit table yet, so each view is
derived from the documents table: processing and failed documents, and
the upload / update / publish history of documents.
"""
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import load_only

from app.api.v1.endpoints.documents import is_admin_user
from app.api.v1.endpoints.users import get_current_user
from app.db.session import get_db
from app.models.document import Document
from app.models.user import User

router = APIRouter()

_FIELDS = (
    Document.id,
    Document.title,
    Document.document_type,
    Document.status,
    Document.uploaded_by_admin,
    Document.metadata_json,
    Document.created_at,
    Document.updated_at,
)


def _require_admin(user: User) -> None:
    if not is_admin_user(user):
        raise HTTPException(status_code=403, detail="Only admins can view this page")


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None


def _error_text(document: Document) -> Optional[str]:
    meta = document.metadata_json if isinstance(document.metadata_json, dict) else {}
    for key in ("error", "error_message", "processing_error", "last_error"):
        if meta.get(key):
            return str(meta[key])
    return None


@router.get("/processing")
async def list_processing(
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_admin(current_user)
    result = await db.execute(
        select(Document)
        .options(load_only(*_FIELDS))
        .where(Document.status.in_(["processing", "pending", "queued", "extracting"]))
        .order_by(Document.updated_at.desc())
        .limit(limit)
    )
    items = [
        {
            "job_id": d.id,
            "document_id": d.id,
            "document_title": d.title,
            "status": d.status,
            "progress": None,
            "started_at": _iso(d.updated_at or d.created_at),
            "error_message": _error_text(d),
        }
        for d in result.scalars().all()
    ]
    return {"items": items, "total": len(items)}


@router.get("/errors")
async def list_errors(
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_admin(current_user)
    result = await db.execute(
        select(Document)
        .options(load_only(*_FIELDS))
        .where(Document.status.in_(["failed", "error", "incomplete"]))
        .order_by(Document.updated_at.desc())
        .limit(limit)
    )
    items = [
        {
            "id": d.id,
            "document_id": d.id,
            "document_title": d.title,
            "error_type": d.status,
            "time": _iso(d.updated_at or d.created_at),
            "message": _error_text(d) or "Processing did not finish for this document.",
        }
        for d in result.scalars().all()
    ]
    return {"items": items, "total": len(items)}


@router.get("/audit")
async def list_audit(
    admin_id: Optional[str] = None,
    days: int = Query(7, ge=1, le=90),
    limit: int = Query(200, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_admin(current_user)
    since = datetime.now(timezone.utc) - timedelta(days=days)
    query = (
        select(Document)
        .options(load_only(*_FIELDS))
        .where(or_(Document.created_at >= since, Document.updated_at >= since))
        .order_by(Document.updated_at.desc())
        .limit(limit)
    )
    if admin_id:
        query = query.where(Document.uploaded_by_admin == admin_id)
    result = await db.execute(query)

    items = []
    for d in result.scalars().all():
        created, updated = d.created_at, d.updated_at
        changed_later = created and updated and (updated - created) > timedelta(minutes=1)
        if changed_later and updated >= since:
            action = "Publish" if d.status == "published" else "Update"
            when = updated
        else:
            action, when = "Upload", created or updated
        items.append({
            "id": f"{d.id}:{action}",
            "admin_id": d.uploaded_by_admin,
            "admin_name": None,
            "action": action,
            "document_id": d.id,
            "document_title": d.title,
            "details": f"{d.document_type.value if hasattr(d.document_type, 'value') else d.document_type} · {d.status}",
            "timestamp": _iso(when),
        })
    return {"items": items, "total": len(items)}
