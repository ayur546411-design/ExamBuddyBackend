"""Requests from students for material that isn't uploaded yet.

When a department or semester has no syllabus (or no past papers), the app shows
"Coming soon" with a Request button. Each tap lands here. Admins see the requests
grouped by what was asked for, with how many students asked, and mark a group done
once the material is uploaded (or dismiss it).
"""
import logging
from datetime import datetime, timezone
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import and_, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.api.v1.endpoints.users import get_current_user
from app.db.session import get_db
from app.models.content_request import ContentRequest
from app.models.department import Department
from app.models.school import School
from app.models.subject import Subject
from app.models.user import User, UserRoleEnum

logger = logging.getLogger(__name__)
router = APIRouter()

Kind = Literal["syllabus", "pyq", "notes"]
Status = Literal["open", "done", "dismissed"]

_table_ready = False


async def ensure_table(db: AsyncSession) -> None:
    """Create the table on first use in case a deploy skipped the migration."""
    global _table_ready
    if _table_ready:
        return
    try:
        await db.run_sync(lambda s: ContentRequest.__table__.create(s.connection(), checkfirst=True))
        await db.commit()
    except Exception as exc:  # the migration may already own it
        await db.rollback()
        logger.warning(f"[ContentRequests] ensure table skipped: {exc}")
    _table_ready = True


def _is_admin(user: User) -> bool:
    role = getattr(user, "role", None)
    if isinstance(role, str) and role.lower() == UserRoleEnum.admin.value:
        return True
    return role == UserRoleEnum.admin or bool(getattr(user, "is_admin", False))


def _require_admin(user: User) -> None:
    if not _is_admin(user):
        raise HTTPException(status_code=403, detail="Admin privileges required")


def _same_scope(kind, department_id, semester_number, subject_id):
    return and_(
        ContentRequest.kind == kind,
        ContentRequest.department_id == department_id,
        ContentRequest.semester_number.is_(None) if semester_number is None else ContentRequest.semester_number == semester_number,
        ContentRequest.subject_id.is_(None) if subject_id is None else ContentRequest.subject_id == subject_id,
    )


class RequestCreate(BaseModel):
    kind: Kind = "syllabus"
    department_id: str = Field(min_length=1)
    semester_number: Optional[int] = Field(default=None, ge=1, le=12)
    subject_id: Optional[str] = None
    message: Optional[str] = Field(default=None, max_length=500)


class RequestCreated(BaseModel):
    id: str
    status: str
    already_requested: bool
    request_count: int


class MyRequest(BaseModel):
    id: str
    kind: str
    department_id: str
    semester_number: Optional[int] = None
    subject_id: Optional[str] = None
    status: str
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class Requester(BaseModel):
    name: Optional[str] = None
    message: Optional[str] = None
    created_at: Optional[datetime] = None


class RequestGroup(BaseModel):
    kind: str
    department_id: str
    department_name: Optional[str] = None
    school_name: Optional[str] = None
    semester_number: Optional[int] = None
    subject_id: Optional[str] = None
    subject_name: Optional[str] = None
    status: str
    count: int
    first_at: Optional[datetime] = None
    latest_at: Optional[datetime] = None
    requesters: List[Requester] = []


class GroupUpdate(BaseModel):
    kind: Kind
    department_id: str
    semester_number: Optional[int] = None
    subject_id: Optional[str] = None
    status: Status
    from_status: Status = "open"


async def _open_count(db: AsyncSession, payload) -> int:
    result = await db.execute(
        select(func.count()).select_from(ContentRequest).where(
            _same_scope(payload.kind, payload.department_id, payload.semester_number, payload.subject_id),
            ContentRequest.status == "open",
        )
    )
    return int(result.scalar() or 0)


