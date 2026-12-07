"""In-memory board rooms: one per open board, in this single uvicorn process (PRD §5.1).

Delivery rules:
- Ops are published after commit (EDGE W4) and delivered by one sender task per room in `seq` order, even
  when handlers finish out of order (EDGE C8).
- Each connection has a bounded outbound queue drained by its own writer task. The room never awaits a
  socket, so a slow or dead consumer is dropped instead of delaying anyone else (EDGE W7).
- Snapshots are taken while holding the room's delivery lock, so a connection's snapshot is never followed
  by an older frame it hasn't seen, nor preceded by a newer one.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from uuid import UUID

import asyncpg
from starlette.websockets import WebSocket

from ..jsonutil import dumps
from .frames import render_op, render_snapshot
from .ops import OpResult, load_state

log = logging.getLogger("retro.rooms")

OUTBOUND_MAX = 256  # frames; overflow means the client can't keep up -> drop it (EDGE W7)
SEND_TIMEOUT = 5.0  # seconds for one send before the socket is considered dead (EDGE W7)
GAP_TIMEOUT = 1.0  # seconds the sender waits for a missing seq before skipping it (clients then resync)

CLOSE_POLICY = 1008
CLOSE_TOO_SLOW = 1013
CLOSE_LOGGED_OUT = 4001


class Connection:
    def __init__(self, ws: WebSocket, user_id: UUID, username: str, token_hash: bytes) -> None:
        self.ws = ws
        self.user_id = user_id
        self.username = username
        self.token_hash = token_hash
        self.queue: asyncio.Queue[str] = asyncio.Queue(OUTBOUND_MAX)
        self.min_seq = 0  # frames with seq <= this are already covered by the last snapshot sent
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
    def __init__(self, board_id: UUID, next_seq: int) -> None:
        self.board_id = board_id
        self.conns: set[Connection] = set()
        self.joining = 0
        self.next_seq = next_seq
        self.pending: dict[int, OpResult] = {}
        self.lock = asyncio.Lock()  # held while delivering and while taking a snapshot
        self._wake = asyncio.Event()
        self._task = asyncio.create_task(self._sender(), name=f"room-{board_id}")

    # -- presence (EDGE W8: deduped by user, with a tab count) --
    def presence(self) -> list[dict]:
        tabs: dict[UUID, int] = {}
        for c in self.conns:
            tabs[c.user_id] = tabs.get(c.user_id, 0) + 1
        return [{"user_id": u, "tabs": n} for u, n in sorted(tabs.items(), key=lambda kv: str(kv[0]))]

    def broadcast_presence(self) -> None:
        frame = {"type": "presence", "users": self.presence()}
        for c in list(self.conns):
            c.enqueue(frame)

    # -- ordered delivery --
    def publish(self, result: OpResult) -> None:
        self.pending[result.seq] = result
        self._wake.set()

    async def _sender(self) -> None:
        gap_since: float | None = None
        while True:
            timeout = None
            if gap_since is not None:
                timeout = max(0.0, GAP_TIMEOUT - (time.monotonic() - gap_since))
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout)
            self._wake.clear()
            async with self.lock:
                await self._drain()
                if not self.pending:
                    gap_since = None
                elif gap_since is None:
                    gap_since = time.monotonic()
                elif time.monotonic() - gap_since >= GAP_TIMEOUT:
                    # A committed seq was never published (its handler died between commit and publish).
                    # Skip it: clients detect the gap and resync from a snapshot (EDGE W11).
                    log.warning("room %s: seq %s never published, skipping", self.board_id, self.next_seq)
                    self.next_seq = min(self.pending)
                    await self._drain()
                    gap_since = time.monotonic() if self.pending else None

    async def _drain(self) -> None:
        while self.pending:
            low = min(self.pending)
            if low > self.next_seq:
                return  # EDGE C8: wait for the missing seq instead of delivering out of order
            result = self.pending.pop(low)
            if low == self.next_seq:
                self.next_seq += 1
            self._deliver(result)
            # Let writer tasks run between frames: a burst must only overflow consumers that are actually
            # slow, not every queue at once (EDGE W7).
            await asyncio.sleep(0)

    def _deliver(self, result: OpResult) -> None:
        presence = self.presence() if result.state is not None else []
        for c in list(self.conns):
            if result.seq <= c.min_seq:
                continue
            op_id = result.op_id if c is result.origin else None
            if result.state is not None:
                frame = render_snapshot(result.state, c.user_id, c.username, presence, op_id)
            else:
                frame = render_op(result, c.user_id, is_origin=c is result.origin)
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
            conn.enqueue(render_snapshot(state, conn.user_id, conn.username, self.presence()))
            return True

    async def stop(self) -> None:
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task


class Hub:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self.pool = pool
        self.rooms: dict[UUID, Room] = {}
        self.by_session: dict[bytes, set[Connection]] = {}
        self._lock = asyncio.Lock()

    async def join(self, board_id: UUID, conn: Connection) -> Room | None:
        async with self._lock:
            room = self.rooms.get(board_id)
            if room is None:
                seq = await self.pool.fetchval("SELECT seq FROM boards WHERE id = $1", board_id)
                if seq is None:
                    return None
                room = self.rooms[board_id] = Room(board_id, seq + 1)
            room.joining += 1
        try:
            ok = await room.send_snapshot(conn, self.pool)
        finally:
            room.joining -= 1
        if not ok:
            self._maybe_close(room)
            return None
        self.by_session.setdefault(conn.token_hash, set()).add(conn)
        room.broadcast_presence()
        return room

    def leave(self, room: Room, conn: Connection) -> None:
        room.conns.discard(conn)
        conns = self.by_session.get(conn.token_hash)
        if conns is not None:
            conns.discard(conn)
            if not conns:
                del self.by_session[conn.token_hash]
        room.broadcast_presence()  # EDGE W5
        self._maybe_close(room)

    def _maybe_close(self, room: Room) -> None:
        if not room.conns and room.joining == 0 and self.rooms.get(room.board_id) is room:
            del self.rooms[room.board_id]
            asyncio.get_running_loop().create_task(room.stop())

    def publish(self, result: OpResult) -> None:
        room = self.rooms.get(result.board_id)
        if room is not None:  # nobody connected: nothing to deliver, the DB already has it
            room.publish(result)

    def close_session(self, token_hash: bytes) -> None:
        for conn in list(self.by_session.get(token_hash, ())):
            conn.kill(CLOSE_LOGGED_OUT)  # EDGE W10

    async def shutdown(self) -> None:
        for room in list(self.rooms.values()):
            for c in list(room.conns):
                c.kill(1012)  # service restart: clients reconnect and re-snapshot (EDGE W6)
            await room.stop()
        self.rooms.clear()
