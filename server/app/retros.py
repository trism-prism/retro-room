"""Retro list/create and invites (PRD §4.1.2-3). Board content changes go over the WebSocket."""

from typing import Annotated
from uuid import UUID

import asyncpg
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StringConstraints

from .auth import PoolDep, UserDep
from .realtime import oplog
from .realtime.ops import OpResult, bump_seq, load_members

router = APIRouter(prefix="/api/retros", tags=["retros"])


class RetroIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID  # client-generated so a retried create can't duplicate (EDGE I2)
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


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
    async with pool.acquire() as conn, conn.transaction():
        inserted = await conn.fetchval(
            """INSERT INTO boards (id, title, facilitator_id, created_by) VALUES ($1, $2, $3, $3)
               ON CONFLICT (id) DO NOTHING RETURNING id""",
            body.id,
            body.title,
            user.id,
        )
        if inserted is not None:
            await conn.execute("INSERT INTO board_members (board_id, user_id) VALUES ($1, $2)", body.id, user.id)
        row = await conn.fetchrow(_LIST_SQL + " WHERE b.id = $2", user.id, body.id)
    if row is None:
        # The id exists but belongs to someone else's board: don't reveal anything about it.
        raise HTTPException(409, "Retro id already in use")
    return _retro_json(row)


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
    invitee = await pool.fetchrow("SELECT id, username FROM users WHERE username = $1 OR email = $1", body.identifier)
    try:
        async with pool.acquire() as conn, conn.transaction():
            # Membership changes are board state, so they go through the board seq like every WS op.
            board = await bump_seq(conn, retro_id, user.id)
            if board is None:
                raise HTTPException(404, "Retro not found")
            if invitee is None:
                raise HTTPException(404, f"No user called '{body.identifier}'")
            # EDGE C10: the PK absorbs a concurrent duplicate; inviting a member or yourself is a no-op 200.
            added = await conn.fetchval(
                """INSERT INTO board_members (board_id, user_id) VALUES ($1, $2)
                   ON CONFLICT DO NOTHING RETURNING user_id""",
                retro_id,
                invitee["id"],
            )
            if added is None:
                raise _NoChange  # roll the seq bump back: clients never see an empty op
            members = await load_members(conn, retro_id)
            result = OpResult(
                board_id=retro_id, seq=board["seq"], kind="member.add", phase=board["phase"], members=members
            )
            await oplog.append(conn, result, user.id)  # EDGE M2: same path as every WS op
    except _NoChange:
        return {"user": {"id": str(invitee["id"]), "username": str(invitee["username"])}, "added": False}
    request.app.state.hub.wake(retro_id)  # local fast path; other workers hear the NOTIFY
    return {"user": {"id": str(invitee["id"]), "username": str(invitee["username"])}, "added": True}
