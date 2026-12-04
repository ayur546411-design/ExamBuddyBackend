from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, ConfigDict


class BannerPublic(BaseModel):
    """What the student app receives."""
    model_config = ConfigDict(from_attributes=True)

    id: str
    title: Optional[str] = None
    subtitle: Optional[str] = None
    tag: Optional[str] = None
    image_url: Optional[str] = None
    bg_color: Optional[str] = None
    cta_label: Optional[str] = None
    link_type: str = "none"
    link_value: Optional[str] = None


class BannerAdmin(BannerPublic):
    department_id: Optional[str] = None
    semester_id: Optional[str] = None
    starts_at: Optional[datetime] = None
    ends_at: Optional[datetime] = None
    is_active: bool = True
    sort_order: int = 0
    status: str = "live"  # live | scheduled | expired | off
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class BannerReorder(BaseModel):
    ids: List[str]
