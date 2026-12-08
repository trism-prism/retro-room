import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import asyncpg
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import auth, retros, templates
from .config import Settings, load_settings
from .db import apply_schema, create_pool, wait_for_db
from .realtime import endpoint
from .realtime.rooms import Hub

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await wait_for_db(settings.database_url)  # EDGE F5
        pool = await create_pool(settings.database_url)
        await apply_schema(pool)
        app.state.settings = settings
        app.state.pool = pool
        app.state.hub = Hub(pool, poll=settings.fanout_poll_seconds)
        app.state.hub.start(settings.database_url)
        try:
            yield
        finally:
            await app.state.hub.shutdown()
            await pool.close()

    app = FastAPI(title="retro-room", lifespan=lifespan)
    app.include_router(auth.router)
    app.include_router(retros.router)
    app.include_router(templates.router)
    app.include_router(endpoint.router)

    # EDGE F2: constraint errors the handlers didn't anticipate become readable 4xx, never a raw 500.
    @app.exception_handler(asyncpg.IntegrityConstraintViolationError)
    async def _integrity(_: Request, exc: asyncpg.IntegrityConstraintViolationError) -> JSONResponse:
        if isinstance(exc, asyncpg.UniqueViolationError):
            return JSONResponse({"detail": "That already exists"}, status_code=409)
        if isinstance(exc, asyncpg.ForeignKeyViolationError):
            return JSONResponse({"detail": "Referenced item not found"}, status_code=404)
        return JSONResponse({"detail": "Value out of range"}, status_code=422)

    @app.get("/api/health")
    async def health() -> dict:
        return {"ok": True}

    return app


app = create_app()
