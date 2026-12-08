import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import asyncpg
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

from . import auth, demo, retros, templates
from .config import Settings, load_settings
from .db import apply_schema, create_pool, wait_for_db
from .ratelimit import RateLimiter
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
        app.state.demo = demo.Demo(
            pool, app.state.hub, delay=settings.demo_bot_delay, cleanup_every=settings.demo_cleanup_seconds
        )
        app.state.demo.start()
        try:
            yield
        finally:
            await app.state.demo.shutdown()
            await app.state.hub.shutdown()
            await pool.close()

    app = FastAPI(title="retro-room", lifespan=lifespan)
    app.state.auth_limiter = RateLimiter(settings.auth_rate_per_minute) if settings.auth_rate_per_minute else None
    app.state.demo_limiter = RateLimiter(settings.demo_rate_per_minute) if settings.demo_rate_per_minute else None

    @app.middleware("http")
    async def _security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("X-Frame-Options", "DENY")
        return response

    app.include_router(auth.router)
    app.include_router(retros.router)
    app.include_router(templates.router)
    app.include_router(demo.router)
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

    if settings.static_dir:
        _serve_spa(app, Path(settings.static_dir))
    return app


def _serve_spa(app: FastAPI, root: Path) -> None:
    """Production: the built client on the same origin as /api and /ws (no CORS, same cookie). Registered last,
    so every API route wins; unknown paths get index.html and the client router takes over."""
    root = root.resolve()
    index = root / "index.html"

    @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def spa(path: str) -> FileResponse:
        if path.startswith("api/") or path == "ws":
            raise HTTPException(404, "Not found")
        target = (root / path).resolve()
        if path and target.is_file() and target.is_relative_to(root):  # never outside the static dir
            # Vite fingerprints everything under assets/, so it can be cached forever.
            forever = {"Cache-Control": "public, max-age=31536000, immutable"}
            return FileResponse(target, headers=forever if path.startswith("assets/") else None)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})


app = create_app()
