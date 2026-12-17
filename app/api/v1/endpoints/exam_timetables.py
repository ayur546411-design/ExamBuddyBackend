"""
End-semester exam timetables.

Public:  GET /exam-timetables/programmes?department_id=&semester_number=
         Programmes (branch keys) with published papers in a department, for the app's picker.
         GET /exam-timetables/active?department_id=&semester_number=&programme_key=
         Published timetables, only the given department's papers (the app's view).
         When one department and semester holds papers for more than one programme
         (e.g. B.Pharm and M.Pharm under Pharmacy), those papers are only returned
         to a request that names its programme_key, so no client sees a mixed list.
Admin:   list, import (JSON), edit details, publish/unpublish, add/edit/delete papers,
         map a branch to a department, re-run automatic department matching, delete.
"""
from collections import OrderedDict
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select, func, update, delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.models.department import Department
from app.models.exam_timetable import ExamTimetable, ExamTimetableEntry
from app.models.user import User
from app.schemas.exam_timetable import (
    BranchAssign,
    BranchSummary,
    ExamTimetableCreate,
    ExamTimetableDetail,
    ExamTimetableEntry as EntrySchema,
    ExamTimetableEntryCreate,
    ExamTimetableEntryUpdate,
    ExamTimetableImport,
    ExamTimetableSummary,
    ExamTimetableUpdate,
    ProgrammeOption,
    StudentExamTimetable,
)
from app.services.exam_timetable_matching import match_department
from app.services.exam_timetable_setup import ensure_exam_tables
from app.api.v1.endpoints.users import get_current_user
from app.api.v1.endpoints.notifications import is_admin_user

router = APIRouter()


async def get_timetable_db(db: AsyncSession = Depends(get_db)) -> AsyncSession:
    await ensure_exam_tables(db)
    return db

META_FIELDS = ("title", "reference", "session", "exam_time", "venue", "notes")


async def require_admin(current_user: User = Depends(get_current_user)) -> User:
    if not is_admin_user(current_user):
        raise HTTPException(status_code=403, detail="Only admins can manage exam timetables")
    return current_user


async def _departments(db: AsyncSession):
    rows = (await db.execute(select(Department.id, Department.name, Department.code))).all()
    return [(r[0], r[1], r[2]) for r in rows]


async def _get_timetable(db: AsyncSession, timetable_id: str) -> ExamTimetable:
    tt = await db.get(ExamTimetable, timetable_id)
    if tt is None:
        raise HTTPException(status_code=404, detail="Timetable not found")
    return tt


async def _check_department(db: AsyncSession, department_id: Optional[str]) -> None:
    if department_id and await db.get(Department, department_id) is None:
        raise HTTPException(status_code=400, detail="Department not found")


def _sorted(entries):
    return sorted(entries, key=lambda e: (e.exam_date, e.semester_number, e.branch_name, e.course_code or ""))


async def _summaries(db: AsyncSession, ids: Optional[List[str]] = None) -> dict:
    q = select(
        ExamTimetableEntry.timetable_id,
        func.count(ExamTimetableEntry.id),
        func.count(ExamTimetableEntry.id).filter(ExamTimetableEntry.department_id.is_(None)),
        func.min(ExamTimetableEntry.exam_date),
        func.max(ExamTimetableEntry.exam_date),
    ).group_by(ExamTimetableEntry.timetable_id)
    if ids is not None:
        q = q.where(ExamTimetableEntry.timetable_id.in_(ids))
    return {r[0]: r[1:] for r in (await db.execute(q)).all()}


def _summary(tt: ExamTimetable, stats) -> dict:
    count, unmatched, first, last = stats or (0, 0, None, None)
    data = {f: getattr(tt, f) for f in META_FIELDS}
    data.update(
        id=tt.id, is_published=bool(tt.is_published), created_at=tt.created_at, updated_at=tt.updated_at,
        entry_count=count, unmatched_count=unmatched, first_date=first, last_date=last,
    )
    return data


