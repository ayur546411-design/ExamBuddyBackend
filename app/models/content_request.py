from sqlalchemy import Column, DateTime, Integer, String, Text
from sqlalchemy.sql import func
from app.db.base import Base
import uuid


class ContentRequest(Base):
    """A student asking for study material that isn't uploaded yet (syllabus, PYQs, notes)."""
    __tablename__ = "content_requests"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, nullable=True, index=True)
    user_name = Column(String, nullable=True)
    kind = Column(String(16), nullable=False, default="syllabus")   # syllabus | pyq | notes
    department_id = Column(String, nullable=False, index=True)
    semester_number = Column(Integer, nullable=True)                # null = whole department
    subject_id = Column(String, nullable=True)
    message = Column(Text, nullable=True)
    status = Column(String(16), nullable=False, default="open")    # open | done | dismissed
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    resolved_at = Column(DateTime(timezone=True), nullable=True)
