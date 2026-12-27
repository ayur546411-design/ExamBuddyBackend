from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy import text
from datetime import timedelta
import uuid
import hmac
import logging

from app.db.session import get_db
from app.models.school import School
from app.models.department import Department
from app.models.user import User, UserRoleEnum
from app.models.admin_user import AdminUser
from app.schemas.user import UserCreate, UserLogin, User as UserSchema
from app.schemas.admin_user import AdminUserLogin
from app.schemas.token import Token, RefreshRequest
from app.utils.security import (
    verify_password, get_password_hash, create_access_token,
    create_token_pair, decode_token, REFRESH_TOKEN_TYPE,
)
from app.core.config import settings

logger = logging.getLogger(__name__)
router = APIRouter()


def _check_master_admin(user_id: str, password: str) -> bool:
    """
    Emergency admin login, used only when no DB account matched or the DB is down.
    Credentials come from the MASTER_ADMIN_CREDENTIALS env var as bcrypt hashes,
    never from source code. Disabled when the variable is empty.
    """
    pwd_hash = settings.master_admins.get(user_id)
    if not pwd_hash:
        return False
    try:
        return verify_password(password, pwd_hash)
    except Exception:
        logger.error(f"[Auth] MASTER_ADMIN_CREDENTIALS entry for {user_id} is not a valid bcrypt hash.")
        return False


def _looks_like_bcrypt(value: str) -> bool:
    return value.startswith(("$2a$", "$2b$", "$2y$")) and len(value) == 60


async def _upgrade_admin_password_hash(db: AsyncSession, admin_id: str, plain_password: str) -> None:
    """Replaces a plain-text admin_users password with its bcrypt hash."""
    try:
        await db.execute(
            text("UPDATE admin_users SET password = :pwd WHERE id = :id"),
            {"pwd": get_password_hash(plain_password), "id": admin_id},
        )
        await db.commit()
        logger.info(f"[Auth] Upgraded plain-text password to bcrypt for admin {admin_id}.")
    except Exception as e:
        await db.rollback()
        logger.warning(f"[Auth] Could not upgrade password hash for admin {admin_id}: {e}")

@router.post("/login", response_model=Token)
async def login_user(login_data: UserLogin, db: AsyncSession = Depends(get_db)):
    """
    Authenticate an admin user.
    First checks the dedicated `admin_users` table (by user_id field).
    Falls back to the legacy `users` table if not found.
    """
    user_id_clean = login_data.user_id.strip().upper()
    password_clean = login_data.password.strip()

    if not user_id_clean:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="User ID is required."
        )

    if not password_clean:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Password is required."
        )


    # ── Step 1: Check admin_users / adminUser table ──────────────────────────
    admin_record = None

    try:
        # Try ORM query
        try:
            admin_query = select(AdminUser).where(AdminUser.user_id == user_id_clean)
            admin_result = await db.execute(admin_query)
            admin_obj = admin_result.scalars().first()
            if admin_obj:
                admin_record = {
                    "id": str(admin_obj.id),
                    "is_active": admin_obj.is_active,
                    "password": getattr(admin_obj, "password", "") or getattr(admin_obj, "hashed_password", "")
                }
        except Exception as orm_err:
            logger.warning(f"AdminUser ORM query failed: {orm_err}")
            # A failed statement aborts the Postgres transaction; roll back so
            # the queries below can still run.
            await db.rollback()

        # Fallback to direct SQL query if ORM didn't find or errored
        if not admin_record:
            for tbl_name in ['public.admin_users', 'public."adminUser"', 'public.adminuser']:
                try:
                    raw_res = await db.execute(
                        text(f"SELECT id, is_active, password FROM {tbl_name} WHERE UPPER(user_id) = :uid LIMIT 1"),
                        {"uid": user_id_clean}
                    )
                    row = raw_res.first()
                    if row:
                        admin_record = {
                            "id": str(row[0]),
                            "is_active": bool(row[1]),
                            "password": str(row[2])
                        }
                        break
                except Exception as tbl_err:
                    logger.debug(f"[Auth] Admin lookup in {tbl_name} failed: {tbl_err}")
                    # Same as above: clear the aborted transaction before the next try.
                    await db.rollback()
                    continue

        if admin_record:
            if not admin_record["is_active"]:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Admin account is deactivated."
                )

            db_pwd = admin_record["password"] or ""
            is_valid_pwd = False
            if _looks_like_bcrypt(db_pwd):
                try:
                    is_valid_pwd = verify_password(password_clean, db_pwd)
                except Exception:
                    is_valid_pwd = False
            elif db_pwd and hmac.compare_digest(db_pwd.encode(), password_clean.encode()):
                # Legacy plain-text password row (seeded by migration 011).
                # Accept it once, then replace it with a bcrypt hash so plain
                # text never stays in the database.
                is_valid_pwd = True
                await _upgrade_admin_password_hash(db, admin_record["id"], password_clean)

            if not is_valid_pwd:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid User ID or Password."
                )

            access_token_expires = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
            return {
                "access_token": create_access_token(
                    admin_record["id"], expires_delta=access_token_expires
                ),
                "token_type": "bearer",
            }

        # ── Step 2: Fallback — legacy users table ────────────────────────────────
        # Only existing admins, matched by exact ID, with a bcrypt password.
        # (Previously any user could log in by full name and was auto-promoted
        # to admin, and plain-text passwords were accepted.)
        result = await db.execute(select(User).where(User.id == login_data.user_id.strip()))
        user = result.scalars().first()

        if user and (user.role == UserRoleEnum.admin or user.is_admin):
            if user.is_active is False:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="User account is deactivated."
                )

            is_valid_pwd = False
            try:
                is_valid_pwd = verify_password(password_clean, user.hashed_password)
            except Exception:
                is_valid_pwd = False

            if not is_valid_pwd:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid User ID or Password."
                )

            access_token_expires = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
            return {
                "access_token": create_access_token(
                    user.id, expires_delta=access_token_expires
                ),
                "token_type": "bearer",
            }

    except HTTPException:
        raise
    except Exception as db_err:
        logger.error(f"[Auth] Database query exception during login: {db_err}")
        # If database connection is down/failing, check master credentials
        if _check_master_admin(user_id_clean, password_clean):
            logger.info(f"[Auth] Master admin {user_id_clean} authenticated via master failover.")
            access_token_expires = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
            return {
                "access_token": create_access_token(
                    f"admin-{user_id_clean.lower()}", expires_delta=access_token_expires
                ),
                "token_type": "bearer",
            }
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Database connection failed. Please verify credentials."
        )

    # 4. No matching admin_user or legacy user found
    # Final check: master admin credentials
    if _check_master_admin(user_id_clean, password_clean):
        access_token_expires = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
        return {
            "access_token": create_access_token(
                f"admin-{user_id_clean.lower()}", expires_delta=access_token_expires
            ),
            "token_type": "bearer",
        }

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid User ID or Password. No admin account found."
    )

