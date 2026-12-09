"""Production pieces: same-origin SPA serving, the auth rate limit, security headers."""

import asyncpg
import httpx
from fastapi import FastAPI

from app.config import asyncpg_url
from app.main import _serve_spa
from app.ratelimit import RateLimiter

from .conftest import TEST_URL
from .helpers import ORIGIN, User


def test_rate_limiter_refills_and_reports_the_wait(monkeypatch):
    now = [100.0]
    monkeypatch.setattr("app.ratelimit.time.monotonic", lambda: now[0])
    rl = RateLimiter(per_minute=3)
    assert [rl.check("1.2.3.4") for _ in range(3)] == [None, None, None]
    wait = rl.check("1.2.3.4")
    assert wait is not None and 0 < wait <= 20
    assert rl.check("5.6.7.8") is None  # per key
    now[0] += 20  # one token back
    assert rl.check("1.2.3.4") is None
    assert rl.check("1.2.3.4") is not None


async def test_spa_fallback_assets_and_no_escape(tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><div id=root>")
    (tmp_path / "assets" / "app-abc123.js").write_text("console.log(1)")
    (tmp_path.parent / "secret.txt").write_text("nope")
    app = FastAPI()

    @app.get("/api/health")
    async def health() -> dict:
        return {"ok": True}

    _serve_spa(app, tmp_path)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.get("/api/health")).json() == {"ok": True}  # API routes still win
        deep = await c.get("/retro/1234")  # client-side route -> index.html
        assert deep.status_code == 200 and "root" in deep.text and deep.headers["cache-control"] == "no-cache"
        asset = await c.get("/assets/app-abc123.js")
        assert asset.text == "console.log(1)" and "immutable" in asset.headers["cache-control"]
        assert (await c.get("/api/nope")).status_code == 404  # unknown API paths are not the SPA
        escape = await c.get("/..%2Fsecret.txt")
        assert "nope" not in escape.text


async def test_auth_rate_limit_and_headers_on_the_live_server(server_a):
    server_a.app.state.auth_limiter = RateLimiter(per_minute=2)
    try:
        async with httpx.AsyncClient(base_url=f"http://{server_a.base}", headers={"Origin": ORIGIN}) as c:
            creds = {"login": "nobody_x", "password": "wrong-password"}
            codes = [(await c.post("/api/auth/login", json=creds)).status_code for _ in range(3)]
            assert codes[:2] == [401, 401] and codes[2] == 429
            limited = await c.post("/api/auth/login", json=creds)
            assert int(limited.headers["retry-after"]) >= 1
            health = await c.get("/api/health")
            assert health.headers["x-content-type-options"] == "nosniff"
            assert health.headers["x-frame-options"] == "DENY"
    finally:
        server_a.app.state.auth_limiter = None
    # Limit off again: signups work (other tests depend on it).
    u = await User(server_a.base, "after_limit").signup()
    await u.aclose()


async def test_a_neon_style_url_connects():
    """Neon's copy-paste URL carries channel_binding=require, which asyncpg would send to Postgres as a setting."""
    raw = TEST_URL + ("&" if "?" in TEST_URL else "?") + "sslmode=prefer&channel_binding=require"
    url = asyncpg_url(raw)
    assert "channel_binding" not in url and "sslmode=prefer" in url
    conn = await asyncpg.connect(url)
    try:
        assert await conn.fetchval("SELECT 1") == 1
    finally:
        await conn.close()
