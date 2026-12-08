"""`python -m app.migrate`: apply the schema once, before any new worker starts (Fly's release_command).

Workers also apply it on startup (idempotent, under an advisory lock, EDGE F5). Running it first matters when
the schema changes: a worker still running the old code has cached statement plans that a migration under its
feet invalidates (asyncpg raises InvalidCachedStatementError), so a deploy migrates, then replaces workers.
"""

import asyncio

from .config import load_settings
from .db import apply_schema, create_pool, wait_for_db


async def main() -> None:
    settings = load_settings()
    await wait_for_db(settings.database_url)
    pool = await create_pool(settings.database_url)
    try:
        await apply_schema(pool)
    finally:
        await pool.close()
    print("schema applied")


if __name__ == "__main__":
    asyncio.run(main())
