"""Home banner slider for the student app.

Students read live banners from GET /banners/active (no login needed, so the app
can show them instantly). Admins list, create, edit, reorder and delete banners,
and upload an image for each one.
"""
import logging
import re
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile, status
from sqlalchemy import or_, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.api.v1.endpoints.users import get_current_user
from app.db.session import get_db
from app.models.banner import Banner
from app.models.user import User, UserRoleEnum
from app.schemas.banner import BannerAdmin, BannerPublic, BannerReorder
from app.services.cloudinary_service import upload_file_to_cloudinary

logger = logging.getLogger(__name__)
router = APIRouter()

MAX_LIVE = 5
MAX_IMAGE_BYTES = 2 * 1024 * 1024
IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}
LINK_TYPES = {"none", "url", "document", "screen"}
HEX_COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")

_table_ready = False

CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS banners (
    id VARCHAR PRIMARY KEY,
    title VARCHAR,
    subtitle VARCHAR,
    tag VARCHAR,
    image_url VARCHAR,
    image_public_id VARCHAR,
    bg_color VARCHAR,
    cta_label VARCHAR,
    link_type VARCHAR NOT NULL DEFAULT 'none',
    link_value VARCHAR,
    department_id VARCHAR,
    semester_id VARCHAR,
    starts_at TIMESTAMPTZ,
    ends_at TIMESTAMPTZ,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ DEFAULT now(),
    updated_at TIMESTAMPTZ DEFAULT now()
)
"""


async def ensure_banner_table(db: AsyncSession) -> None:
    """Create the table on first use in case a deploy skipped the migration."""
    global _table_ready
    if _table_ready:
        return
    try:
        await db.execute(text(CREATE_TABLE_SQL))
        await db.commit()
        _table_ready = True
    except Exception as exc:  # the migration may already own it; carry on
        await db.rollback()
        logger.warning(f"[Banners] ensure table skipped: {exc}")
        _table_ready = True


def _is_admin(user: User) -> bool:
    role = getattr(user, "role", None)
    if isinstance(role, str) and role.lower() == UserRoleEnum.admin.value:
        return True
    return role == UserRoleEnum.admin or bool(getattr(user, "is_admin", False))


def _require_admin(user: User) -> None:
    if not _is_admin(user):
        raise HTTPException(status_code=403, detail="Only admins can manage banners")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def banner_status(banner: Banner, now: Optional[datetime] = None) -> str:
    now = now or _now()
    if not banner.is_active:
        return "off"
    starts, ends = _aware(banner.starts_at), _aware(banner.ends_at)
    if ends and ends < now:
        return "expired"
    if starts and starts > now:
        return "scheduled"
    return "live"


def _to_admin(banner: Banner) -> BannerAdmin:
    data = BannerAdmin.model_validate(banner)
    data.status = banner_status(banner)
    return data


def _clean(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    value = value.strip()
    return value or None


def _parse_dt(value: Optional[str], field: str) -> Optional[datetime]:
    value = _clean(value)
    if not value:
        return None
    try:
        return _aware(datetime.fromisoformat(value.replace("Z", "+00:00")))
    except ValueError:
        raise HTTPException(status_code=400, detail=f"{field} must be an ISO date, e.g. 2026-12-22T09:00:00+05:30")


def _validate(link_type: str, link_value: Optional[str], bg_color: Optional[str]) -> None:
    if link_type not in LINK_TYPES:
        raise HTTPException(status_code=400, detail=f"link_type must be one of {sorted(LINK_TYPES)}")
    if link_type != "none" and not link_value:
        raise HTTPException(status_code=400, detail="link_value is required when the banner opens something")
    if link_type == "url" and link_value and not link_value.startswith(("https://", "http://")):
        raise HTTPException(status_code=400, detail="URL links must start with https://")
    if bg_color and not HEX_COLOR.match(bg_color):
        raise HTTPException(status_code=400, detail="bg_color must look like #2563EB")


async def _upload_image(image: UploadFile) -> dict:
    if image.content_type not in IMAGE_TYPES:
        raise HTTPException(status_code=400, detail="Upload a JPG, PNG or WebP image")
    data = await image.read()
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=400, detail="Image is larger than 2 MB")
    if not data:
        raise HTTPException(status_code=400, detail="The image file is empty")
    name = f"banner_{uuid.uuid4().hex[:12]}"
    try:
        uploaded = await upload_file_to_cloudinary(data, name, folder="exambuddy/banners", resource_type="image")
    except Exception:
        raise HTTPException(status_code=502, detail="Image upload failed. Please try again.")
    return uploaded


async def _live_count(db: AsyncSession, exclude_id: Optional[str] = None) -> int:
    result = await db.execute(select(Banner))
    return sum(1 for b in result.scalars().all() if b.id != exclude_id and banner_status(b) == "live")


# ── Student app ─────────────────────────────────────────────────────────────

@router.get("/active", response_model=List[BannerPublic])
async def get_active_banners(
    response: Response,
    department_id: Optional[str] = None,
    semester_id: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
):
    """Live banners for the app's Home slider, in display order (max 5)."""
    await ensure_banner_table(db)
    now = _now()
    query = select(Banner).where(
        Banner.is_active.is_(True),
        or_(Banner.starts_at.is_(None), Banner.starts_at <= now),
        or_(Banner.ends_at.is_(None), Banner.ends_at >= now),
        or_(Banner.department_id.is_(None), Banner.department_id == department_id) if department_id
        else Banner.department_id.is_(None),
        or_(Banner.semester_id.is_(None), Banner.semester_id == semester_id) if semester_id
        else Banner.semester_id.is_(None),
    ).order_by(Banner.sort_order.asc(), Banner.created_at.desc()).limit(MAX_LIVE)
    result = await db.execute(query)
    # Short edge cache: admin changes still show within ~2 minutes.
    response.headers["Cache-Control"] = "public, max-age=60, s-maxage=120"
    return result.scalars().all()


