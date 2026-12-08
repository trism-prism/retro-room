"""Retro list/create and invites (PRD §4.1.2-3). Board content changes go over the WebSocket."""

from typing import Annotated
from uuid import UUID

import asyncpg
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator, model_validator

from . import templates
from .auth import PoolDep, UserDep
from .realtime import oplog
from .realtime.ops import OpResult, bump_seq, load_members

router = APIRouter(prefix="/api/retros", tags=["retros"])


class RetroIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID  # client-generated so a retried create can't duplicate (EDGE I2)
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    template_id: str | None = None  # a built-in key or one of your templates (EDGE X4)
    columns: templates.Columns | None = None  # or columns given inline
    carry_from: UUID | None = None  # copy this retro's unfinished action items (EDGE X2, X3)

    @field_validator("columns")
    @classmethod
    def _unique(cls, v: list[templates.Column] | None) -> list[templates.Column] | None:
        return v if v is None else templates.check_unique_keys(v)

    @model_validator(mode="after")
    def _one_source(self) -> "RetroIn":
        if self.template_id is not None and self.columns is not None:
            raise ValueError("give template_id or columns, not both")
        return self


class InviteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    identifier: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=254)]


def _retro_json(r: asyncpg.Record) -> dict:
    return {
        "id": str(r["id"]),
        "title": r["title"],
        "phase": r["phase"],
        "facilitator_id": str(r["facilitator_id"]),
        "member_count": r["member_count"],
        "created_at": r["created_at"].isoformat(),
        "updated_at": r["updated_at"].isoformat(),
    }


_LIST_SQL = """
SELECT b.id, b.title, b.phase, b.facilitator_id, b.created_at, b.updated_at,
       (SELECT count(*) FROM board_members m2 WHERE m2.board_id = b.id) AS member_count
FROM boards b JOIN board_members m ON m.board_id = b.id AND m.user_id = $1
"""


@router.get("")
async def list_retros(user: UserDep, pool: PoolDep) -> list[dict]:
    rows = await pool.fetch(_LIST_SQL + " ORDER BY b.updated_at DESC, b.id", user.id)
    return [_retro_json(r) for r in rows]


@router.post("", status_code=201)
async def create_retro(body: RetroIn, user: UserDep, pool: PoolDep) -> dict:
    columns = body.columns or await templates.resolve(pool, user.id, body.template_id or templates.DEFAULT_TEMPLATE)
    async with pool.acquire() as conn, conn.transaction():
        carried = await insert_board(conn, body.id, body.title, user.id, columns, body.carry_from)
        row = await conn.fetchrow(_LIST_SQL + " WHERE b.id = $2", user.id, body.id)
    if row is None:
        # The id exists but belongs to someone else's board: don't reveal anything about it.
        raise HTTPException(409, "Retro id already in use")
    return {**_retro_json(row), "carried": carried}


async def insert_board(
    conn: asyncpg.Connection,
    board_id: UUID,
    title: str,
    user_id: UUID,
    columns: list[templates.Column],
    carry_from: UUID | None = None,
) -> int:
    """Create a retro with its creator as facilitator, inside the caller's transaction. Returns how many action
    items were carried over. A retried create (same id) is a no-op (EDGE I2)."""
    inserted = await conn.fetchval(
        """INSERT INTO boards (id, title, facilitator_id, created_by, columns) VALUES ($1, $2, $3, $3, $4::jsonb)
           ON CONFLICT (id) DO NOTHING RETURNING id""",
        board_id,
        title,
        user_id,
        templates.columns_json(columns),
    )
    if inserted is None:
        return 0
    await conn.execute("INSERT INTO board_members (board_id, user_id) VALUES ($1, $2)", board_id, user_id)
    return await _carry_over(conn, carry_from, board_id, user_id) if carry_from is not None else 0