@router.post("/", response_model=RequestCreated, status_code=status.HTTP_201_CREATED)
async def create_request(
    payload: RequestCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await ensure_table(db)
    department = await db.get(Department, payload.department_id)
    if not department:
        raise HTTPException(status_code=404, detail="Department not found")
    if payload.subject_id:
        subject = await db.get(Subject, payload.subject_id)
        if not subject or subject.department_id != payload.department_id:
            raise HTTPException(status_code=404, detail="Subject not found in this department")

    existing = (await db.execute(
        select(ContentRequest).where(
            _same_scope(payload.kind, payload.department_id, payload.semester_number, payload.subject_id),
            ContentRequest.user_id == current_user.id,
            ContentRequest.status == "open",
        )
    )).scalars().first()
    if existing:
        return RequestCreated(id=existing.id, status=existing.status, already_requested=True,
                              request_count=await _open_count(db, payload))

    message = (payload.message or "").strip() or None
    req = ContentRequest(
        user_id=current_user.id,
        user_name=getattr(current_user, "full_name", None),
        kind=payload.kind,
        department_id=payload.department_id,
        semester_number=payload.semester_number,
        subject_id=payload.subject_id,
        message=message,
        status="open",
    )
    db.add(req)
    await db.commit()
    await db.refresh(req)
    return RequestCreated(id=req.id, status=req.status, already_requested=False,
                          request_count=await _open_count(db, payload))


@router.get("/mine", response_model=List[MyRequest])
async def my_requests(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await ensure_table(db)
    result = await db.execute(
        select(ContentRequest)
        .where(ContentRequest.user_id == current_user.id)
        .order_by(ContentRequest.created_at.desc())
        .limit(200)
    )
    return result.scalars().all()


@router.get("/", response_model=List[RequestGroup])
async def list_requests(
    status_filter: Optional[Status] = None,
    kind: Optional[Kind] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Requests grouped by what was asked for, most asked first. `status_filter` defaults to all."""
    _require_admin(current_user)
    await ensure_table(db)
    query = select(ContentRequest)
    if status_filter:
        query = query.where(ContentRequest.status == status_filter)
    if kind:
        query = query.where(ContentRequest.kind == kind)
    rows = (await db.execute(query.order_by(ContentRequest.created_at.desc()).limit(5000))).scalars().all()

    groups: dict = {}
    for r in rows:
        key = (r.kind, r.department_id, r.semester_number, r.subject_id, r.status)
        g = groups.get(key)
        if g is None:
            g = groups[key] = RequestGroup(
                kind=r.kind, department_id=r.department_id, semester_number=r.semester_number,
                subject_id=r.subject_id, status=r.status, count=0,
            )
        g.count += 1
        ts = r.created_at
        if ts is not None:
            g.latest_at = ts if g.latest_at is None or ts > g.latest_at else g.latest_at
            g.first_at = ts if g.first_at is None or ts < g.first_at else g.first_at
        if len(g.requesters) < 50:
            g.requesters.append(Requester(name=r.user_name, message=r.message, created_at=ts))

    dept_ids = {g.department_id for g in groups.values()}
    subj_ids = {g.subject_id for g in groups.values() if g.subject_id}
    depts = {}
    schools = {}
    if dept_ids:
        for d in (await db.execute(select(Department).where(Department.id.in_(dept_ids)))).scalars():
            depts[d.id] = d
        school_ids = {d.school_id for d in depts.values()}
        if school_ids:
            for s in (await db.execute(select(School).where(School.id.in_(school_ids)))).scalars():
                schools[s.id] = s.name
    subjects = {}
    if subj_ids:
        for s in (await db.execute(select(Subject).where(Subject.id.in_(subj_ids)))).scalars():
            subjects[s.id] = s.name

    out = []
    for g in groups.values():
        d = depts.get(g.department_id)
        g.department_name = d.name if d else None
        g.school_name = schools.get(d.school_id) if d else None
        g.subject_name = subjects.get(g.subject_id) if g.subject_id else None
        out.append(g)
    order = {"open": 0, "done": 1, "dismissed": 2}

    def _ts(g):
        if g.latest_at is None:
            return 0.0
        ts = g.latest_at if g.latest_at.tzinfo else g.latest_at.replace(tzinfo=timezone.utc)
        return ts.timestamp()

    out.sort(key=lambda g: (order.get(g.status, 3), -g.count, -_ts(g)))
    return out


@router.post("/resolve")
async def resolve_group(
    payload: GroupUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Mark every request in one group done or dismissed (or reopen it)."""
    _require_admin(current_user)
    await ensure_table(db)
    rows = (await db.execute(
        select(ContentRequest).where(
            _same_scope(payload.kind, payload.department_id, payload.semester_number, payload.subject_id),
            ContentRequest.status == payload.from_status,
        )
    )).scalars().all()
    now = datetime.now(timezone.utc)
    for r in rows:
        r.status = payload.status
        r.resolved_at = None if payload.status == "open" else now
    await db.commit()
    return {"updated": len(rows), "status": payload.status}