async def _detail(db: AsyncSession, tt: ExamTimetable) -> ExamTimetableDetail:
    entries = _sorted((await db.execute(
        select(ExamTimetableEntry).where(ExamTimetableEntry.timetable_id == tt.id)
    )).scalars().all())
    dept_names = {d[0]: d[1] for d in await _departments(db)}

    branches: "OrderedDict[str, dict]" = OrderedDict()
    for e in sorted(entries, key=lambda e: e.branch_name):
        b = branches.setdefault(e.branch_key, {
            "branch_key": e.branch_key, "branch_name": e.branch_name,
            "department_ids": set(), "semesters": set(), "entry_count": 0,
        })
        b["department_ids"].add(e.department_id)
        b["semesters"].add(e.semester_number)
        b["entry_count"] += 1
    branch_list = []
    for b in branches.values():
        ids = b.pop("department_ids")
        dept_id = next(iter(ids)) if len(ids) == 1 else None
        branch_list.append(BranchSummary(
            **b | {"semesters": sorted(b["semesters"])},
            department_id=dept_id,
            department_name=dept_names.get(dept_id) if dept_id else ("Mixed" if len(ids) > 1 else None),
        ))

    stats = (await _summaries(db, [tt.id])).get(tt.id)
    return ExamTimetableDetail(
        **_summary(tt, stats),
        entries=[EntrySchema.model_validate(e) for e in entries],
        branches=branch_list,
    )


# ── Public (the app) ─────────────────────────────────────────────────────────

async def _published_entries(db: AsyncSession, department_id: str, semester_number: Optional[int]):
    q = (
        select(ExamTimetableEntry, ExamTimetable)
        .join(ExamTimetable, ExamTimetable.id == ExamTimetableEntry.timetable_id)
        .where(ExamTimetable.is_published.is_(True), ExamTimetableEntry.department_id == department_id)
    )
    if semester_number is not None:
        q = q.where(ExamTimetableEntry.semester_number == semester_number)
    return (await db.execute(q)).all()


def _shared_semesters(rows) -> set:
    """Semesters in which more than one programme (branch key) has papers."""
    keys: dict = {}
    for entry, _ in rows:
        keys.setdefault(entry.semester_number, set()).add(entry.branch_key)
    return {sem for sem, k in keys.items() if len(k) > 1}


@router.get("/programmes", response_model=List[ProgrammeOption])
async def get_programmes(
    response: Response,
    department_id: str = Query(..., min_length=1),
    semester_number: Optional[int] = Query(None, ge=1, le=12),
    db: AsyncSession = Depends(get_timetable_db),
):
    """Programmes with published papers. The app asks the student to pick one when
    more than one is listed for their semester."""
    rows = await _published_entries(db, department_id, semester_number)
    options: "OrderedDict[str, dict]" = OrderedDict()
    for entry, _ in sorted(rows, key=lambda r: r[0].branch_name):
        o = options.setdefault(entry.branch_key, {
            "programme_key": entry.branch_key, "programme_name": entry.branch_name,
            "program": entry.program, "semesters": set(), "entry_count": 0,
        })
        o["semesters"].add(entry.semester_number)
        o["entry_count"] += 1
    response.headers["Cache-Control"] = "public, max-age=60, s-maxage=120"
    return [ProgrammeOption(**o | {"semesters": sorted(o["semesters"])}) for o in options.values()]


