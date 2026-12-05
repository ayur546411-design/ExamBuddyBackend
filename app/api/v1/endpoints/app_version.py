"""Latest app version, so the student app can offer a Play Store update.

GET /public/app-version needs no login and reads only settings, so it answers
instantly and Cloudflare can cache it for a few minutes.
"""
from fastapi import APIRouter, Query, Response

from app.core.config import settings

router = APIRouter()

# Short cache: a new release should reach phones within ~10 minutes.
_CACHE = "public, max-age=300, s-maxage=600, stale-while-revalidate=3600"


@router.get("/app-version")
async def app_version(response: Response, platform: str = Query("android", pattern="^(android|ios)$")):
    response.headers["Cache-Control"] = _CACHE
    latest = settings.ANDROID_LATEST_VERSION_CODE
    minimum = min(settings.ANDROID_MIN_VERSION_CODE, latest)
    return {
        "platform": platform,
        "latest_version_code": latest,
        "latest_version_name": settings.ANDROID_LATEST_VERSION_NAME,
        "min_version_code": minimum,
        "message": settings.ANDROID_UPDATE_MESSAGE
        or "A new version of ExamBuddy is available with improvements and fixes.",
    }
