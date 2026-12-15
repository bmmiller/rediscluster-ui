"""Runtime configuration, read from environment variables."""
import os
import secrets
import logging

log = logging.getLogger("rcm.config")


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


class Settings:
    # Database: any SQLAlchemy URL.
    #   SQLite:     sqlite:////data/rcm.db
    #   PostgreSQL: postgresql+psycopg://user:pass@host:5432/dbname
    # If DATABASE_URL is unset, DB_BACKEND (sqlite|postgres) + parts are used.
    DB_BACKEND: str = os.getenv("DB_BACKEND", "sqlite").lower()
    DATABASE_URL: str = os.getenv("DATABASE_URL", "")
    SQLITE_PATH: str = os.getenv("SQLITE_PATH", "./data/rcm.db")
    POSTGRES_HOST: str = os.getenv("POSTGRES_HOST", "db")
    POSTGRES_PORT: str = os.getenv("POSTGRES_PORT", "5432")
    POSTGRES_DB: str = os.getenv("POSTGRES_DB", "rcm")
    POSTGRES_USER: str = os.getenv("POSTGRES_USER", "rcm")
    POSTGRES_PASSWORD: str = os.getenv("POSTGRES_PASSWORD", "")

    # Signs session tokens. MUST be set (and kept stable) in production.
    SECRET_KEY: str = os.getenv("SECRET_KEY", "")
    # Encrypts stored Redis passwords / TLS keys at rest (Fernet). Defaults to a
    # key derived from SECRET_KEY, but a separate key is recommended.
    ENCRYPTION_KEY: str = os.getenv("ENCRYPTION_KEY", "")

    SESSION_HOURS: int = int(os.getenv("SESSION_HOURS", "12"))
    COOKIE_SECURE: bool = _bool("COOKIE_SECURE", False)

    # First-run admin account (only created when the users table is empty).
    ADMIN_USERNAME: str = os.getenv("ADMIN_USERNAME", "admin")
    ADMIN_PASSWORD: str = os.getenv("ADMIN_PASSWORD", "")
    # Recovery: on startup, set ADMIN_USERNAME's password to ADMIN_PASSWORD (creating or
    # re-enabling that admin) even though users exist. Remove it again afterwards.
    ADMIN_PASSWORD_RESET: bool = _bool("ADMIN_PASSWORD_RESET", False)

    POLL_INTERVAL: float = float(os.getenv("POLL_INTERVAL", "2"))
    HISTORY_POINTS: int = int(os.getenv("HISTORY_POINTS", "300"))
    REDIS_TIMEOUT: float = float(os.getenv("REDIS_TIMEOUT", "3"))
    MIN_PASSWORD_LENGTH: int = int(os.getenv("MIN_PASSWORD_LENGTH", "12"))
    # CLI console: "operator" (default), "admin", or "off". Destructive commands always need admin.
    CONSOLE_ROLE: str = os.getenv("CONSOLE_ROLE", "operator").strip().lower()
    # Changing node configuration (CONFIG SET / REWRITE): "admin" (default), "operator", or "off".
    CONFIG_EDIT_ROLE: str = os.getenv("CONFIG_EDIT_ROLE", "admin").strip().lower()
    # Data explorer (reads key values): "viewer" (default), "operator", "admin", or "off".
    EXPLORER_ROLE: str = os.getenv("EXPLORER_ROLE", "viewer").strip().lower()

    def database_url(self) -> str:
        if self.DATABASE_URL:
            return self.DATABASE_URL
        if self.DB_BACKEND in ("postgres", "postgresql", "pg"):
            from urllib.parse import quote_plus

            return (
                f"postgresql+psycopg://{quote_plus(self.POSTGRES_USER)}:"
                f"{quote_plus(self.POSTGRES_PASSWORD)}@{self.POSTGRES_HOST}:"
                f"{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
            )
        path = os.path.abspath(self.SQLITE_PATH)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        return f"sqlite:///{path}"


settings = Settings()

if settings.SECRET_KEY and len(settings.SECRET_KEY) < 32:
    log.warning("SECRET_KEY is shorter than 32 characters; use a long random value "
                "(python -c \"import secrets; print(secrets.token_urlsafe(48))\").")

if not settings.SECRET_KEY:
    settings.SECRET_KEY = secrets.token_urlsafe(48)
    log.warning(
        "SECRET_KEY is not set: generated a random one. Sessions will not survive "
        "a restart and stored Redis passwords cannot be decrypted after restart "
        "unless ENCRYPTION_KEY is set."
    )
