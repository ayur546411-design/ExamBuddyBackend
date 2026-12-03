"""
Seed script: Creates the admin_users table and inserts admin users you type in.
Passwords are hashed with bcrypt; nothing secret is kept in this file.

Usage:
    cd Backend
    python seed_admin_users.py
"""
import asyncio
import sys
import os

# Ensure the Backend root is on sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession

from app.core.config import settings
from app.db.base import Base
from app.models.admin_user import AdminUser
from app.utils.security import get_password_hash


def _prompt_admins():
    """Asks for admin accounts interactively; passwords are never stored in code."""
    import getpass
    admins = []
    while True:
        user_id = input("Admin user ID (blank to finish): ").strip().upper()
        if not user_id:
            break
        password = getpass.getpass(f"Password for {user_id} (min 10 chars): ")
        if len(password) < 10:
            print("Too short, skipped.")
            continue
        full_name = input("Full name (optional): ").strip() or f"Admin {user_id}"
        admins.append({"user_id": user_id, "password": password, "full_name": full_name})
    return admins


async def seed():
    engine = create_async_engine(settings.DATABASE_URL, echo=True)

    # 1. Create the admin_users table if it doesn't exist
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(text('CREATE OR REPLACE VIEW "adminUser" AS SELECT * FROM admin_users'))
    print("\n✅ Table 'admin_users' and view 'adminUser' ensured in database.\n")

    # 2. Insert example admin users
    async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with async_session() as session:
        for admin in _prompt_admins():
            result = await session.execute(
                text("SELECT id FROM admin_users WHERE UPPER(user_id) = :uid"),
                {"uid": admin["user_id"].upper()}
            )
            existing = result.scalars().first()

            if existing:
                print(f"⏭️  Admin '{admin['user_id']}' already exists, skipping.")
                continue

            new_admin = AdminUser(
                user_id=admin["user_id"],
                password=get_password_hash(admin["password"]),
                full_name=admin["full_name"],
                is_active=True,
            )
            session.add(new_admin)
            await session.commit()
            print(f"✅  Created admin: user_id='{admin['user_id']}' (password stored as bcrypt hash)")

    await engine.dispose()
    print("\n🎉 Seeding complete!")


if __name__ == "__main__":
    asyncio.run(seed())
