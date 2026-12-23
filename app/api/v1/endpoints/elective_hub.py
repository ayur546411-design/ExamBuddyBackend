"""
Elective Hub: students add subjects from other departments (electives such as a
BCA student taking Commerce or English) and study them next to their own.

Admins switch it on per department from the dashboard. A department with no
setting row has it off, so nothing changes for anyone until an admin turns it on.

App (student token):
    GET    /elective-hub/status?department_id=      is it on for this department (no login needed)
    GET    /elective-hub/departments                other departments that have subjects
    GET    /elective-hub/departments/{id}/subjects  that department's subjects by semester
    GET    /elective-hub/search?q=                  subjects by name or code, all other departments
    GET    /elective-hub/my-subjects                the subjects this student added
    POST   /elective-hub/my-subjects                add one {subject_id}
    DELETE /elective-hub/my-subjects/{subject_id}   remove one
    The app sends the student's own department as ?student_department_id=, because
    signup keeps it on the phone and most user rows have none saved.
Admin:
    GET    /elective-hub/admin/departments          every department with on/off and usage
    PUT    /elective-hub/admin/departments          turn it on or off {department_ids, enabled}
"""
import logging
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.endpoints.notifications import is_admin_user
from app.api.v1.endpoints.users import get_current_user
from app.db.session import get_db
from app.models.department import Department
from app.models.document import Document, DocumentTypeEnum
from app.models.elective_hub import ElectiveHubSetting, UserElectiveSubject
from app.models.school import School
from app.models.semester import Semester
from app.models.subject import Subject
from app.models.user import User
from app.services.elective_hub import ensure_elective_hub_tables, enabled_department_ids, is_enabled

logger = logging.getLogger(__name__)
router = APIRouter()

MAX_SUBJECTS_PER_STUDENT = 12
_PUBLIC_DOC_STATUSES = ("active", "published")


# ── Schemas ───────────────────────────────────────────────────────────────────

class HubStatus(BaseModel):
    department_id: str
    enabled: bool


class HubDepartment(BaseModel):
    id: str
    name: str
    code: Optional[str] = None
    school_id: Optional[str] = None
    school_name: Optional[str] = None
    subject_count: int = 0


class HubSubject(BaseModel):
    id: str
    name: str
    code: Optional[str] = None
    credits: Optional[float] = None
    subject_type: Optional[str] = None
    semester_id: str
    semester_number: Optional[int] = None
    department_id: str
    department_name: Optional[str] = None
    school_id: Optional[str] = None
    has_syllabus: bool = False
    pyq_count: int = 0
    added: bool = False


class HubSemester(BaseModel):
    semester_id: str
    semester_number: int
    subjects: List[HubSubject]


class AddSubject(BaseModel):
    subject_id: str = Field(min_length=1)


class AdminHubDepartment(BaseModel):
    id: str
    name: str
    code: Optional[str] = None
    school_id: Optional[str] = None
    school_name: Optional[str] = None
    is_active: bool = True
    enabled: bool = False
    students: int = 0
    students_using: int = 0
    subjects_added: int = 0


class AdminToggle(BaseModel):
    department_ids: List[str] = Field(min_length=1, max_length=500)
    enabled: bool


class AdminToggleResult(BaseModel):
    updated: int
    enabled: bool


# ── Dependencies ──────────────────────────────────────────────────────────────

async def get_hub_db(db: AsyncSession = Depends(get_db)) -> AsyncSession:
    await ensure_elective_hub_tables(db)
    return db


def own_department_id(
    student_department_id: Optional[str] = Query(None, max_length=64),
    current_user: User = Depends(get_current_user),
) -> Optional[str]:
    """
    The student's own department: the one the app sends, else the one on the user row.
    It only decides whether the Hub shows and which subjects count as "own", so it
    is safe to take from the client. Don't use it to protect anything private.
    """
    return student_department_id or current_user.department_id


