"""
Set (or reset) a dashboard admin's password, stored as a bcrypt hash.

Usage:
    cd Backend
    python set_admin_password.py AYU07

Uses DATABASE_URL from .env. Run it for every admin whose password was
ever committed to git (AYU07, AY07FU), since those are public.
"""
import asyncio
import getpass
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings
from app.utils.security import get_password_hash


async def main(user_id: str) -> None:
    password = getpass.getpass(f"New password for {user_id} (min 10 chars): ")
    if len(password) < 10 or password != getpass.getpass("Repeat: "):
        sys.exit("Passwords too short or don't match. Nothing changed.")

    engine = create_async_engine(settings.DATABASE_URL)
    async with engine.begin() as conn:
        result = await conn.execute(
            text("UPDATE admin_users SET password = :pwd WHERE UPPER(user_id) = :uid"),
            {"pwd": get_password_hash(password), "uid": user_id.upper()},
        )
    await engine.dispose()
    if result.rowcount:
        print(f"Password updated for {user_id.upper()}.")
    else:
        print(f"No admin_users row with user_id {user_id.upper()}. Nothing changed.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: python set_admin_password.py <ADMIN_USER_ID>")
    asyncio.run(main(sys.argv[1]))
