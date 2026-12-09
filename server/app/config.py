import os
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# libpq options that asyncpg doesn't implement. asyncpg sends unknown query parameters to Postgres as settings,
# so Neon's default connection string (`...&channel_binding=require`) would fail every connect at startup.
_LIBPQ_ONLY = {"channel_binding"}


def asyncpg_url(url: str) -> str:
    """A libpq connection URL with the options asyncpg can't take removed (sslmode and the rest are kept)."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in _LIBPQ_ONLY]
    return urlunsplit(parts._replace(query=urlencode(query)))


@dataclass(frozen=True)
class Settings:
    database_url: str
    allowed_origins: frozenset[str]
    session_days: int = 30
    cookie_secure: bool = False
    fanout_poll_seconds: float = 2.0  # safety poll of the op log if a NOTIFY is missed (EDGE M3)
    static_dir: str | None = None  # the built SPA, served on the same origin in production
    auth_rate_per_minute: int = 0  # signup/login attempts per IP per worker; 0 = off (tests)
    demo_enabled: bool = True  # "Try the demo" sandboxes (app/demo.py)
    demo_rate_per_minute: int = 0  # new sandboxes per IP per worker; 0 = off (tests)
    demo_max_sandboxes: int = 500  # live guest accounts at once; past this, POST /api/demo returns 503
    demo_ttl_hours: float = 24.0
    demo_bot_delay: float = 3.0  # seconds between simulated teammate actions
    demo_cleanup_seconds: float = 600.0


def load_settings() -> Settings:
    origins = os.environ.get("ALLOWED_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
    return Settings(
        database_url=asyncpg_url(os.environ.get("DATABASE_URL", "postgresql://retro:retro@127.0.0.1:5433/retro")),
        allowed_origins=frozenset(o.strip() for o in origins.split(",") if o.strip()),
        cookie_secure=os.environ.get("COOKIE_SECURE", "0") == "1",
        fanout_poll_seconds=float(os.environ.get("FANOUT_POLL_SECONDS", "2.0")),
        static_dir=os.environ.get("STATIC_DIR") or None,
        auth_rate_per_minute=int(os.environ.get("AUTH_RATE_PER_MINUTE", "20")),
        demo_enabled=os.environ.get("DEMO_ENABLED", "1") == "1",
        demo_rate_per_minute=int(os.environ.get("DEMO_RATE_PER_MINUTE", "3")),
        demo_max_sandboxes=int(os.environ.get("DEMO_MAX_SANDBOXES", "500")),
        demo_ttl_hours=float(os.environ.get("DEMO_TTL_HOURS", "24")),
    )
