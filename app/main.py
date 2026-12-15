from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from app.core.config import settings
from app.core.exceptions import APIException, api_exception_handler, general_exception_handler
from app.db.session import engine
import time
import logging
import datetime

logger = logging.getLogger(__name__)
APP_START_TIME = time.time()

def create_app() -> FastAPI:
    # Build the OpenAPI servers list so Swagger UI calls the correct host.
    # When BACKEND_URL is set (production), Swagger will send requests there.
    # When it is empty (local dev), we use relative paths (default behaviour).
    servers = None
    if settings.BACKEND_URL:
        servers = [
            {"url": settings.BACKEND_URL, "description": "Production"},
            {"url": "http://localhost:8000", "description": "Local dev"},
        ]

    app = FastAPI(
        title=settings.PROJECT_NAME,
        version=settings.VERSION,
        openapi_url=f"{settings.API_V1_STR}/openapi.json",
        servers=servers,
    )

    # CORS: only the admin dashboard (and local dev) may call the API from a browser.
    # Configure with the CORS_ORIGINS env var (comma-separated). The mobile app is
    # a native client, so CORS does not apply to it.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Compress larger JSON responses so less data travels from Render to Cloudflare.
    from fastapi.middleware.gzip import GZipMiddleware
    app.add_middleware(GZipMiddleware, minimum_size=1024)

    # ── Timing + Structured Logging Middleware ──────────────────────────────
    @app.middleware("http")
    async def timing_middleware(request: Request, call_next):
        start = time.perf_counter()
        response = await call_next(request)
        duration_ms = round((time.perf_counter() - start) * 1000, 2)
        size = response.headers.get("content-length", "?")
        logger.info(
            f"[API] {request.method} {request.url.path} "
            f"| status={response.status_code} "
            f"| duration={duration_ms}ms "
            f"| size={size}B "
            f"| params={dict(request.query_params)}"
        )
        response.headers["X-Process-Time"] = str(duration_ms)
        return response

    from fastapi.exceptions import RequestValidationError
    from fastapi.responses import JSONResponse
    import logging
    
    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        logging.error(f"Validation Error: {exc.errors()} \nBody: {exc.body}")
        return JSONResponse(
            status_code=422,
            content={"detail": exc.errors(), "body": exc.body},
        )
        
    # Exception Handlers
    app.add_exception_handler(APIException, api_exception_handler)
    app.add_exception_handler(Exception, general_exception_handler)

    # Add Routers
    from app.api.v1.endpoints import documents, auth, schools, users, semesters, subjects, ai, notifications, feedback, public, admin_ops, banners, pyq_insights, content_requests, video_suggestions, app_version, exam_timetables
    app.include_router(auth.router, prefix=settings.API_V1_STR + "/auth", tags=["auth"])
    app.include_router(users.router, prefix=settings.API_V1_STR + "/users", tags=["users"])
    app.include_router(schools.router, prefix=settings.API_V1_STR + "/schools", tags=["schools"])
    app.include_router(semesters.router, prefix=settings.API_V1_STR + "/semesters", tags=["semesters"])
    app.include_router(subjects.router, prefix=settings.API_V1_STR + "/subjects", tags=["subjects"])
    app.include_router(documents.router, prefix=settings.API_V1_STR + "/documents", tags=["documents"])
    app.include_router(notifications.router, prefix=settings.API_V1_STR + "/notifications", tags=["notifications"])
    app.include_router(feedback.router, prefix=settings.API_V1_STR + "/feedback", tags=["feedback"])
    app.include_router(admin_ops.router, prefix=settings.API_V1_STR, tags=["admin"])
    app.include_router(ai.router, prefix=settings.API_V1_STR + "/ai", tags=["ai"])
    app.include_router(banners.router, prefix=settings.API_V1_STR + "/banners", tags=["banners"])
    app.include_router(pyq_insights.router, prefix=settings.API_V1_STR + "/pyq-insights", tags=["pyq-insights"])
    app.include_router(content_requests.router, prefix=settings.API_V1_STR + "/content-requests", tags=["content-requests"])
    app.include_router(video_suggestions.router, prefix=settings.API_V1_STR + "/video-suggestions", tags=["video-suggestions"])
    app.include_router(exam_timetables.router, prefix=settings.API_V1_STR + "/exam-timetables", tags=["exam-timetables"])
    # Public CDN-cacheable read-only academic APIs (no JWT required)
    app.include_router(public.router, prefix=settings.API_V1_STR + "/public", tags=["public"])
    app.include_router(app_version.router, prefix=settings.API_V1_STR + "/public", tags=["public"])

    # HEAD is allowed so uptime monitors that send HEAD requests see "up" (not 405).
    @app.api_route("/", methods=["GET", "HEAD"])
    async def root():
        return {"message": "Welcome to ExamBuddy API"}

    @app.api_route("/api/health", methods=["GET", "HEAD"])
    async def api_health():
        """
        Lightweight health-check endpoint for Render/UptimeRobot monitoring.
        Returns immediately without calling external services (Supabase, Cloudinary, Gemini).
        """
        return {"status": "online"}

    @app.api_route("/health", methods=["GET", "HEAD"])
    async def health_check():
        """Lightweight health endpoint — used by mobile app to wake Render and check server status."""
        return {"status": "ok"}

    return app

app = create_app()