# ── Admin ───────────────────────────────────────────────────────────────────

@router.get("/", response_model=List[BannerAdmin])
async def list_banners(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_admin(current_user)
    await ensure_banner_table(db)
    result = await db.execute(select(Banner).order_by(Banner.sort_order.asc(), Banner.created_at.desc()))
    return [_to_admin(b) for b in result.scalars().all()]


@router.post("/", response_model=BannerAdmin, status_code=status.HTTP_201_CREATED)
async def create_banner(
    title: Optional[str] = Form(None),
    subtitle: Optional[str] = Form(None),
    tag: Optional[str] = Form(None),
    bg_color: Optional[str] = Form(None),
    cta_label: Optional[str] = Form(None),
    link_type: str = Form("none"),
    link_value: Optional[str] = Form(None),
    department_id: Optional[str] = Form(None),
    semester_id: Optional[str] = Form(None),
    starts_at: Optional[str] = Form(None),
    ends_at: Optional[str] = Form(None),
    is_active: bool = Form(True),
    image: Optional[UploadFile] = File(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_admin(current_user)
    await ensure_banner_table(db)
    link_value, bg_color = _clean(link_value), _clean(bg_color)
    _validate(link_type, link_value, bg_color)
    if not _clean(title) and not (image and image.filename):
        raise HTTPException(status_code=400, detail="Add an image or a title")
    start, end = _parse_dt(starts_at, "starts_at"), _parse_dt(ends_at, "ends_at")
    if start and end and end <= start:
        raise HTTPException(status_code=400, detail="The end date must be after the start date")

    banner = Banner(
        title=_clean(title), subtitle=_clean(subtitle), tag=_clean(tag), bg_color=bg_color,
        cta_label=_clean(cta_label), link_type=link_type, link_value=link_value,
        department_id=_clean(department_id), semester_id=_clean(semester_id),
        starts_at=start, ends_at=end, is_active=is_active,
    )
    if is_active and banner_status(banner) == "live" and await _live_count(db) >= MAX_LIVE:
        raise HTTPException(status_code=400, detail=f"Up to {MAX_LIVE} banners can be live at once. Turn one off first.")
    if image and image.filename:
        uploaded = await _upload_image(image)
        banner.image_url, banner.image_public_id = uploaded.get("url"), uploaded.get("public_id")

    result = await db.execute(select(Banner.sort_order))
    orders = [o for o in result.scalars().all() if o is not None]
    banner.sort_order = (max(orders) + 1) if orders else 0
    db.add(banner)
    await db.commit()
    await db.refresh(banner)
    logger.info(f"[Banners] created {banner.id} by {current_user.id}")
    return _to_admin(banner)


@router.put("/{banner_id}", response_model=BannerAdmin)
async def update_banner(
    banner_id: str,
    title: Optional[str] = Form(None),
    subtitle: Optional[str] = Form(None),
    tag: Optional[str] = Form(None),
    bg_color: Optional[str] = Form(None),
    cta_label: Optional[str] = Form(None),
    link_type: Optional[str] = Form(None),
    link_value: Optional[str] = Form(None),
    department_id: Optional[str] = Form(None),
    semester_id: Optional[str] = Form(None),
    starts_at: Optional[str] = Form(None),
    ends_at: Optional[str] = Form(None),
    is_active: Optional[bool] = Form(None),
    remove_image: bool = Form(False),
    image: Optional[UploadFile] = File(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Edit a banner. Text fields sent as an empty string are cleared; fields not sent are kept."""
    _require_admin(current_user)
    await ensure_banner_table(db)
    banner = await db.get(Banner, banner_id)
    if not banner:
        raise HTTPException(status_code=404, detail="Banner not found")

    for field, value in (("title", title), ("subtitle", subtitle), ("tag", tag), ("bg_color", bg_color),
                         ("cta_label", cta_label), ("link_value", link_value),
                         ("department_id", department_id), ("semester_id", semester_id)):
        if value is not None:
            setattr(banner, field, _clean(value))
    if link_type is not None:
        banner.link_type = link_type
    if starts_at is not None:
        banner.starts_at = _parse_dt(starts_at, "starts_at")
    if ends_at is not None:
        banner.ends_at = _parse_dt(ends_at, "ends_at")
    if is_active is not None:
        banner.is_active = is_active
    _validate(banner.link_type, banner.link_value, banner.bg_color)
    if banner.starts_at and banner.ends_at and _aware(banner.ends_at) <= _aware(banner.starts_at):
        raise HTTPException(status_code=400, detail="The end date must be after the start date")
    if banner_status(banner) == "live" and await _live_count(db, exclude_id=banner.id) >= MAX_LIVE:
        raise HTTPException(status_code=400, detail=f"Up to {MAX_LIVE} banners can be live at once. Turn one off first.")

    if remove_image:
        banner.image_url = banner.image_public_id = None
    if image and image.filename:
        uploaded = await _upload_image(image)
        banner.image_url, banner.image_public_id = uploaded.get("url"), uploaded.get("public_id")
    if not banner.title and not banner.image_url:
        raise HTTPException(status_code=400, detail="A banner needs an image or a title")

    db.add(banner)
    await db.commit()
    await db.refresh(banner)
    return _to_admin(banner)


@router.post("/reorder", response_model=List[BannerAdmin])
async def reorder_banners(
    payload: BannerReorder,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Set display order: ids first to last."""
    _require_admin(current_user)
    await ensure_banner_table(db)
    result = await db.execute(select(Banner))
    banners = {b.id: b for b in result.scalars().all()}
    unknown = [i for i in payload.ids if i not in banners]
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unknown banner ids: {unknown}")
    for index, banner_id in enumerate(payload.ids):
        banners[banner_id].sort_order = index
        db.add(banners[banner_id])
    await db.commit()
    for banner in banners.values():
        await db.refresh(banner)
    ordered = sorted(banners.values(), key=lambda b: (b.sort_order, b.id))
    return [_to_admin(b) for b in ordered]


@router.delete("/{banner_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_banner(
    banner_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_admin(current_user)
    await ensure_banner_table(db)
    banner = await db.get(Banner, banner_id)
    if not banner:
        raise HTTPException(status_code=404, detail="Banner not found")
    await db.delete(banner)
    await db.commit()