@router.post("/onboard", response_model=Token, status_code=status.HTTP_201_CREATED)
async def onboard_student(user_in: UserCreate, db: AsyncSession = Depends(get_db)):
    """
    Seamless onboarding: registers the student with just Name, School, and Department,
    and returns an access token immediately.
    """
    if not user_in.full_name or not user_in.school_id or not user_in.department_id:
        raise HTTPException(status_code=400, detail="Name, School, and Department are required.")

    school = await db.get(School, user_in.school_id)
    if school is None or not school.is_active:
        raise HTTPException(status_code=400, detail="Selected school is invalid or inactive.")

    department = await db.get(Department, user_in.department_id)
    if department is None or not department.is_active:
        raise HTTPException(status_code=400, detail="Selected department is invalid or inactive.")

    if department.school_id != user_in.school_id:
        raise HTTPException(status_code=400, detail="Selected department does not belong to the selected school.")

    user_id = str(uuid.uuid4())
    
    # We set a dummy password for the database constraint since they won't use it directly
    # Bcrypt limits passwords to 72 bytes. uuid.uuid4() string is 36 chars.
    # To be perfectly safe across all encoding layers, we truncate to 32 chars.
    dummy_password = str(uuid.uuid4())[:32]
    
    user = User(
        id=user_id,
        full_name=user_in.full_name,
        hashed_password=get_password_hash(dummy_password),
        # Keep the active school/department on the device session only.
        # Do not persist the student's campus selection in the backend user record.
        school_id=None,
        department_id=None,
        # Public endpoint: never take the role from the request, or anyone could sign up as admin.
        role=UserRoleEnum.student,
    )
    
    try:
        db.add(user)
        await db.commit()
        await db.refresh(user)
    except IntegrityError as e:
        await db.rollback()
        logger.error(f"Database integrity error during onboarding: {str(e)}")
        raise HTTPException(status_code=400, detail="Failed to create user account. Please try again.")
    except Exception as e:
        await db.rollback()
        logger.error(f"Unexpected error during onboarding: {str(e)}")
        raise HTTPException(status_code=500, detail="An unexpected error occurred during onboarding.")
    
    # Automatically log them in. The refresh token lets the app renew the
    # 24h access token later without re-onboarding (see /auth/refresh).
    return create_token_pair(user.id)


@router.post("/refresh", response_model=Token)
async def refresh_access_token(body: RefreshRequest, db: AsyncSession = Depends(get_db)):
    """
    Exchange a valid refresh token for a new access token + refresh token.
    The refresh token is rotated on every call.
    """
    invalid = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired refresh token.",
        headers={"WWW-Authenticate": "Bearer"},
    )
    user_id = decode_token(body.refresh_token, REFRESH_TOKEN_TYPE)
    if not user_id:
        raise invalid

    user = await db.get(User, user_id)
    if user is None or user.is_active is False:
        raise invalid

    return create_token_pair(user.id)
