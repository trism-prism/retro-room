"""`GET /ws?board=<uuid>`: handshake, receive loop and per-frame error handling (PRD §5.6-5.7)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from datetime import UTC, datetime
from uuid import UUID, uuid4

import asyncpg
from fastapi import APIRouter, WebSocket
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect

from ..auth import COOKIE_NAME, CurrentUser, user_from_token
from ..jsonutil import BadJSON, loads_strict
from . import protocol as p
from . import undo
from .ops import Ctx, Duplicate, OpError, run_op
from .rooms import CLOSE_POLICY, Connection, Hub, Room

log = logging.getLogger("retro.ws")
router = APIRouter()


async def _authorize(ws: WebSocket) -> tuple[UUID, CurrentUser] | None:
    """Origin allow-list, session cookie and membership, all checked before anything is sent (EDGE W1)."""
    settings = ws.app.state.settings
    pool: asyncpg.Pool = ws.app.state.pool
    if ws.headers.get("origin") not in settings.allowed_origins:
        return None
    try:
        board_id = UUID(ws.query_params.get("board", ""))
    except ValueError:
        return None
    user = await user_from_token(pool, ws.cookies.get(COOKIE_NAME))
    if user is None:
        return None
    is_member = await pool.fetchval(
        "SELECT EXISTS (SELECT 1 FROM board_members WHERE board_id = $1 AND user_id = $2)", board_id, user.id
    )
    return (board_id, user) if is_member else None


@router.websocket("/ws")
async def ws_endpoint(ws: WebSocket) -> None:
    auth = await _authorize(ws)
    if auth is None:
        # EDGE W1: accept-then-close so the browser sees 1008 (a pre-accept close surfaces as a bare HTTP 403 /
        # code 1006, indistinguishable from a network failure). No room is joined and no data frame is sent.
        await ws.accept()
        await ws.close(CLOSE_POLICY)
        return
    board_id, user = auth
    hub: Hub = ws.app.state.hub
    await ws.accept()
    conn = Connection(ws, user.id, user.username, user.token_hash)
    room = await hub.join(board_id, conn)
    if room is None:
        await ws.close(CLOSE_POLICY)
        return
    conn.enqueue({"type": "undo_state", **await undo.depth(ws.app.state.pool, board_id, user.id)})
    ws.app.state.demo.on_join(board_id, user)  # a demo guest's live retro: start the simulated teammates
    reader = asyncio.create_task(_receive_loop(ws, conn, room, board_id))
    writer = asyncio.create_task(conn.writer())
    killed = asyncio.create_task(conn.killed.wait())
    try:
        await asyncio.wait({reader, writer, killed}, return_when=asyncio.FIRST_COMPLETED)
        if not reader.done():
            # Close first so the reader's receive() returns; it is never cancelled mid-transaction.
            with contextlib.suppress(Exception):
                await ws.close(conn.close_code)
            await asyncio.wait({reader}, timeout=10)
    finally:
        for t in (reader, writer, killed):
            t.cancel()
        await hub.leave(room, conn)  # EDGE W5: presence updates immediately on disconnect
        with contextlib.suppress(Exception):
            await ws.close(conn.close_code)


async def _receive_loop(ws: WebSocket, conn: Connection, room: Room, board_id: UUID) -> None:
    pool: asyncpg.Pool = ws.app.state.pool
    hub: Hub = ws.app.state.hub
    while not conn.killed.is_set():
        try:
            message = await ws.receive()
        except (WebSocketDisconnect, RuntimeError):
            return
        if message["type"] == "websocket.disconnect":
            return
        text = message.get("text")
        frame = _parse(conn, text)
        if frame is None or conn.killed.is_set():
            continue
        if isinstance(frame, p.Ping):
            conn.enqueue({"type": "pong", "server_now": datetime.now(UTC)})
            continue
        if isinstance(frame, p.Resync):
            await room.send_snapshot(conn, pool)  # EDGE W11
            continue
        await _handle_op(pool, hub, conn, board_id, frame)


def _parse(conn: Connection, text: str | None) -> object | None:
    """EDGE W2: any malformed frame gets an `error` to the sender only; the socket stays open."""
    if text is None:
        conn.enqueue({"type": "error", "code": "bad_frame", "detail": "Binary frames are not supported"})
        return None
    if len(text.encode()) > p.MAX_FRAME_BYTES:
        conn.enqueue({"type": "error", "code": "too_large", "detail": "Frame exceeds 16 KB"})
        return None
    try:
        data = loads_strict(text)
    except (ValueError, BadJSON) as exc:
        conn.enqueue({"type": "error", "code": "bad_frame", "detail": f"Invalid JSON: {exc}"})
        return None
    op_id = _op_id_of(data)
    try:
        return p.inbound_adapter.validate_python(data)
    except ValidationError as exc:
        detail = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'frame'}: {e['msg']}" for e in exc.errors()[:5])
        err: dict = {"type": "error", "code": "invalid", "detail": detail}
        if op_id is not None:
            err["op_id"] = op_id
        conn.enqueue(err)
        return None


def _op_id_of(data: object) -> UUID | None:
    if isinstance(data, dict) and isinstance(data.get("op_id"), str):
        with contextlib.suppress(ValueError):
            return UUID(data["op_id"])
    return None


async def _handle_op(pool: asyncpg.Pool, hub: Hub, conn: Connection, board_id: UUID, frame: object) -> None:
    await _run_frame(pool, hub, conn, board_id, frame)
    kind = getattr(frame, "type", "")
    if kind in undo.UNDOABLE or kind in ("undo", "redo"):
        # Undo/redo availability is private per-user state, not board state: no seq, sent to this user's
        # sockets on this worker. Tabs on other workers refresh it on their next op or reconnect.
        frame_out = {"type": "undo_state", **await undo.depth(pool, board_id, conn.user_id)}
        room = hub.rooms.get(board_id)
        for c in list(room.conns) if room else [conn]:
            if c.user_id == conn.user_id:
                c.enqueue(frame_out)


async def _run_frame(pool: asyncpg.Pool, hub: Hub, conn: Connection, board_id: UUID, frame: object) -> None:
    op_id: UUID = getattr(frame, "op_id", None) or uuid4()
    ctx = Ctx(board_id=board_id, user_id=conn.user_id, op_id=op_id)
    started = time.perf_counter()
    # Register before running: the log read that delivers this op may finish before run_op returns here.
    # Only the first registration counts: a retry of an op still in flight (EDGE C5) must neither steal nor
    # clear the original socket's confirmation.
    registered = op_id not in hub.origins
    if registered:
        hub.origins[op_id] = conn

    def unregister() -> None:  # nothing was committed, so no delivered frame will claim this op_id
        if registered:
            hub.origins.pop(op_id, None)

    try:
        result = await run_op(pool, ctx, frame)
    except OpError as exc:
        unregister()
        err = {"type": "error", "op_id": op_id, "code": exc.code, "detail": exc.detail}
        if exc.current is not None:
            err["current"] = exc.current  # already filtered by presenter for this viewer (EDGE P1)
        conn.enqueue(err)
        return
    except Duplicate as dup:
        unregister()
        ack: dict = {"type": "ack", "op_id": op_id}
        if dup.current is not None:
            ack["current"] = dup.current
        conn.enqueue(ack)
        return
    except asyncpg.IntegrityConstraintViolationError as exc:
        unregister()
        # EDGE F2: a constraint the handler didn't pre-check still becomes a readable error, not a closed socket.
        conn.enqueue({"type": "error", "op_id": op_id, "code": "invalid", "detail": _constraint_detail(exc)})
        return
    except Exception:
        unregister()
        # EDGE W3: the transaction already rolled back; reply and keep the receive loop alive.
        log.exception("op %s failed", getattr(frame, "type", "?"))
        conn.enqueue({"type": "error", "op_id": op_id, "code": "internal", "detail": "Something went wrong"})
        return
    # EDGE W4: committed (and logged) before anyone is told. This wake is the local fast path; every other
    # worker is woken by the NOTIFY that committed with the op (EDGE M2).
    hub.wake(board_id)
    log.debug("op %s seq=%s in %.1fms", result.kind, result.seq, (time.perf_counter() - started) * 1000)


def _constraint_detail(exc: asyncpg.IntegrityConstraintViolationError) -> str:
    if isinstance(exc, asyncpg.ForeignKeyViolationError):
        return "Referenced item not found"
    if isinstance(exc, asyncpg.UniqueViolationError):
        return "Already exists"
    return "Value out of range"
