"""Server configuration, read from environment variables (and .env)."""
import os
from dataclasses import dataclass, field


def _flag(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    database_path: str = "data/app.db"       # SQLite file; on a host, put it on a persistent volume
    cookie_secure: bool = False              # set COOKIE_SECURE=1 behind HTTPS (always, in production)
    history_turns: int = 10                  # past exchanges reloaded into the model's context
    session_days: int = 7
    allowed_origins: tuple[str, ...] = ()    # extra allowed Origins (dev: http://localhost:5173)
    retrieval_k: int = 5                     # passages per document search
    min_score: float = 0.5                   # minimum Atlas cosine score
    chat_limit_per_hour: int = 30            # messages per user per hour (everyone spends the server's key)
    # The server's own Gemini key (GEMINI_API_KEY or GOOGLE_API_KEY). repr=False keeps it out of logs.
    gemini_api_key: str | None = field(default=None, repr=False)
    # Database tool (users' own Postgres/Redshift connections)
    secret_key: str | None = field(default=None, repr=False)   # SECRET_KEY: encrypts saved DB passwords
    # First start on a new machine: the initial account (see server/bootstrap.py). Only used while there are no users.
    admin_email: str | None = None
    admin_password: str | None = field(default=None, repr=False)
    db_allowed_hosts: tuple[str, ...] = ()   # DB_ALLOWED_HOSTS: names/IPs/CIDRs allowed even if private
    sql_max_rows: int = 200                  # rows returned to the model per query
    sql_timeout_seconds: int = 30            # statement_timeout for every query
    approval_timeout_seconds: int = 120      # how long a write waits for the user's click
    max_connections_per_user: int = 5
    # File uploads (ingested into the Atlas vector DB)
    max_upload_mb: int = 10
    max_files_per_user: int = 20
    max_chunks_per_user: int = 3000          # passages stored per user (Atlas free tier is only 512 MB)
    uploads_per_hour: int = 20
    max_pdf_pages: int = 300
    upload_queue_max: int = 5                # files waiting to be processed; more gets "server busy"


def load_settings(env=os.environ) -> Settings:
    return Settings(
        database_path=env.get("DATABASE_PATH", "data/app.db"),
        cookie_secure=_flag(env.get("COOKIE_SECURE")),
        history_turns=int(env.get("HISTORY_TURNS", "10")),
        session_days=int(env.get("SESSION_DAYS", "7")),
        allowed_origins=tuple(o.strip() for o in env.get("ALLOWED_ORIGINS", "").split(",") if o.strip()),
        retrieval_k=int(env.get("RETRIEVAL_K", "5")),
        min_score=float(env.get("MIN_SCORE", "0.5")),
        chat_limit_per_hour=int(env.get("CHAT_LIMIT_PER_HOUR", "30")),
        gemini_api_key=(env.get("GEMINI_API_KEY") or env.get("GOOGLE_API_KEY") or "").strip() or None,
        secret_key=(env.get("SECRET_KEY") or "").strip() or None,
        admin_email=(env.get("ADMIN_EMAIL") or "").strip() or None,
        admin_password=env.get("ADMIN_PASSWORD") or None,          # not stripped: spaces may be part of a password
        db_allowed_hosts=tuple(h.strip() for h in env.get("DB_ALLOWED_HOSTS", "").split(",") if h.strip()),
        sql_max_rows=int(env.get("SQL_MAX_ROWS", "200")),
        sql_timeout_seconds=int(env.get("SQL_TIMEOUT_SECONDS", "30")),
        approval_timeout_seconds=int(env.get("APPROVAL_TIMEOUT_SECONDS", "120")),
        max_connections_per_user=int(env.get("MAX_CONNECTIONS_PER_USER", "5")),
        max_upload_mb=int(env.get("MAX_UPLOAD_MB", "10")),
        max_files_per_user=int(env.get("MAX_FILES_PER_USER", "20")),
        max_chunks_per_user=int(env.get("MAX_CHUNKS_PER_USER", "3000")),
        uploads_per_hour=int(env.get("UPLOADS_PER_HOUR", "20")),
        max_pdf_pages=int(env.get("MAX_PDF_PAGES", "300")),
        upload_queue_max=int(env.get("UPLOAD_QUEUE_MAX", "5")),
    )
