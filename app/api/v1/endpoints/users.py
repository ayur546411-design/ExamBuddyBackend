from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer, HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import text
from sqlalchemy.future import select
from jose import jwt
from typing import Optional
from datetime import datetime, timezone

from app.db.session import get_db
from app.models.user import User, UserRoleEnum
from app.models.admin_user import AdminUser
from app.schemas.user import User as UserSchema
from app.core.config import settings
from app.utils.security import decode_token, ACCESS_TOKEN_TYPE

import logging

logger = logging.getLogger(__name__)

router = APIRouter()
oauth2_scheme = OAuth2PasswordBearer(tokenUrl=f"{settings.API_V1_STR}/auth/login")
http_bearer = HTTPBearer(auto_error=False)

async def get_current_user(token: str = Depends(oauth2_scheme), db: AsyncSession = Depends(get_db)) -> User:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    # Only access tokens are accepted here; a refresh token is rejected.
    user_id = decode_token(token, ACCESS_TOKEN_TYPE)
    if user_id is None:
        raise credentials_exception

    user = await resolve_token_subject(user_id, db)
    if user is None:
        raise credentials_exception
    return user


def _virtual_admin(subject_id: str, full_name: str) -> User:
    """
    In-memory admin principal for logins that have no `users` row:
    admin_users accounts and env master admins. It is never added to the
    session, so nothing is written for it. `is_virtual_admin` tells callers
    not to use its id as a users.id foreign key.
    """
    admin = User(
        id=subject_id,
        full_name=full_name or "Admin",
        hashed_password="",
        role=UserRoleEnum.admin,
        is_admin=True,
        is_active=True,
        created_at=datetime.now(timezone.utc),
    )
    admin.is_virtual_admin = True
    return admin


async def resolve_token_subject(subject_id: str, db: AsyncSession) -> Optional[User]:
    """
    Maps a token subject to a principal:
      1. a row in `users` (students, legacy admins)
      2. an active row in `admin_users` (dashboard admins)
      3. "admin-<USERID>" for an env master admin (works even if the DB is down)
    """
    master_prefix = "admin-"
    if subject_id.startswith(master_prefix):
        master_uid = subject_id[len(master_prefix):].upper()
        if master_uid in settings.master_admins:
            return _virtual_admin(subject_id, f"Master Admin {master_uid}")

    user = await db.get(User, subject_id)
    if user is not None:
        return user

    return await _lookup_admin_user(subject_id, db)


async def _lookup_admin_user(subject_id: str, db: AsyncSession) -> Optional[User]:
    """
    Finds an active admin_users row by id. The live admin_users table can
    differ from the AdminUser model (for example a missing created_at
    column), so the ORM lookup falls back to plain SQL that reads only the
    columns login itself relies on. Each failed attempt is rolled back,
    otherwise Postgres rejects every later query in the request.
    """
    try:
        admin_row = await db.get(AdminUser, subject_id)
        if admin_row is not None and admin_row.is_active is not False:
            return _virtual_admin(admin_row.id, admin_row.full_name)
        return None
    except Exception as orm_err:
        logger.warning(f"[Auth] AdminUser ORM lookup failed, using SQL fallback: {orm_err}")
        await db.rollback()

    for tbl_name in ['public.admin_users', 'public."adminUser"', 'public.adminuser']:
        try:
            result = await db.execute(
                text(f"SELECT id, is_active FROM {tbl_name} WHERE id = :id LIMIT 1"),
                {"id": subject_id},
            )
            row = result.first()
        except Exception as tbl_err:
            logger.debug(f"[Auth] Token lookup in {tbl_name} failed: {tbl_err}")
            await db.rollback()
            continue
        if row is None:
            continue
        if row[1] is False:
            return None
        return _virtual_admin(str(row[0]), "Admin")

    return None


async def optional_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(http_bearer),
    db: AsyncSession = Depends(get_db),
) -> Optional[User]:
    if credentials is None or not credentials.credentials:
        return None

    user_id = decode_token(credentials.credentials, ACCESS_TOKEN_TYPE)
    if user_id is None:
        return None

    return await resolve_token_subject(user_id, db)

@router.get("")
@router.get("/", include_in_schema=False)
async def list_users(
    limit: int = 200,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Admin-only list of app users for the dashboard's Users page."""
    from app.api.v1.endpoints.documents import is_admin_user
    if not is_admin_user(current_user):
        raise HTTPException(status_code=403, detail="Only admins can list users")
    limit = max(1, min(limit, 1000))
    result = await db.execute(select(User).order_by(User.created_at.desc()).limit(limit))
    return [
        {
            "id": u.id,
            "name": u.full_name,
            "email": None,
            "mobile_number": u.mobile_number,
            "role": u.role.value if hasattr(u.role, "value") else u.role,
            "is_active": u.is_active,
            "created_at": u.created_at.isoformat() if u.created_at else None,
        }
        for u in result.scalars().all()
    ]


@router.get("/me", response_model=UserSchema)
async def read_users_me(current_user: User = Depends(get_current_user)):
    """
    Get current user profile
    """
    return current_user


@router.post("/me/promote-to-admin")
async def promote_current_user_to_admin(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Promote the current user to admin. This is allowed if:
    1. No admins exist yet (bootstrap mode), OR
    2. The current user is already an admin
    
    This prevents a non-admin user from promoting themselves unless they're the first admin.
    """
    if getattr(current_user, "is_virtual_admin", False):
        # admin_users / master admins are already admins and have no users row.
        return {"message": "Already an admin", "user": current_user}

    # Admins in the dedicated admin_users table count too. Without this check,
    # any student could promote themselves while users-table admins were zero.
    dashboard_admin = await db.execute(select(AdminUser.id).limit(1))
    if dashboard_admin.first() is not None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="An admin already exists. Only admins can promote other users.",
        )

    # Check if any admins already exist
    admin_check = await db.execute(
        select(User).where(
            (User.role == UserRoleEnum.admin) | (User.is_admin == True)
        ).limit(1)
    )
    existing_admin = admin_check.scalars().first()
    
    # Only allow promotion if no admins exist (bootstrap) or user is already admin
    if existing_admin and existing_admin.id != current_user.id:
        # An admin already exists and it's not the current user
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="An admin already exists. Only admins can promote other users.",
        )
    
    # Promote to admin
    current_user.role = UserRoleEnum.admin
    current_user.is_admin = True
    db.add(current_user)
    await db.commit()
    await db.refresh(current_user)
    
    return {
        "message": "User promoted to admin",
        "user": current_user,
    }


def ensure_admin_user(current_user: User):
    if current_user.role != UserRoleEnum.admin and not current_user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges required"
        )