@router.get("/active", response_model=List[StudentExamTimetable])
async def get_active_timetables(
    response: Response,
    department_id: str = Query(..., min_length=1),
    semester_number: Optional[int] = Query(None, ge=1, le=12),
    programme_key: Optional[str] = Query(None, min_length=1),
    db: AsyncSession = Depends(get_timetable_db),
):
    rows = await _published_entries(db, department_id, semester_number)
    if programme_key is not None:
        rows = [r for r in rows if r[0].branch_key == programme_key]
    else:
        # Older apps send no programme: hide semesters shared by several programmes
        # rather than show them mixed. Single-programme departments (B.Tech) are unchanged.
        shared = _shared_semesters(rows)
        rows = [r for r in rows if r[0].semester_number not in shared]

    grouped: "OrderedDict[str, dict]" = OrderedDict()
    for entry, tt in rows:
        g = grouped.setdefault(tt.id, {"tt": tt, "entries": []})
        g["entries"].append(entry)
    result = []
    for g in grouped.values():
        tt = g["tt"]
        result.append(StudentExamTimetable(
            id=tt.id, updated_at=tt.updated_at, **{f: getattr(tt, f) for f in META_FIELDS},
            entries=[EntrySchema.model_validate(e) for e in _sorted(g["entries"])],
        ))
    # Newest exams first.
    result.sort(key=lambda t: max(e.exam_date for e in t.entries), reverse=True)
    # Short edge cache, like banners: admin changes show within ~2 minutes.
    response.headers["Cache-Control"] = "public, max-age=60, s-maxage=120"
    return result


# ── Admin ────────────────────────────────────────────────────────────────────

@router.get("/", response_model=List[ExamTimetableSummary])
async def list_timetables(db: AsyncSession = Depends(get_timetable_db), _: User = Depends(require_admin)):
    tts = (await db.execute(select(ExamTimetable).order_by(ExamTimetable.created_at.desc()))).scalars().all()
    stats = await _summaries(db)
    return [ExamTimetableSummary(**_summary(tt, stats.get(tt.id))) for tt in tts]


@router.post("/", response_model=ExamTimetableDetail, status_code=status.HTTP_201_CREATED)
async def create_timetable(payload: ExamTimetableCreate, db: AsyncSession = Depends(get_timetable_db), _: User = Depends(require_admin)):
    tt = ExamTimetable(**payload.model_dump())
    db.add(tt)
    await db.commit()
    await db.refresh(tt)
    return await _detail(db, tt)


@router.post("/import", response_model=ExamTimetableDetail, status_code=status.HTTP_201_CREATED)
async def import_timetable(payload: ExamTimetableImport, db: AsyncSession = Depends(get_timetable_db), _: User = Depends(require_admin)):
    """Create a timetable with all its papers. Departments are matched by branch when not given."""
    if not payload.entries:
        raise HTTPException(status_code=400, detail="The timetable has no papers")
    departments = await _departments(db)
    known = {d[0] for d in departments}
    tt = ExamTimetable(**payload.timetable.model_dump())
    db.add(tt)
    await db.flush()
    for item in payload.entries:
        data = item.model_dump()
        if data.get("department_id") not in known:
            data["department_id"] = match_department(data["branch_key"], departments)
        db.add(ExamTimetableEntry(timetable_id=tt.id, **data))
    await db.commit()
    await db.refresh(tt)
    return await _detail(db, tt)


@router.get("/{timetable_id}", response_model=ExamTimetableDetail)
async def get_timetable(timetable_id: str, db: AsyncSession = Depends(get_timetable_db), _: User = Depends(require_admin)):
    return await _detail(db, await _get_timetable(db, timetable_id))


@router.patch("/{timetable_id}", response_model=ExamTimetableDetail)
async def update_timetable(timetable_id: str, payload: ExamTimetableUpdate, db: AsyncSession = Depends(get_timetable_db), _: User = Depends(require_admin)):
    tt = await _get_timetable(db, timetable_id)
    for key, value in payload.model_dump(exclude_unset=True).items():
        if key == "title" and not (value or "").strip():
            raise HTTPException(status_code=400, detail="Title can't be empty")
        setattr(tt, key, value)
    await db.commit()
    await db.refresh(tt)
    return await _detail(db, tt)


