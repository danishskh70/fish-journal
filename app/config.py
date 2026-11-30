import os

from dotenv import load_dotenv

load_dotenv()


def _flag(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


class Settings:
    database_url: str = os.getenv("DATABASE_URL", "sqlite:///./fish_journal.db")
    cors_origins: list[str] = [o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()]
    # Auth is ON unless AUTH_DISABLED=true (local development only).
    auth_disabled: bool = _flag("AUTH_DISABLED")
    jwt_secret: str = os.getenv("JWT_SECRET", "")
    access_token_minutes: int = int(os.getenv("ACCESS_TOKEN_MINUTES", "15"))
    # Sliding window: every refresh issues a new token, so using the app at least once a
    # year keeps the owner logged in permanently.
    refresh_token_days: int = int(os.getenv("REFRESH_TOKEN_DAYS", "365"))
    # A refresh token used twice within this many seconds is treated as a network retry,
    # not as theft (mobile networks drop responses).
    refresh_reuse_grace_seconds: int = int(os.getenv("REFRESH_REUSE_GRACE_SECONDS", "60"))
    login_max_attempts: int = int(os.getenv("LOGIN_MAX_ATTEMPTS", "5"))
    login_lock_minutes: int = int(os.getenv("LOGIN_LOCK_MINUTES", "15"))
    enable_docs: bool = _flag("ENABLE_DOCS")

    # Shop's local time zone: decides what "today" means.
    business_tz: str = os.getenv("BUSINESS_TZ", "Asia/Kolkata")
    # Idempotency keys are kept this long, then purged.
    idempotency_ttl_days: int = int(os.getenv("IDEMPOTENCY_TTL_DAYS", "30"))
    # Reopening a closed journal needs a reason (decision: closed-journal edits carry a reason).
    require_reopen_reason: bool = _flag("REQUIRE_REOPEN_REASON", True)
    # Advance payments (paying a supplier/hotel more than outstanding). Off = rejected.
    allow_advance_payments: bool = _flag("ALLOW_ADVANCE_PAYMENTS", False)

    # In-app update notice for the APK (served by GET /api/v1/app-update, no login needed).
    latest_app_version: str = os.getenv("LATEST_APP_VERSION", "")
    min_app_version: str = os.getenv("MIN_APP_VERSION", "")
    app_download_url: str = os.getenv("APP_DOWNLOAD_URL", "")
    app_release_notes: str = os.getenv("APP_RELEASE_NOTES", "")

    log_level: str = os.getenv("LOG_LEVEL", "INFO").upper()


settings = Settings()


def validate_settings():
    """Refuse to start an unprotected or weakly protected server by accident."""
    from zoneinfo import ZoneInfo

    try:
        ZoneInfo(settings.business_tz)
    except Exception as exc:  # pragma: no cover - misconfiguration
        raise RuntimeError(f"BUSINESS_TZ '{settings.business_tz}' is not a valid time zone") from exc
    if settings.auth_disabled:
        return
    if len(settings.jwt_secret) < 32:
        raise RuntimeError(
            "JWT_SECRET must be set to a random string of at least 32 characters "
            "(or set AUTH_DISABLED=true for local development only)."
        )
