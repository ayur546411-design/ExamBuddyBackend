from sqlalchemy import Boolean, Column, DateTime, String, UniqueConstraint
from sqlalchemy.sql import func
from app.db.base import Base
import uuid


class ElectiveHubSetting(Base):
    """Whether a department's students see Elective Hub in the app. No row = off."""
    __tablename__ = "elective_hub_settings"

    department_id = Column(String, primary_key=True)
    enabled = Column(Boolean(), nullable=False, default=False)
    updated_by = Column(String, nullable=True)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class UserElectiveSubject(Base):
    """A subject from another department that a student added to their Elective Hub."""
    __tablename__ = "user_elective_subjects"
    __table_args__ = (UniqueConstraint("user_id", "subject_id", name="uq_user_elective_subject"),)

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, nullable=False, index=True)
    subject_id = Column(String, nullable=False, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