@router.delete("/{timetable_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_timetable(timetable_id: str, db: AsyncSession = Depends(get_timetable_db), _: User = Depends(require_admin)):
    tt = await _get_timetable(db, timetable_id)
    await db.execute(delete(ExamTimetableEntry).where(ExamTimetableEntry.timetable_id == tt.id))
    await db.delete(tt)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{timetable_id}/entries", response_model=EntrySchema, status_code=status.HTTP_201_CREATED)
async def add_entry(timetable_id: str, payload: ExamTimetableEntryCreate, db: AsyncSession = Depends(get_timetable_db), _: User = Depends(require_admin)):
    tt = await _get_timetable(db, timetable_id)
    await _check_department(db, payload.department_id)
    data = payload.model_dump()
    if not data.get("department_id"):
        data["department_id"] = match_department(data["branch_key"], await _departments(db))
    entry = ExamTimetableEntry(timetable_id=tt.id, **data)
    db.add(entry)
    tt.updated_at = func.now()
    await db.commit()
    await db.refresh(entry)
    return entry


@router.patch("/{timetable_id}/entries/{entry_id}", response_model=EntrySchema)
async def update_entry(timetable_id: str, entry_id: str, payload: ExamTimetableEntryUpdate, db: AsyncSession = Depends(get_timetable_db), _: User = Depends(require_admin)):
    entry = await db.get(ExamTimetableEntry, entry_id)
    if entry is None or entry.timetable_id != timetable_id:
        raise HTTPException(status_code=404, detail="Paper not found")
    data = payload.model_dump(exclude_unset=True)
    if "department_id" in data:
        await _check_department(db, data["department_id"])
    for key, value in data.items():
        if key in ("subject_name", "branch_key", "branch_name", "exam_date", "semester_number") and value in (None, ""):
            raise HTTPException(status_code=400, detail=f"{key} can't be empty")
        setattr(entry, key, value)
    tt = await db.get(ExamTimetable, timetable_id)
    tt.updated_at = func.now()
    await db.commit()
    await db.refresh(entry)
    return entry


@router.delete("/{timetable_id}/entries/{entry_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_entry(timetable_id: str, entry_id: str, db: AsyncSession = Depends(get_timetable_db), _: User = Depends(require_admin)):
    entry = await db.get(ExamTimetableEntry, entry_id)
    if entry is None or entry.timetable_id != timetable_id:
        raise HTTPException(status_code=404, detail="Paper not found")
    await db.delete(entry)
    tt = await db.get(ExamTimetable, timetable_id)
    tt.updated_at = func.now()
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/{timetable_id}/branches/{branch_key}", response_model=ExamTimetableDetail)
async def assign_branch(timetable_id: str, branch_key: str, payload: BranchAssign, db: AsyncSession = Depends(get_timetable_db), _: User = Depends(require_admin)):
    """Point every paper of one branch at a department (or clear it with null)."""
    tt = await _get_timetable(db, timetable_id)
    await _check_department(db, payload.department_id)
    result = await db.execute(
        update(ExamTimetableEntry)
        .where(ExamTimetableEntry.timetable_id == tt.id, ExamTimetableEntry.branch_key == branch_key)
        .values(department_id=payload.department_id)
    )
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="Branch not found in this timetable")
    tt.updated_at = func.now()
    await db.commit()
    await db.refresh(tt)
    return await _detail(db, tt)


@router.post("/{timetable_id}/rematch", response_model=ExamTimetableDetail)
async def rematch_departments(timetable_id: str, db: AsyncSession = Depends(get_timetable_db), _: User = Depends(require_admin)):
    """Match papers that have no department yet, by branch name (e.g. after adding a department)."""
    tt = await _get_timetable(db, timetable_id)
    departments = await _departments(db)
    keys = (await db.execute(
        select(ExamTimetableEntry.branch_key).distinct()
        .where(ExamTimetableEntry.timetable_id == tt.id, ExamTimetableEntry.department_id.is_(None))
    )).scalars().all()
    for key in keys:
        dept_id = match_department(key, departments)
        if dept_id:
            await db.execute(
                update(ExamTimetableEntry)
                .where(ExamTimetableEntry.timetable_id == tt.id, ExamTimetableEntry.branch_key == key,
                       ExamTimetableEntry.department_id.is_(None))
                .values(department_id=dept_id)
            )
    await db.commit()
    await db.refresh(tt)
    return await _detail(db, tt)
