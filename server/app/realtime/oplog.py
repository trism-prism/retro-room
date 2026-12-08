"""The op log: how a committed op travels from the worker that ran it to every worker with a socket on the board.

`append` runs inside the op's transaction, right after the handler. It writes one `board_ops` row and queues a
NOTIFY. Postgres delivers notifications only on commit and in commit order, and because the board row lock is
held until commit, log rows become visible in seq order with no gaps (EDGE M2). A rolled-back op rolls back its
seq, its log row and its notification together.

The payload is the op's raw, unfiltered rows (the same thing `OpResult` carries in memory). Each worker decodes
it and renders per recipient through the presenter, exactly as a single-process server would (EDGE M1, M6).

Codec: plain JSON with two tags, `{"$u": "..."}` for UUIDs and `{"$t": "..."}` for datetimes, so the presenter's
`author_id != viewer_id` comparisons see the same types they see on a fresh DB row.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import asyncpg

from .ops import BoardState, OpResult

CHANNEL = "board_ops"
FETCH_LIMIT = 500


def encode_value(o: Any) -> Any:
    if isinstance(o, UUID):
        return {"$u": str(o)}
    if isinstance(o, datetime):
        return {"$t": o.isoformat()}
    if isinstance(o, asyncpg.Record):
        return {k: encode_value(v) for k, v in o.items()}
    if isinstance(o, dict):
        return {str(k): encode_value(v) for k, v in o.items()}
    if isinstance(o, list | tuple):
        return [encode_value(v) for v in o]
    if o is None or isinstance(o, str | int | float | bool):
        return o
    return str(o)  # citext and friends arrive as str subclasses; anything else is a bug the tests would catch


def json_hook(d: dict) -> Any:
    if len(d) == 1:
        if "$u" in d:
            return UUID(d["$u"])
        if "$t" in d:
            return datetime.fromisoformat(d["$t"])
    return d


def encode_result(result: OpResult) -> str:
    state = result.state
    return json.dumps(
        {
            "kind": result.kind,
            "phase": result.phase,
            "notes": encode_value(result.notes),
            "groups": encode_value(result.groups),
            "board": encode_value(result.board),
            "members": encode_value(result.members),
            "action_items": encode_value(result.action_items),
            "votes_by_user": [[encode_value(u), encode_value(rows)] for u, rows in result.votes_by_user.items()],
            "state": None
            if state is None
            else {
                "board": encode_value(state.board),
                "members": encode_value(state.members),
                "notes": encode_value(state.notes),
                "groups": encode_value(state.groups),
                "votes": encode_value(state.votes),
                "action_items": encode_value(state.action_items),
                "server_now": encode_value(state.server_now),
            },
        },
        allow_nan=False,
    )


def decode_result(board_id: UUID, seq: int, op_id: UUID | None, payload: str) -> OpResult:
    d = json.loads(payload, object_hook=json_hook)
    s = d["state"]
    return OpResult(
        board_id=board_id,
        seq=seq,
        kind=d["kind"],
        phase=d["phase"],
        op_id=op_id,
        notes=d["notes"],
        groups=d["groups"],
        board=d["board"],
        members=d["members"],
        action_items=d["action_items"],
        votes_by_user={u: rows for u, rows in d["votes_by_user"]},
        state=None if s is None else BoardState(**s),
    )


async def append(conn: asyncpg.Connection, result: OpResult, user_id: UUID) -> None:
    """Log a committed-to-be op. Must run in the same transaction as its `bump_seq`."""
    await conn.execute(
        """INSERT INTO board_ops (board_id, seq, kind, user_id, op_id, payload)
           VALUES ($1, $2, $3, $4, $5, $6::jsonb)""",
        result.board_id,
        result.seq,
        result.kind,
        user_id,
        result.op_id,
        encode_result(result),
    )
    # Delivered to every listening worker on commit, in commit order; dropped if the transaction rolls back.
    await conn.execute("SELECT pg_notify($1, $2)", CHANNEL, f"{result.board_id}:{result.seq}")


@dataclass
class DbSource:
    """Where rooms read committed ops from. Tests swap in an in-memory source with the same signature."""

    pool: asyncpg.Pool

    async def __call__(self, board_id: UUID, after_seq: int) -> list[OpResult]:
        rows = await self.pool.fetch(
            """SELECT seq, op_id, payload FROM board_ops WHERE board_id = $1 AND seq > $2
               ORDER BY seq LIMIT $3""",
            board_id,
            after_seq,
            FETCH_LIMIT,
        )
        return [decode_result(board_id, r["seq"], r["op_id"], r["payload"]) for r in rows]
