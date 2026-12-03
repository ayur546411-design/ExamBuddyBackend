from fastapi import Request
from fastapi.responses import JSONResponse
import logging

from app.core.config import settings

logger = logging.getLogger(__name__)

class APIException(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail


def _cors_headers(request: Request) -> dict:
    """
    Error responses raised from exception handlers can bypass CORSMiddleware,
    so add CORS headers here, but only for origins on the allow-list.
    """
    origin = (request.headers.get("origin") or "").rstrip("/")
    if origin and origin in settings.cors_origins_list:
        return {
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Credentials": "true",
            "Vary": "Origin",
        }
    return {}


async def api_exception_handler(request: Request, exc: APIException):
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
        headers=_cors_headers(request),
    )

async def general_exception_handler(request: Request, exc: Exception):
    logger.error(f"Unexpected Error: {exc}", exc_info=True)
    # Don't leak internal error text (DB hosts, SQL, file paths) in production.
    detail = "Internal server error." if settings.is_production else str(exc)
    return JSONResponse(
        status_code=500,
        content={"detail": detail},
        headers=_cors_headers(request),
    )