async def _carry_over(conn: asyncpg.Connection, source_id: UUID, board_id: UUID, user_id: UUID) -> int:
    """Copy the source retro's unfinished action items, in the transaction that creates the new retro.

    FOR SHARE on the source board row waits for any op in flight there (every op holds it FOR UPDATE), so the
    copy sees the source at one seq and can't tear (EDGE X2). Its members come along, so every owner is still
    a member of the new board (the action_items owner FK requires it).
    """
    source = await conn.fetchrow(
        """SELECT b.id, b.title FROM boards b
           WHERE b.id = $1 AND EXISTS (SELECT 1 FROM board_members m WHERE m.board_id = b.id AND m.user_id = $2)
           FOR SHARE OF b""",
        source_id,
        user_id,
    )
    if source is None:
        raise HTTPException(404, "Retro to carry over from not found")  # EDGE X3: rolls back the new retro too
    await conn.execute(
        """INSERT INTO board_members (board_id, user_id)
           SELECT $1, user_id FROM board_members WHERE board_id = $2 ORDER BY user_id ON CONFLICT DO NOTHING""",
        board_id,
        source_id,
    )
    copied = await conn.fetch(
        """INSERT INTO action_items (id, board_id, text, owner_id, created_by, carried_from, carried_from_title)
           SELECT gen_random_uuid(), $1, text, owner_id, created_by, board_id, $3 FROM action_items
           WHERE board_id = $2 AND NOT done AND NOT deleted ORDER BY created_at, id
           RETURNING id""",
        board_id,
        source_id,
        source["title"],
    )
    return len(copied)


@router.get("/{retro_id}")
async def get_retro(retro_id: UUID, user: UserDep, pool: PoolDep) -> dict:
    row = await pool.fetchrow(_LIST_SQL + " WHERE b.id = $2", user.id, retro_id)
    if row is None:
        raise HTTPException(404, "Retro not found")
    return _retro_json(row)


class _NoChange(Exception):
    pass


@router.post("/{retro_id}/invites")
async def invite(retro_id: UUID, body: InviteIn, request: Request, user: UserDep, pool: PoolDep) -> dict:
    if user.guest:
        # EDGE D3: a sandbox stays closed. Guests can't pull real accounts into their boards, which is also what
        # lets the cleanup delete a sandbox's boards without touching anyone else's.
        raise HTTPException(403, "Demo accounts can't invite people. Sign up to invite your team.")
    # Sandbox accounts (guests and their simulated teammates) can't be invited either (EDGE D3).
    invitee = await pool.fetchrow(
        "SELECT id, username FROM users WHERE (username = $1 OR email = $1) AND expires_at IS NULL", body.identifier
    )
    if not await add_member(pool, retro_id, user.id, invitee["id"] if invitee else None, body.identifier):
        return {"user": {"id": str(invitee["id"]), "username": str(invitee["username"])}, "added": False}
    request.app.state.hub.wake(retro_id)  # local fast path; other workers hear the NOTIFY
    assert invitee is not None
    return {"user": {"id": str(invitee["id"]), "username": str(invitee["username"])}, "added": True}


async def add_member(
    pool: asyncpg.Pool, retro_id: UUID, by_user: UUID, invitee_id: UUID | None, identifier: str = ""
) -> bool:
    """Add a member as a logged op. Returns False if they already were one. 404 if the retro or user isn't found."""
    try:
        async with pool.acquire() as conn, conn.transaction():
            # Membership changes are board state, so they go through the board seq like every WS op.
            board = await bump_seq(conn, retro_id, by_user)
            if board is None:
                raise HTTPException(404, "Retro not found")
            if invitee_id is None:
                raise HTTPException(404, f"No user called '{identifier}'")
            # EDGE C10: the PK absorbs a concurrent duplicate; inviting a member or yourself is a no-op 200.
            added = await conn.fetchval(
                """INSERT INTO board_members (board_id, user_id) VALUES ($1, $2)
                   ON CONFLICT DO NOTHING RETURNING user_id""",
                retro_id,
                invitee_id,
            )
            if added is None:
                raise _NoChange  # roll the seq bump back: clients never see an empty op
            members = await load_members(conn, retro_id)
            result = OpResult(
                board_id=retro_id, seq=board["seq"], kind="member.add", phase=board["phase"], members=members
            )
            await oplog.append(conn, result, by_user)  # EDGE M2: same path as every WS op
    except _NoChange:
        return False
    return True
