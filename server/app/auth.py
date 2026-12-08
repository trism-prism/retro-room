"""Accounts and server-side sessions (PRD §4.1.1)."""

import asyncio
import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated
from uuid import UUID

import asyncpg
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, StringConstraints

from .deps import get_pool

COOKIE_NAME = "rr_session"

router = APIRouter(prefix="/api/auth", tags=["auth"])
_hasher = PasswordHasher()
# Verified against when the user doesn't exist, so a bad username costs the same as a bad password.
_DUMMY_HASH = _hasher.hash("not-a-real-password")


@dataclass(frozen=True)
class CurrentUser:
    id: UUID
    username: str
    email: str
    token_hash: bytes
    guest: bool = False  # a demo sandbox visitor (EDGE D1-D6)
    expires_at: datetime | None = None


# --- password hashing: argon2 is CPU-bound, so it runs off the event loop (PRD §4.1.1) ---

async def hash_password(password: str) -> str:
    return await asyncio.to_thread(_hasher.hash, password)


async def verify_password(password_hash: str, password: str) -> bool:
    def _verify() -> bool:
        try:
            return _hasher.verify(password_hash, password)
        except (VerificationError, InvalidHashError):
            return False

    return await asyncio.to_thread(_verify)


def hash_token(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


async def user_from_token(pool: asyncpg.Pool, token: str | None) -> CurrentUser | None:
    if not token or len(token) > 200:
        return None
    th = hash_token(token)
    row = await pool.fetchrow(
        """SELECT u.id, u.username, u.email, u.expires_at FROM sessions s JOIN users u ON u.id = s.user_id
           WHERE s.token_hash = $1 AND s.expires_at > now() AND (u.expires_at IS NULL OR u.expires_at > now())""",
        th,
    )
    if row is None:
        return None
    exp = row["expires_at"]
    return CurrentUser(row["id"], str(row["username"]), str(row["email"]), th, exp is not None, exp)


async def require_user(request: Request, pool: Annotated[asyncpg.Pool, Depends(get_pool)]) -> CurrentUser:
    user = await user_from_token(pool, request.cookies.get(COOKIE_NAME))
    if user is None:
        raise HTTPException(401, "Not logged in")
    return user


UserDep = Annotated[CurrentUser, Depends(require_user)]
PoolDep = Annotated[asyncpg.Pool, Depends(get_pool)]

# --- request bodies (EDGE V1-V3: explicit limits, trimmed strings) ---

Username = Annotated[
    # Pattern runs before to_lower, so it accepts either case; the stored username is always lowercase.
    str,
    StringConstraints(strip_whitespace=True, to_lower=True, min_length=3, max_length=32, pattern=r"^[A-Za-z0-9_]+$"),
]
Email = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=3, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
]
Password = Annotated[str, StringConstraints(min_length=8, max_length=128)]


class SignupIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: Username
    email: Email
    password: Password


class LoginIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    login: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=254)]
    password: Annotated[str, StringConstraints(min_length=1, max_length=128)]


def _user_json(user_id: UUID, username: str, email: str, expires_at: datetime | None = None) -> dict:
    out = {"id": str(user_id), "username": username, "email": email}
    if expires_at is not None:  # a demo guest: the client shows a sandbox banner
        out |= {"guest": True, "expires_at": expires_at.isoformat()}
    return out


async def start_session(
    pool: asyncpg.Pool, request: Request, response: Response, user_id: UUID, ttl: timedelta | None = None
) -> None:
    settings = request.app.state.settings
    ttl = ttl or timedelta(days=settings.session_days)
    token = secrets.token_urlsafe(32)
    await pool.execute(
        "INSERT INTO sessions (token_hash, user_id, expires_at) VALUES ($1, $2, now() + $3::interval)",
        hash_token(token),
        user_id,
        ttl,
    )
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=int(ttl.total_seconds()),
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )


def _rate_limit(request: Request) -> None:
    limiter = request.app.state.auth_limiter
    if limiter is None:
        return
    key = request.client.host if request.client else "unknown"
    wait = limiter.check(key)
    if wait is not None:
        retry = {"Retry-After": str(int(wait) + 1)}
        raise HTTPException(429, "Too many attempts. Try again in a minute.", headers=retry)


RateLimited = Depends(_rate_limit)


@router.post("/signup", status_code=201, dependencies=[RateLimited])
async def signup(body: SignupIn, request: Request, response: Response, pool: PoolDep) -> dict:
    pw_hash = await hash_password(body.password)
    try:
        # EDGE C11: citext UNIQUE makes the case-insensitive check atomic; the loser gets 409.
        row = await pool.fetchrow(
            "INSERT INTO users (username, email, password_hash) VALUES ($1, $2, $3) RETURNING id",
            body.username,
            body.email,
            pw_hash,
        )
    except asyncpg.UniqueViolationError as exc:
        field = "username" if "username" in (exc.constraint_name or "") else "email"
        raise HTTPException(409, f"That {field} is already taken") from exc
    assert row is not None
    await start_session(pool, request, response, row["id"])
    return _user_json(row["id"], body.username, body.email)


@router.post("/login", dependencies=[RateLimited])
async def login(body: LoginIn, request: Request, response: Response, pool: PoolDep) -> dict:
    row = await pool.fetchrow(
        "SELECT id, username, email, password_hash FROM users WHERE username = $1 OR email = $1",
        body.login,
    )
    ok = await verify_password(row["password_hash"] if row else _DUMMY_HASH, body.password)
    if row is None or not ok:
        raise HTTPException(401, "Wrong username/email or password")
    await start_session(pool, request, response, row["id"])
    return _user_json(row["id"], str(row["username"]), str(row["email"]))


@router.post("/logout", status_code=204)
async def logout(request: Request, response: Response, pool: PoolDep) -> None:
    token = request.cookies.get(COOKIE_NAME)
    if token:
        th = hash_token(token)
        await pool.execute("DELETE FROM sessions WHERE token_hash = $1", th)
        # EDGE W10: sockets opened with this session are closed (4001), so no further ops go through.
        # Locally right away, and on every other worker via the NOTIFY, which commits with the DELETE (EDGE M5).
        request.app.state.hub.close_session(th)
        await pool.execute("SELECT pg_notify('session_closed', $1)", th.hex())
    response.delete_cookie(COOKIE_NAME, path="/")


@router.get("/me")
async def me(user: UserDep) -> dict:
    return _user_json(user.id, user.username, user.email, user.expires_at)
