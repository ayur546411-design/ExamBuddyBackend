from sqlalchemy import Column, String, DateTime, Boolean, Integer
from sqlalchemy.sql import func
from app.db.base import Base
import uuid


class Banner(Base):
    """A slide in the student app's Home banner slider, managed from the admin panel."""
    __tablename__ = "banners"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    title = Column(String, nullable=True)
    subtitle = Column(String, nullable=True)
    tag = Column(String, nullable=True)            # e.g. "Important", "Event"
    image_url = Column(String, nullable=True)      # Cloudinary secure URL
    image_public_id = Column(String, nullable=True)
    bg_color = Column(String, nullable=True)       # hex, used when there is no image
    cta_label = Column(String, nullable=True)
    link_type = Column(String, nullable=False, default="none")  # none | url | document | screen
    link_value = Column(String, nullable=True)
    department_id = Column(String, nullable=True, index=True)   # null = every department
    semester_id = Column(String, nullable=True, index=True)     # null = every semester
    starts_at = Column(DateTime(timezone=True), nullable=True)
    ends_at = Column(DateTime(timezone=True), nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)
    sort_order = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
