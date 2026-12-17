from pydantic import BaseModel, Field
from typing import List, Optional
from datetime import date, datetime


class ExamTimetableEntryBase(BaseModel):
    branch_key: str
    branch_name: str
    program: Optional[str] = None
    semester_number: int = Field(ge=1, le=12)
    exam_date: date
    course_code: Optional[str] = None
    subject_name: str
    student_count: Optional[int] = None
    department_id: Optional[str] = None


class ExamTimetableEntryCreate(ExamTimetableEntryBase):
    pass


class ExamTimetableEntryUpdate(BaseModel):
    branch_key: Optional[str] = None
    branch_name: Optional[str] = None
    program: Optional[str] = None
    semester_number: Optional[int] = Field(default=None, ge=1, le=12)
    exam_date: Optional[date] = None
    course_code: Optional[str] = None
    subject_name: Optional[str] = None
    student_count: Optional[int] = None
    department_id: Optional[str] = None


class ExamTimetableEntry(ExamTimetableEntryBase):
    id: str
    timetable_id: str

    class Config:
        from_attributes = True


class ExamTimetableMeta(BaseModel):
    title: str
    reference: Optional[str] = None
    session: Optional[str] = None
    exam_time: Optional[str] = None
    venue: Optional[str] = None
    notes: Optional[str] = None


class ExamTimetableCreate(ExamTimetableMeta):
    is_published: bool = False


class ExamTimetableUpdate(BaseModel):
    title: Optional[str] = None
    reference: Optional[str] = None
    session: Optional[str] = None
    exam_time: Optional[str] = None
    venue: Optional[str] = None
    notes: Optional[str] = None
    is_published: Optional[bool] = None


class ExamTimetableImport(BaseModel):
    """Same shape as app/data/exam_timetable_*.json."""
    timetable: ExamTimetableCreate
    entries: List[ExamTimetableEntryCreate]


class BranchSummary(BaseModel):
    branch_key: str
    branch_name: str
    department_id: Optional[str] = None
    department_name: Optional[str] = None
    semesters: List[int]
    entry_count: int


class ExamTimetableSummary(ExamTimetableMeta):
    id: str
    is_published: bool
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    entry_count: int = 0
    unmatched_count: int = 0
    first_date: Optional[date] = None
    last_date: Optional[date] = None


class ExamTimetableDetail(ExamTimetableSummary):
    entries: List[ExamTimetableEntry] = []
    branches: List[BranchSummary] = []


class BranchAssign(BaseModel):
    department_id: Optional[str] = None


class StudentExamTimetable(ExamTimetableMeta):
    """What the app shows: one timetable, only the student's department's papers."""
    id: str
    updated_at: Optional[datetime] = None
    entries: List[ExamTimetableEntry]


class ProgrammeOption(BaseModel):
    """One programme (branch key) a student can pick, e.g. B.Pharm or M.Pharm Pharmacology."""
    programme_key: str
    programme_name: str
    program: Optional[str] = None
    semesters: List[int]
    entry_count: int
