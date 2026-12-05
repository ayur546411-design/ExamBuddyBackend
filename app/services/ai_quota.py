"""
Daily Ask AI allowance per student, counted on the server so reinstalling or clearing the app
can't reset it.

Two buckets per user per day (India time, resets at midnight IST):
  - "chat":  questions typed into Ask AI          (AI_FREE_QUESTIONS_PER_DAY, default 5)
  - "study": flashcards / quiz the app generates  (AI_STUDY_REQUESTS_PER_DAY, default 30)
Admins are not limited.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
LIMITS = {
    "chat": int(os.getenv("AI_FREE_QUESTIONS_PER_DAY", "5")),
    "study": int(os.getenv("AI_STUDY_REQUESTS_PER_DAY", "30")),
}
# Extra Ask AI questions a student can earn per day by watching a rewarded ad.
MAX_REWARDS_PER_DAY = int(os.getenv("AI_REWARDED_QUESTIONS_PER_DAY", "2"))
BONUS_KIND = "chat_bonus"

CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS ai_usage (
    user_id VARCHAR NOT NULL,
    day VARCHAR(10) NOT NULL,
    kind VARCHAR(16) NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, day, kind)
)
"""

REWARDS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS ai_rewards (
    transaction_id VARCHAR PRIMARY KEY,
    user_id VARCHAR NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
)
"""

_table_ready = False


async def ensure_table(db: AsyncSession) -> None:
    global _table_ready
    if _table_ready:
        return
    try:
        await db.execute(text(CREATE_TABLE_SQL))
        await db.execute(text(REWARDS_TABLE_SQL))
        await db.commit()
    except Exception as exc:  # the migration may already own it
        await db.rollback()
        logger.warning(f"[AI quota] ensure table skipped: {exc}")
    _table_ready = True


def today(now: Optional[datetime] = None) -> str:
    return (now or datetime.now(timezone.utc)).astimezone(IST).strftime("%Y-%m-%d")


def resets_at(now: Optional[datetime] = None) -> str:
    local = (now or datetime.now(timezone.utc)).astimezone(IST)
    midnight = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.isoformat()


async def used(db: AsyncSession, user_id: str, kind: str, day: Optional[str] = None) -> int:
    await ensure_table(db)
    row = (await db.execute(
        text("SELECT count FROM ai_usage WHERE user_id = :u AND day = :d AND kind = :k"),
        {"u": user_id, "d": day or today(), "k": kind},
    )).first()
    return int(row[0]) if row else 0


async def bonus(db: AsyncSession, user_id: str, kind: str, day: Optional[str] = None) -> int:
    """Extra requests earned today (rewarded ads). Only Ask AI chat has a bonus."""
    if kind != "chat":
        return 0
    return await used(db, user_id, BONUS_KIND, day)


async def limit_for(db: AsyncSession, user_id: str, kind: str) -> int:
    return LIMITS[kind] + await bonus(db, user_id, kind)


async def grant_bonus(db: AsyncSession, user_id: str) -> Optional[int]:
    """Add one earned Ask AI question for today. Returns the new bonus count, or None at the daily cap."""
    await ensure_table(db)
    row = (await db.execute(
        text(
            "INSERT INTO ai_usage (user_id, day, kind, count) VALUES (:u, :d, :k, 1) "
            "ON CONFLICT (user_id, day, kind) DO UPDATE SET count = ai_usage.count + 1 "
            "WHERE ai_usage.count < :cap "
            "RETURNING count"
        ),
        {"u": user_id, "d": today(), "k": BONUS_KIND, "cap": MAX_REWARDS_PER_DAY},
    )).first()
    await db.commit()
    return int(row[0]) if row else None


async def claim_transaction(db: AsyncSession, transaction_id: str, user_id: str) -> bool:
    """Record an AdMob reward transaction. False if it was already counted (AdMob may retry)."""
    await ensure_table(db)
    row = (await db.execute(
        text(
            "INSERT INTO ai_rewards (transaction_id, user_id) VALUES (:t, :u) "
            "ON CONFLICT (transaction_id) DO NOTHING RETURNING transaction_id"
        ),
        {"t": transaction_id, "u": user_id},
    )).first()
    await db.commit()
    return row is not None


async def take(db: AsyncSession, user_id: str, kind: str) -> Optional[int]:
    """Use one request. Returns how many are left, or None when the day's allowance is used up.

    One atomic statement, so two requests at the same moment can't both take the last one.
    """
    await ensure_table(db)
    limit = await limit_for(db, user_id, kind)
    row = (await db.execute(
        text(
            "INSERT INTO ai_usage (user_id, day, kind, count) VALUES (:u, :d, :k, 1) "
            "ON CONFLICT (user_id, day, kind) DO UPDATE SET count = ai_usage.count + 1 "
            "WHERE ai_usage.count < :limit "
            "RETURNING count"
        ),
        {"u": user_id, "d": today(), "k": kind, "limit": limit},
    )).first()
    await db.commit()
    if row is None:
        return None
    return max(limit - int(row[0]), 0)


async def give_back(db: AsyncSession, user_id: str, kind: str) -> None:
    """Return a request the AI failed to answer, so the student isn't charged for it."""
    await db.execute(
        text("UPDATE ai_usage SET count = count - 1 WHERE user_id = :u AND day = :d AND kind = :k AND count > 0"),
        {"u": user_id, "d": today(), "k": kind},
    )
    await db.commit()
