from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Optional
import os

# Calculate the path to the root Backend directory
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ENV_PATH = os.path.join(ROOT_DIR, ".env")

class Settings(BaseSettings):
    PROJECT_NAME: str = "ExamBuddy API"
    VERSION: str = "1.1.0"
    API_V1_STR: str = "/api/v1"

    # Deployed server URL — used by Swagger UI so docs work on production
    # Set this to your Render / Railway / etc. URL in .env, e.g.:
    # BACKEND_URL=https://your-app.onrender.com
    BACKEND_URL: str = ""  # empty = use relative URL (fine for local dev)

    # Supabase / DB
    SUPABASE_URL: str = ""
    SUPABASE_SERVICE_ROLE_KEY: str = ""
    DATABASE_URL: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/postgres"
    # Connection pool per process. Supabase's session pooler allows ~15 clients in total,
    # so raise these only as far as (processes x (size + overflow)) stays under that.
    DB_POOL_SIZE: int = 1
    DB_MAX_OVERFLOW: int = 0
    # Seconds a request waits for a free connection before failing (instead of hanging).
    DB_POOL_TIMEOUT: int = 15
    # Recycle connections so ones dropped by the pooler aren't reused.
    DB_POOL_RECYCLE: int = 300
    SUPABASE_ANON_KEY: str = ""

    # Cloudinary
    CLOUDINARY_CLOUD_NAME: str = ""
    CLOUDINARY_API_KEY: str = ""
    CLOUDINARY_API_SECRET: str = ""

    # Gemini
    GEMINI_API_KEY: str = ""

    # YouTube Data API v3 (video suggestions). Empty = suggest YouTube search links instead.
    YOUTUBE_API_KEY: str = ""

    # AdMob rewarded ad unit whose server-side verification callbacks grant extra Ask AI questions.
    ADMOB_REWARDED_AD_UNIT: str = "ca-app-pub-9841791684654529/3384620235"

    # In-app update prompt. The app compares its own versionCode with these.
    # Raise ANDROID_LATEST_VERSION_CODE after each Play Store release to show
    # "Update available"; raise ANDROID_MIN_VERSION_CODE to require the update.
    ANDROID_LATEST_VERSION_CODE: int = 15
    ANDROID_LATEST_VERSION_NAME: str = "10.3.0"
    ANDROID_MIN_VERSION_CODE: int = 0
    ANDROID_UPDATE_MESSAGE: str = ""

    # Security
    SECRET_KEY: str = "SUPER_SECRET_KEY"
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 1440
    REFRESH_TOKEN_EXPIRE_DAYS: int = 90

    # "production" turns on strict startup checks. Render also sets RENDER=true
    # automatically, which is treated the same way.
    ENVIRONMENT: str = "development"
    RENDER: str = ""

    # Comma-separated list of web origins allowed to call the API from a browser
    # (the admin dashboard). The mobile app is not a browser and is not affected.
    CORS_ORIGINS: str = (
        "https://exambuddyadmin.onrender.com,"
        "https://admin.exambuddy.info,"
        "http://localhost:5173,"
        "http://127.0.0.1:5173"
    )

    # Emergency admin logins used ONLY when the database is unreachable.
    # Format: "USERID:bcrypt_hash,USERID2:bcrypt_hash". Empty = disabled.
    # Generate a hash with: python -c "from passlib.hash import bcrypt; print(bcrypt.hash('your-password'))"
    MASTER_ADMIN_CREDENTIALS: str = ""

    model_config = SettingsConfigDict(env_file=ENV_PATH, env_file_encoding="utf-8", case_sensitive=True, extra="ignore")

    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT.lower() == "production" or self.RENDER.lower() == "true"

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.CORS_ORIGINS.split(",") if o.strip()]

    @property
    def master_admins(self) -> dict[str, str]:
        """Parses MASTER_ADMIN_CREDENTIALS into {USERID: bcrypt_hash}."""
        result: dict[str, str] = {}
        for entry in self.MASTER_ADMIN_CREDENTIALS.split(","):
            if ":" not in entry:
                continue
            user_id, pwd_hash = entry.split(":", 1)
            if user_id.strip() and pwd_hash.strip():
                result[user_id.strip().upper()] = pwd_hash.strip()
        return result


_WEAK_SECRET_MARKERS = ("SUPER_SECRET", "YOUR_", "CHANGE_ME", "CHANGEME", "SECRET_KEY")


def secret_key_problem(key: str) -> Optional[str]:
    """Returns a reason string if SECRET_KEY is unsafe, otherwise None."""
    if len(key) < 32:
        return f"SECRET_KEY is only {len(key)} characters; use at least 32 (64 random hex chars recommended)."
    upper = key.upper()
    if any(marker in upper for marker in _WEAK_SECRET_MARKERS):
        return "SECRET_KEY still looks like a placeholder value."
    return None


settings = Settings()

_problem = secret_key_problem(settings.SECRET_KEY)
if _problem:
    if settings.is_production:
        raise RuntimeError(
            f"Refusing to start in production: {_problem} "
            "Set a strong SECRET_KEY in the Render environment, e.g. the output of "
            "`python -c \"import secrets; print(secrets.token_hex(32))\"`."
        )
    import logging as _logging
    _logging.getLogger(__name__).warning(f"[Security] {_problem} (allowed only because this is not production)")
