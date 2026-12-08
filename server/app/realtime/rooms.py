"""Board rooms on this worker, fed from the shared op log (PRD §5.1, §4.3).

Several workers can hold a room for the same board. None of them delivers from its own in-process results:
every worker reads committed ops from `board_ops` in seq order (oplog.py), woken by a NOTIFY (fanout.py) or a
slow poll, and renders them per recipient. So clients on different workers see the same stream (EDGE M1, M2).

Delivery rules:
- One sender task per room delivers strictly in `seq` order. A seq that isn't visible yet is waited for, and
  skipped after GAP_TIMEOUT (clients then resync) only if it never shows up (EDGE C8, W11).
- Each connection has a bounded outbound queue drained by its own writer task. The room never awaits a
  socket, so a slow or dead consumer is dropped instead of delaying anyone else (EDGE W7).
- Snapshots are taken while holding the room's delivery lock, so a connection's snapshot is never followed
  by an older frame it hasn't seen, nor preceded by a newer one.
- Presence lives in the `presence` table so it spans workers (EDGE M4, W8).
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

import asyncpg
from starlette.websockets import WebSocket

from ..jsonutil import dumps
from .fanout import APP_NAME, Listener
from .frames import render_op, render_snapshot
from .oplog import CHANNEL, FETCH_LIMIT, DbSource
from .ops import OpResult, load_state

log = logging.getLogger("retro.rooms")

OUTBOUND_MAX = 256  # frames; overflow means the client can't keep up -> drop it (EDGE W7)
SEND_TIMEOUT = 5.0  # seconds for one send before the socket is considered dead (EDGE W7)
GAP_TIMEOUT = 1.0  # seconds the sender waits for a missing seq before skipping it (clients then resync)
GAP_RETRY = 0.05  # re-read interval while waiting for a missing seq
POLL_INTERVAL = 2.0  # safety poll if a NOTIFY is lost (EDGE M3); a doorbell miss costs latency, never data
PRESENCE_TTL = 30  # seconds: rows of a worker that stopped heartbeating are ignored, then deleted (EDGE M4)
HEARTBEAT_INTERVAL = 10.0

CLOSE_POLICY = 1008
CLOSE_TOO_SLOW = 1013
CLOSE_LOGGED_OUT = 4001

PRESENCE_CHANNEL = "presence"
SESSION_CHANNEL = "session_closed"

Source = Callable[[UUID, int], Awaitable[list[OpResult]]]


class Connection:
    def __init__(self, ws: WebSocket, user_id: UUID, username: str, token_hash: bytes) -> None:
        self.ws = ws
        self.user_id = user_id
        self.username = username
        self.token_hash = token_hash
        self.queue: asyncio.Queue[str] = asyncio.Queue(OUTBOUND_MAX)
        self.min_seq = 0  # frames with seq <= this are already covered by the last snapshot sent
        self.conn_id = uuid4()  # this socket's presence row (EDGE M4)
        self.killed = asyncio.Event()
        self.close_code = 1000

    def enqueue(self, frame: dict) -> None:
        if self.killed.is_set():
            return
        try:
            self.queue.put_nowait(dumps(frame))
        except asyncio.QueueFull:
            log.warning("dropping slow consumer %s", self.user_id)
            self.kill(CLOSE_TOO_SLOW)  # EDGE W7

    def kill(self, code: int) -> None:
        if not self.killed.is_set():
            self.close_code = code
            self.killed.set()

    async def writer(self) -> None:
        while True:
            text = await self.queue.get()
            try:
                await asyncio.wait_for(self.ws.send_text(text), SEND_TIMEOUT)
            except TimeoutError:
                self.kill(CLOSE_TOO_SLOW)  # EDGE W7
                return
            except Exception:  # socket already gone
                self.kill(1011)
                return


class Room:
    def __init__(
        self,
        board_id: UUID,
        next_seq: int,
        source: Source,
        origins: dict[UUID, Connection] | None = None,
        poll: float = POLL_INTERVAL,
    ) -> None:
        self.board_id = board_id
        self.conns: set[Connection] = set()
        self.joining = 0
        self.next_seq = next_seq
        self.source = source
        self.origins = origins if origins is not None else {}
        self.poll = poll
        self.presence_users: list[dict] = []
        self.presence_lock = asyncio.Lock()
        self.lock = asyncio.Lock()  # held while delivering and while taking a snapshot
        self._wake = asyncio.Event()
        self._task = asyncio.create_task(self._sender(), name=f"room-{board_id}")

    # -- presence (EDGE W8: deduped by user, with a tab count; EDGE M4: across workers) --
    def presence(self) -> list[dict]:
        return self.presence_users

    def broadcast_presence(self) -> None:
        frame = {"type": "presence", "users": self.presence_users}
        for c in list(self.conns):
            c.enqueue(frame)

    # -- ordered delivery from the op log --
    def wake(self) -> None:
        self._wake.set()

    async def _sender(self) -> None:
        gap_since: float | None = None
        while True:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), GAP_RETRY if gap_since is not None else self.poll)
            self._wake.clear()
            async with self.lock:
                try:
                    results = await self.source(self.board_id, self.next_seq - 1)
                except Exception:  # DB blip: the next wake or poll retries from the same seq
                    log.exception("room %s: reading the op log failed", self.board_id)
                    continue
                for result in results:
                    if result.seq > self.next_seq:
                        now = time.monotonic()
                        if gap_since is None or now - gap_since < GAP_TIMEOUT:
                            gap_since = gap_since or now
                            break  # EDGE C8: wait for the missing seq instead of delivering out of order
                        # The log is gap-free by construction, so this is a bug or a manual edit. Skip it:
                        # clients detect the gap and resync from a snapshot (EDGE W11).
                        log.warning("room %s: seq %s never appeared, skipping", self.board_id, self.next_seq)
                    gap_since = None
                    self.next_seq = result.seq + 1
                    self._deliver(result)
                    # Let writer tasks run between frames: a burst must only overflow consumers that are
                    # actually slow, not every queue at once (EDGE W7).
                    await asyncio.sleep(0)
                else:
                    if len(results) >= FETCH_LIMIT:
                        self._wake.set()

    def _deliver(self, result: OpResult) -> None:
        origin = self.origins.pop(result.op_id, None) if result.op_id is not None else None
        state = result.state
        if state is not None:  # phase change: everyone gets a per-recipient snapshot at this seq (EDGE P2, M6)
            state = dataclasses.replace(state, server_now=datetime.now(UTC))
        for c in list(self.conns):
            if result.seq <= c.min_seq:
                continue
            if state is not None:
                op_id = result.op_id if c is origin else None
                frame = render_snapshot(state, c.user_id, c.username, self.presence_users, op_id)
            else:
                frame = render_op(result, c.user_id, is_origin=c is origin)
            c.enqueue(frame)

    async def send_snapshot(self, conn: Connection, pool: asyncpg.Pool) -> bool:
        """(Re)snapshot one connection. Under the delivery lock, so nothing is delivered to it concurrently."""
        async with self.lock:
            async with pool.acquire() as db, db.transaction():
                state = await load_state(db, self.board_id, lock=True)
            if state is None:
                return False
            self.conns.add(conn)
            conn.min_seq = state.board["seq"]
            conn.enqueue(render_snapshot(state, conn.user_id, conn.username, self.presence_users))
            return True

    async def stop(self) -> None:
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task


class Hub:
    def __init__(self, pool: asyncpg.Pool, *, poll: float = POLL_INTERVAL) -> None:
        self.pool = pool
        self.worker_id = uuid4()
        self.poll = poll
        self.source: Source = DbSource(pool)
        self.rooms: dict[UUID, Room] = {}
        self.by_session: dict[bytes, set[Connection]] = {}
        # op_id -> the socket that sent it, registered before the op runs. Whichever worker's log read delivers
        # the op, only this socket gets `op_id` back (its optimistic op is confirmed, EDGE W9).
        self.origins: dict[UUID, Connection] = {}
        self._lock = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()
        self.listener: Listener | None = None
        self._heartbeat: asyncio.Task | None = None

    # -- lifecycle --
    def start(self, database_url: str) -> None:
        self.listener = Listener(
            database_url,
            {
                CHANNEL: self._on_op,
                PRESENCE_CHANNEL: self._on_presence,
                SESSION_CHANNEL: lambda payload: self.close_session(bytes.fromhex(payload)),
            },
            self._on_listener_connected,
            name=f"{APP_NAME}-{self.worker_id}",
        )
        self.listener.start()
        self._heartbeat = asyncio.create_task(self._heartbeat_loop(), name="presence-heartbeat")

    async def shutdown(self) -> None:
        if self._heartbeat:
            self._heartbeat.cancel()
        if self.listener:
            await self.listener.stop()
        for room in list(self.rooms.values()):
            for c in list(room.conns):
                c.kill(1012)  # service restart: clients reconnect and re-snapshot (EDGE W6)
            await room.stop()
        self.rooms.clear()
        with contextlib.suppress(Exception):
            boards = await self.pool.fetch(
                "DELETE FROM presence WHERE worker_id = $1 RETURNING board_id", self.worker_id
            )
            await self._notify_presence({r["board_id"] for r in boards})

    def _spawn(self, coro: Awaitable) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # -- notifications --
    def _on_op(self, payload: str) -> None:
        self.wake(UUID(payload.split(":", 1)[0]))

    def _on_presence(self, payload: str) -> None:
        room = self.rooms.get(UUID(payload))
        if room is not None:
            self._spawn(self.refresh_presence(room))

    def _on_listener_connected(self) -> None:
        for room in list(self.rooms.values()):  # EDGE M3: catch up on anything missed while disconnected
            room.wake()
            self._spawn(self.refresh_presence(room))

    def wake(self, board_id: UUID) -> None:
        room = self.rooms.get(board_id)
        if room is not None:  # nobody connected here: nothing to deliver, the DB already has it
            room.wake()

    # -- presence across workers (EDGE M4) --
    async def refresh_presence(self, room: Room, *, broadcast: bool = True) -> None:
        async with room.presence_lock:  # refreshes run in order, so the last one broadcast is the newest
            try:
                rows = await self.pool.fetch(
                    """SELECT user_id, count(*)::int AS tabs FROM presence
                       WHERE board_id = $1 AND heartbeat_at > now() - make_interval(secs => $2)
                       GROUP BY user_id ORDER BY user_id::text""",
                    room.board_id,
                    PRESENCE_TTL,
                )
            except Exception:
                log.exception("presence refresh failed for %s", room.board_id)
                return
            room.presence_users = [{"user_id": r["user_id"], "tabs": r["tabs"]} for r in rows]
            if broadcast:
                room.broadcast_presence()

    async def _notify_presence(self, boards: set[UUID]) -> None:
        for b in boards:
            await self.pool.execute("SELECT pg_notify($1, $2)", PRESENCE_CHANNEL, str(b))

    async def _heartbeat_loop(self) -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_INTERVAL)
            try:
                await self.pool.execute(
                    "UPDATE presence SET heartbeat_at = now() WHERE worker_id = $1", self.worker_id
                )
                gone = await self.pool.fetch(
                    """DELETE FROM presence WHERE heartbeat_at < now() - make_interval(secs => $1)
                       RETURNING board_id""",
                    PRESENCE_TTL,
                )
                await self._notify_presence({r["board_id"] for r in gone})  # a crashed worker's tabs vanish
            except Exception:
                log.exception("presence heartbeat failed")

    # -- joining and leaving --
    async def join(self, board_id: UUID, conn: Connection) -> Room | None:
        async with self._lock:
            room = self.rooms.get(board_id)
            if room is None:
                seq = await self.pool.fetchval("SELECT seq FROM boards WHERE id = $1", board_id)
                if seq is None:
                    return None
                room = self.rooms[board_id] = Room(board_id, seq + 1, self.source, self.origins, self.poll)
            room.joining += 1
        try:
            # One statement: the row and its NOTIFY commit together; every worker's room refreshes presence.
            await self.pool.execute(
                """WITH ins AS (INSERT INTO presence (conn_id, worker_id, board_id, user_id) VALUES ($1, $2, $3, $4)
                               RETURNING board_id)
                   SELECT pg_notify($5, board_id::text) FROM ins""",
                conn.conn_id,
                self.worker_id,
                board_id,
                conn.user_id,
                PRESENCE_CHANNEL,
            )
            await self.refresh_presence(room, broadcast=False)  # the snapshot includes this tab
            ok = await room.send_snapshot(conn, self.pool)
        finally:
            room.joining -= 1
        if not ok:
            await self._remove_presence(conn)
            self._maybe_close(room)
            return None
        self.by_session.setdefault(conn.token_hash, set()).add(conn)
        return room

    async def leave(self, room: Room, conn: Connection) -> None:
        room.conns.discard(conn)
        conns = self.by_session.get(conn.token_hash)
        if conns is not None:
            conns.discard(conn)
            if not conns:
                del self.by_session[conn.token_hash]
        for op_id in [k for k, v in self.origins.items() if v is conn]:
            del self.origins[op_id]
        await self._remove_presence(conn)  # EDGE W5: every worker refreshes presence on the NOTIFY
        self._maybe_close(room)

    async def _remove_presence(self, conn: Connection) -> None:
        try:
            await self.pool.execute(
                """WITH del AS (DELETE FROM presence WHERE conn_id = $1 RETURNING board_id)
                   SELECT pg_notify($2, board_id::text) FROM del""",
                conn.conn_id,
                PRESENCE_CHANNEL,
            )
        except Exception:  # shutting down or DB gone: the row expires on its own (EDGE M4)
            log.warning("could not remove presence row %s", conn.conn_id)

    def _maybe_close(self, room: Room) -> None:
        if not room.conns and room.joining == 0 and self.rooms.get(room.board_id) is room:
            del self.rooms[room.board_id]
            asyncio.get_running_loop().create_task(room.stop())

    def close_session(self, token_hash: bytes) -> None:
        for conn in list(self.by_session.get(token_hash, ())):
            conn.kill(CLOSE_LOGGED_OUT)  # EDGE W10, M5