async def require_hub_student(
    db: AsyncSession = Depends(get_hub_db),
    current_user: User = Depends(get_current_user),
    own_department: Optional[str] = Depends(own_department_id),
) -> User:
    """The student's own department must have Elective Hub turned on. Admins always pass."""
    if is_admin_user(current_user):
        return current_user
    if not own_department:
        raise HTTPException(status_code=400, detail="Pick your department first")
    if not await is_enabled(db, own_department):
        raise HTTPException(status_code=403, detail="Elective Hub is not available for your department yet")
    return current_user


def _require_admin(user: User) -> None:
    if not is_admin_user(user):
        raise HTTPException(status_code=403, detail="Admin privileges required")


# ── Helpers ───────────────────────────────────────────────────────────────────

async def _content_counts(db: AsyncSession, subject_ids: List[str]) -> Dict[str, Dict[str, int]]:
    """{subject_id: {"syllabus": n, "pyq": n}} for published documents."""
    if not subject_ids:
        return {}
    rows = (await db.execute(
        select(Document.subject_id, Document.document_type, func.count(Document.id))
        .where(
            Document.subject_id.in_(subject_ids),
            Document.status.in_(_PUBLIC_DOC_STATUSES),
            Document.document_type.in_([DocumentTypeEnum.syllabus, DocumentTypeEnum.pyq]),
        )
        .group_by(Document.subject_id, Document.document_type)
    )).all()
    out: Dict[str, Dict[str, int]] = {}
    for sid, dtype, n in rows:
        key = dtype.value if hasattr(dtype, "value") else str(dtype)
        out.setdefault(sid, {})[key] = n
    return out


async def _added_ids(db: AsyncSession, user_id: str) -> set:
    rows = (await db.execute(
        select(UserElectiveSubject.subject_id).where(UserElectiveSubject.user_id == user_id)
    )).scalars().all()
    return set(rows)


def _subject_query():
    return (
        select(Subject, Semester.semester_number, Department.name, Department.school_id)
        .join(Semester, Semester.id == Subject.semester_id)
        .join(Department, Department.id == Subject.department_id)
        .where(Subject.is_active == True, Semester.is_active == True, Department.is_active == True)  # noqa: E712
    )


async def _to_hub_subjects(db: AsyncSession, rows, added: set) -> List[HubSubject]:
    counts = await _content_counts(db, [r[0].id for r in rows])
    items = []
    for subj, sem_no, dept_name, school_id in rows:
        c = counts.get(subj.id, {})
        stype = subj.subject_type.value if hasattr(subj.subject_type, "value") else subj.subject_type
        items.append(HubSubject(
            id=subj.id, name=subj.name, code=subj.code, credits=subj.credits, subject_type=stype,
            semester_id=subj.semester_id, semester_number=sem_no, department_id=subj.department_id,
            department_name=dept_name, school_id=school_id, has_syllabus=c.get("syllabus", 0) > 0,
            pyq_count=c.get("pyq", 0), added=subj.id in added,
        ))
    return items


# ── App endpoints ─────────────────────────────────────────────────────────────

@router.get("/status", response_model=HubStatus)
async def hub_status(
    response: Response,
    department_id: str = Query(..., min_length=1),
    db: AsyncSession = Depends(get_hub_db),
):
    """Whether the app should show Elective Hub for this department. No login needed."""
    response.headers["Cache-Control"] = "no-cache"
    return HubStatus(department_id=department_id, enabled=await is_enabled(db, department_id))


