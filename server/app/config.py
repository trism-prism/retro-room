import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str
    allowed_origins: frozenset[str]
    session_days: int = 30
    cookie_secure: bool = False


def load_settings() -> Settings:
    origins = os.environ.get("ALLOWED_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
    return Settings(
        database_url=os.environ.get("DATABASE_URL", "postgresql://retro:retro@127.0.0.1:5433/retro"),
        allowed_origins=frozenset(o.strip() for o in origins.split(",") if o.strip()),
        cookie_secure=os.environ.get("COOKIE_SECURE", "0") == "1",
    )
