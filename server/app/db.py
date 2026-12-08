import asyncio
import logging
import time
from importlib import resources

import asyncpg

log = logging.getLogger("retro.db")

# Arbitrary constant; every server process serializes schema application on it (EDGE F5).
SCHEMA_LOCK_KEY = 7_311_420_001


async def wait_for_db(url: str, max_wait: float = 60.0) -> None:
    """Block until Postgres accepts connections (EDGE F5: cold start on an empty volume)."""
    deadline = time.monotonic() + max_wait
    delay = 0.25
    while True:
        try:
            conn = await asyncpg.connect(url)
            await conn.close()
            return
        except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError) as exc:
            if time.monotonic() > deadline:
                raise
            log.info("waiting for database: %s", exc)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 2.0)


async def create_pool(url: str) -> asyncpg.Pool:
    pool = await asyncpg.create_pool(url, min_size=2, max_size=20)
    assert pool is not None
    return pool


async def apply_schema(pool: asyncpg.Pool) -> None:
    sql = resources.files("app").joinpath("schema.sql").read_text(encoding="utf-8")
    async with pool.acquire() as conn:
        # Session-level advisory lock: two processes starting at once can't race CREATE ... IF NOT EXISTS.
        await conn.execute("SELECT pg_advisory_lock($1)", SCHEMA_LOCK_KEY)
        try:
            await conn.execute(sql)
        finally:
            await conn.execute("SELECT pg_advisory_unlock($1)", SCHEMA_LOCK_KEY)