@router.get("/departments", response_model=List[HubDepartment])
async def hub_departments(
    db: AsyncSession = Depends(get_hub_db),
    current_user: User = Depends(require_hub_student),
    own_department: Optional[str] = Depends(own_department_id),
):
    """Other active departments that have at least one active subject."""
    q = (
        select(Department.id, Department.name, Department.code, Department.school_id, School.name,
               func.count(Subject.id))
        .join(School, School.id == Department.school_id, isouter=True)
        .join(Subject, (Subject.department_id == Department.id) & (Subject.is_active == True))  # noqa: E712
        .where(Department.is_active == True)  # noqa: E712
        .group_by(Department.id, Department.name, Department.code, Department.school_id, School.name)
    )
    if own_department:
        q = q.where(Department.id != own_department)
    rows = (await db.execute(q)).all()
    items = [HubDepartment(id=r[0], name=r[1], code=r[2], school_id=r[3], school_name=r[4], subject_count=r[5])
             for r in rows if r[5] > 0]
    items.sort(key=lambda d: (d.school_name or "", d.name.lower()))
    return items


@router.get("/departments/{department_id}/subjects", response_model=List[HubSemester])
async def hub_department_subjects(
    department_id: str,
    db: AsyncSession = Depends(get_hub_db),
    current_user: User = Depends(require_hub_student),
):
    dept = await db.get(Department, department_id)
    if dept is None or not dept.is_active:
        raise HTTPException(status_code=404, detail="Department not found")
    rows = (await db.execute(_subject_query().where(Subject.department_id == department_id))).all()
    subjects = await _to_hub_subjects(db, rows, await _added_ids(db, current_user.id))
    by_sem: Dict[str, HubSemester] = {}
    for s in subjects:
        sem = by_sem.setdefault(s.semester_id, HubSemester(
            semester_id=s.semester_id, semester_number=s.semester_number or 0, subjects=[]))
        sem.subjects.append(s)
    out = sorted(by_sem.values(), key=lambda x: x.semester_number)
    for sem in out:
        sem.subjects.sort(key=lambda s: s.name.lower())
    return out


@router.get("/search", response_model=List[HubSubject])
async def hub_search(
    q: str = Query(..., min_length=2, max_length=80),
    db: AsyncSession = Depends(get_hub_db),
    current_user: User = Depends(require_hub_student),
    own_department: Optional[str] = Depends(own_department_id),
):
    """Subjects in other departments whose name or code matches."""
    term = f"%{q.strip()}%"
    query = _subject_query().where(or_(Subject.name.ilike(term), Subject.code.ilike(term)))
    if own_department:
        query = query.where(Subject.department_id != own_department)
    rows = (await db.execute(query.order_by(Subject.name).limit(40))).all()
    return await _to_hub_subjects(db, rows, await _added_ids(db, current_user.id))


@router.get("/my-subjects", response_model=List[HubSubject])
async def my_subjects(
    db: AsyncSession = Depends(get_hub_db),
    current_user: User = Depends(require_hub_student),
):
    added = (await db.execute(
        select(UserElectiveSubject.subject_id, UserElectiveSubject.created_at)
        .where(UserElectiveSubject.user_id == current_user.id)
        .order_by(UserElectiveSubject.created_at, UserElectiveSubject.id)
    )).all()
    if not added:
        return []
    order = {sid: i for i, (sid, _) in enumerate(added)}
    rows = (await db.execute(_subject_query().where(Subject.id.in_(list(order))))).all()
    items = await _to_hub_subjects(db, rows, set(order))
    items.sort(key=lambda s: order.get(s.id, 0))
    return items


@router.post("/my-subjects", response_model=HubSubject, status_code=status.HTTP_201_CREATED)
async def add_subject(
    body: AddSubject,
    db: AsyncSession = Depends(get_hub_db),
    current_user: User = Depends(require_hub_student),
    own_department: Optional[str] = Depends(own_department_id),
):
    if getattr(current_user, "is_virtual_admin", False):
        raise HTTPException(status_code=400, detail="Admin accounts can't add subjects")
    rows = (await db.execute(_subject_query().where(Subject.id == body.subject_id))).all()
    if not rows:
        raise HTTPException(status_code=404, detail="Subject not found")
    if own_department and rows[0][0].department_id == own_department:
        raise HTTPException(status_code=400, detail="This subject is already in your own department")

    existing = await _added_ids(db, current_user.id)
    if body.subject_id not in existing:
        if len(existing) >= MAX_SUBJECTS_PER_STUDENT:
            raise HTTPException(
                status_code=400,
                detail=f"You can add up to {MAX_SUBJECTS_PER_STUDENT} subjects. Remove one to add another.",
            )
        db.add(UserElectiveSubject(user_id=current_user.id, subject_id=body.subject_id))
        await db.commit()
        existing.add(body.subject_id)
    return (await _to_hub_subjects(db, rows, existing))[0]


