from sqlalchemy import Column, String, Boolean, DateTime, Date, Integer, ForeignKey, Index
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from app.db.base import Base
import uuid


class ExamTimetable(Base):
    """One published exam schedule, e.g. a Controller of Examinations office memorandum."""
    __tablename__ = "exam_timetables"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    title = Column(String, nullable=False)
    reference = Column(String, nullable=True)   # e.g. "OM No. 516/Exam/2026 dated 13.11.2026"
    session = Column(String, nullable=True)     # e.g. "2026-27"
    exam_time = Column(String, nullable=True)   # e.g. "10:00 AM - 1:00 PM"
    venue = Column(String, nullable=True)
    notes = Column(String, nullable=True)
    is_published = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    entries = relationship(
        "ExamTimetableEntry",
        back_populates="timetable",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class ExamTimetableEntry(Base):
    """One paper: a date, course code and subject for one branch and semester."""
    __tablename__ = "exam_timetable_entries"
    __table_args__ = (
        Index("ix_exam_tt_entries_dept_sem", "department_id", "semester_number"),
    )

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    timetable_id = Column(String, ForeignKey("exam_timetables.id", ondelete="CASCADE"), nullable=False, index=True)
    # Set when the branch is matched to a department; students see entries by this.
    department_id = Column(String, ForeignKey("departments.id", ondelete="SET NULL"), nullable=True)
    branch_key = Column(String, nullable=False)    # stable key from the source, e.g. "IT", "CSE"
    branch_name = Column(String, nullable=False)   # as printed, e.g. "Information Technology"
    program = Column(String, nullable=True)        # e.g. "B.Tech."
    semester_number = Column(Integer, nullable=False)
    exam_date = Column(Date, nullable=False)
    course_code = Column(String, nullable=True)
    subject_name = Column(String, nullable=False)
    student_count = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    timetable = relationship("ExamTimetable", back_populates="entries")