@router.delete("/my-subjects/{subject_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_subject(
    subject_id: str,
    db: AsyncSession = Depends(get_hub_db),
    current_user: User = Depends(get_current_user),
):
    # No hub check: a student can always clean up, even after it is switched off.
    row = (await db.execute(
        select(UserElectiveSubject).where(
            UserElectiveSubject.user_id == current_user.id, UserElectiveSubject.subject_id == subject_id)
    )).scalars().first()
    if row is not None:
        await db.delete(row)
        await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ── Admin endpoints ───────────────────────────────────────────────────────────

@router.get("/admin/departments", response_model=List[AdminHubDepartment])
async def admin_departments(
    db: AsyncSession = Depends(get_hub_db),
    current_user: User = Depends(get_current_user),
):
    _require_admin(current_user)
    depts = (await db.execute(
        select(Department.id, Department.name, Department.code, Department.school_id, School.name,
               Department.is_active)
        .join(School, School.id == Department.school_id, isouter=True)
    )).all()
    enabled = await enabled_department_ids(db)
    students = dict((await db.execute(
        select(User.department_id, func.count(User.id)).where(User.department_id.isnot(None))
        .group_by(User.department_id)
    )).all())
    usage_rows = (await db.execute(
        select(User.department_id, func.count(func.distinct(UserElectiveSubject.user_id)),
               func.count(UserElectiveSubject.id))
        .join(User, User.id == UserElectiveSubject.user_id)
        .group_by(User.department_id)
    )).all()
    usage = {r[0]: (r[1], r[2]) for r in usage_rows}
    items = [
        AdminHubDepartment(
            id=d[0], name=d[1], code=d[2], school_id=d[3], school_name=d[4],
            is_active=d[5] if d[5] is not None else True, enabled=d[0] in enabled,
            students=students.get(d[0], 0), students_using=usage.get(d[0], (0, 0))[0],
            subjects_added=usage.get(d[0], (0, 0))[1],
        )
        for d in depts
    ]
    items.sort(key=lambda d: (d.school_name or "", d.name.lower()))
    return items


@router.put("/admin/departments", response_model=AdminToggleResult)
async def admin_toggle(
    body: AdminToggle,
    db: AsyncSession = Depends(get_hub_db),
    current_user: User = Depends(get_current_user),
):
    _require_admin(current_user)
    ids = list(dict.fromkeys(body.department_ids))
    found = set((await db.execute(select(Department.id).where(Department.id.in_(ids)))).scalars().all())
    missing = [i for i in ids if i not in found]
    if missing:
        raise HTTPException(status_code=404, detail=f"Department not found: {', '.join(missing[:5])}")
    rows = {r.department_id: r for r in (await db.execute(
        select(ElectiveHubSetting).where(ElectiveHubSetting.department_id.in_(ids))
    )).scalars().all()}
    who = getattr(current_user, "full_name", None) or getattr(current_user, "id", None)
    for dept_id in ids:
        row = rows.get(dept_id)
        if row is None:
            db.add(ElectiveHubSetting(department_id=dept_id, enabled=body.enabled, updated_by=who))
        else:
            row.enabled = body.enabled
            row.updated_by = who
    await db.commit()
    logger.info(f"[ElectiveHub] {who} set enabled={body.enabled} for {len(ids)} departments")
    return AdminToggleResult(updated=len(ids), enabled=body.enabled)
