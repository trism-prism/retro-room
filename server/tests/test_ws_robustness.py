"""Realtime robustness: C8, W2, W3/F1, W4, W5, W7, W8, W10, W11."""

import asyncio
import json
import uuid

from app.realtime import ops, rooms
from app.realtime.ops import OpResult
from app.realtime.rooms import Connection, Room

from .helpers import new_id

# ------------------------------------------------------------------ room sender, unit level (no network)


class FakeWS:
    def __init__(self, stall: bool = False) -> None:
        self.sent: list[dict] = []
        self.stall = stall

    async def send_text(self, text: str) -> None:
        if self.stall:
            await asyncio.sleep(3600)  # a consumer that never reads
        self.sent.append(json.loads(text))


def _conn(ws: FakeWS) -> Connection:
    return Connection(ws, uuid.uuid4(), "u", b"t")  # type: ignore[arg-type]


def _result(board: uuid.UUID, seq: int) -> OpResult:
    return OpResult(board_id=board, seq=seq, kind="test", phase="write")


class FakeLog:
    """In-memory stand-in for the op log: `commit` makes a seq visible, in whatever order the test chooses."""

    def __init__(self) -> None:
        self.rows: dict[int, OpResult] = {}
        self.room: Room | None = None

    async def __call__(self, board_id: uuid.UUID, after_seq: int) -> list[OpResult]:
        return [self.rows[s] for s in sorted(self.rows) if s > after_seq]

    def room_for(self, board: uuid.UUID, next_seq: int) -> Room:
        self.room = Room(board, next_seq, self)
        return self.room

    def commit(self, result: OpResult) -> None:
        self.rows[result.seq] = result
        assert self.room is not None
        self.room.wake()  # the NOTIFY


async def _start(room: Room, *conns: Connection) -> list[asyncio.Task]:
    room.conns.update(conns)
    return [asyncio.create_task(c.writer()) for c in conns]


async def test_c8_out_of_order_commits_are_delivered_in_seq_order():
    board = uuid.uuid4()
    oplog = FakeLog()
    room = oplog.room_for(board, next_seq=7)
    ws = FakeWS()
    tasks = await _start(room, _conn(ws))
    oplog.commit(_result(board, 8))  # 8 became visible first
    await asyncio.sleep(0.05)
    assert ws.sent == []  # 8 is held back until 7 arrives
    oplog.commit(_result(board, 7))
    await asyncio.sleep(0.05)
    assert [f["seq"] for f in ws.sent] == [7, 8]
    for t in tasks:
        t.cancel()
    await room.stop()


async def test_w11_a_seq_that_is_never_published_is_skipped_after_the_gap_timeout(monkeypatch):
    monkeypatch.setattr(rooms, "GAP_TIMEOUT", 0.2)
    board = uuid.uuid4()
    oplog = FakeLog()
    room = oplog.room_for(board, next_seq=1)
    ws = FakeWS()
    tasks = await _start(room, _conn(ws))
    oplog.commit(_result(board, 2))  # seq 1 never shows up in the log
    await asyncio.sleep(0.1)
    assert ws.sent == []
    await asyncio.sleep(0.4)
    assert [f["seq"] for f in ws.sent] == [2]  # clients see the gap and resync (client test covers that side)
    for t in tasks:
        t.cancel()
    await room.stop()


async def test_w7_slow_consumer_is_dropped_without_delaying_others(monkeypatch):
    monkeypatch.setattr(rooms, "SEND_TIMEOUT", 0.2)
    board = uuid.uuid4()
    oplog = FakeLog()
    room = oplog.room_for(board, next_seq=1)
    fast_ws, slow_ws, full_ws = FakeWS(), FakeWS(stall=True), FakeWS(stall=True)
    fast, slow, full = _conn(fast_ws), _conn(slow_ws), _conn(full_ws)
    tasks = await _start(room, fast, slow)
    room.conns.add(full)  # never started: its queue can only fill up
    for seq in range(1, rooms.OUTBOUND_MAX + 11):
        oplog.commit(_result(board, seq))
    await asyncio.sleep(0.1)
    assert len(fast_ws.sent) == rooms.OUTBOUND_MAX + 10  # everything, immediately
    assert full.killed.is_set() and full.close_code == rooms.CLOSE_TOO_SLOW  # queue overflow
    await asyncio.sleep(0.3)
    assert slow.killed.is_set() and slow.close_code == rooms.CLOSE_TOO_SLOW  # send timeout
    for t in tasks:
        t.cancel()
    await room.stop()


# ------------------------------------------------------------------ over real sockets


async def test_w2_malformed_frames_get_an_error_and_the_socket_stays_up(team, db):
    board, (a, b) = await team.make("ann", "ben")
    sa, sb = await a.joined(board), await b.joined(board)
    seq_before = await db.fetchval("SELECT seq FROM boards WHERE id = $1", board)
    op = str(uuid.uuid4())
    bad = [
        "not json at all",
        "[]",
        json.dumps({"type": "nope", "op_id": op}),
        json.dumps({"type": "note.create", "op_id": op, "note_id": new_id(), "column_key": "ideas", "text": 5}),
        json.dumps({"type": "note.create", "op_id": op, "note_id": "not-a-uuid", "column_key": "ideas", "text": "x"}),
        '{"type": "budget.set", "op_id": "' + op + '", "budget": NaN}',
        '{"type": "timer.start", "op_id": "' + op + '", "minutes": Infinity}',
        json.dumps({"type": "budget.set", "op_id": op, "budget": "5"}),  # no coercion
        json.dumps({"type": "budget.set", "op_id": op, "budget": 5.0}),
        json.dumps({"type": "note.create", "op_id": op, "note_id": new_id(), "column_key": "ideas", "text": "x",
                    "author_id": b.id}),  # server-owned field
        json.dumps({"type": "note.edit", "op_id": op, "note_id": new_id(), "text": "x", "expected_version": 1,
                    "seq": 99}),
        json.dumps({"type": "note.create", "op_id": op, "note_id": new_id(), "column_key": "ideas",
                    "text": "x" * 17_000}),  # > 16 KB frame
    ]
    for frame in bad:
        mark = len(sa.frames)
        await sa.send_raw(frame)
        err = await sa.wait_for(lambda f: f["type"] == "error", start=mark)
        assert err["code"] in ("bad_frame", "invalid", "too_large"), (frame[:60], err)
    await sa.ws.send(b"\x00binary")
    assert (await sa.wait_for(lambda f: f["type"] == "error" and f["code"] == "bad_frame",
                              start=len(sa.frames) - 1))
    # Still alive and still serving ops; nothing persisted and nobody else heard about any of it.
    await sa.ok("note.create", note_id=new_id(), column_key="ideas", text="fine")
    assert await db.fetchval("SELECT seq FROM boards WHERE id = $1", board) == seq_before + 1
    assert not any(f["type"] == "error" for f in sb.frames)


async def test_w3_f1_an_exception_mid_op_rolls_back_and_the_loop_survives(team, db, monkeypatch):
    board, (a, b) = await team.make("ann", "ben")
    sa, sb = await a.joined(board), await b.joined(board)
    seq_before = await db.fetchval("SELECT seq FROM boards WHERE id = $1", board)
    nid = new_id()

    async def explode(conn, ctx, board_row, frame):
        await conn.execute(
            "INSERT INTO notes (id, board_id, column_key, author_id, text) VALUES ($1, $2, 'ideas', $3, 'half')",
            frame.note_id, ctx.board_id, ctx.user_id,
        )
        raise RuntimeError("boom after a write")

    monkeypatch.setitem(ops.HANDLERS, "note.create", explode)
    err = await sa.op("note.create", note_id=nid, column_key="ideas", text="x")
    assert err["type"] == "error" and err["code"] == "internal"
    monkeypatch.undo()
    assert await db.fetchval("SELECT count(*) FROM notes WHERE id = $1", uuid.UUID(nid)) == 0  # F1
    assert await db.fetchval("SELECT seq FROM boards WHERE id = $1", board) == seq_before  # increment rolled back
    ok = await sa.ok("note.create", note_id=new_id(), column_key="ideas", text="after")
    assert ok["seq"] == seq_before + 1
    await sb.wait_for(lambda f: f.get("seq") == ok["seq"])
    assert not any(f["type"] == "error" for f in sb.frames)  # nothing was broadcast for the failed op


async def test_w4_every_broadcast_is_already_in_the_db(team, db):
    board, (a, b) = await team.make("ann", "ben")
    sa, sb = await a.joined(board), await b.joined(board)
    ids = [new_id() for _ in range(10)]
    await asyncio.gather(*(sa.send("note.create", note_id=i, column_key="ideas", text="w4") for i in ids))
    for i in ids:
        frame = await sb.wait_for(lambda f, i=i: f["type"] == "op" and f["changes"]["notes"][0]["id"] == i)
        assert await db.fetchval("SELECT seq >= $2 FROM boards WHERE id = $1", board, frame["seq"])
        assert await db.fetchval("SELECT count(*) FROM notes WHERE id = $1", uuid.UUID(i)) == 1


async def test_w5_w8_presence_dedupes_tabs_and_updates_on_disconnect(team):
    board, (a, b) = await team.make("ann", "ben")
    sa = await a.joined(board)
    b1, b2 = await b.joined(board), await b.joined(board)

    def tabs(frame: dict) -> dict[str, int]:
        return {u["user_id"]: u["tabs"] for u in frame["users"]}

    await sa.wait_for(lambda f: f["type"] == "presence" and tabs(f) == {a.id: 1, b.id: 2})
    # W8: both of Ben's tabs receive every op.
    op = await sa.ok("note.create", note_id=new_id(), column_key="ideas", text="hi")
    for s in (b1, b2):
        await s.wait_for(lambda f: f.get("seq") == op["seq"])
    # W5: closing tabs updates presence quickly.
    mark = len(sa.frames)
    await b1.close()
    await sa.wait_for(lambda f: f["type"] == "presence" and tabs(f) == {a.id: 1, b.id: 1}, timeout=2, start=mark)
    await b2.close()
    await sa.wait_for(lambda f: f["type"] == "presence" and tabs(f) == {a.id: 1}, timeout=2, start=mark)


async def test_w10_logout_closes_that_sessions_sockets(team):
    board, (a, b) = await team.make("ann", "ben")
    sa1, sa2 = await a.joined(board), await a.joined(board)
    sb = await b.joined(board)
    token = a.token
    assert (await a.http.post("/api/auth/logout")).status_code == 204
    assert await sa1.wait_closed() == 4001
    assert await sa2.wait_closed() == 4001
    assert sb.close_code is None  # other users unaffected
    again = await a.ws(board, token=token)
    assert await again.wait_closed() == 1008  # the old cookie no longer works


async def test_w11_resync_returns_a_fresh_snapshot_at_the_current_seq(team, db):
    board, (a, b) = await team.make("ann", "ben")
    sa, sb = await a.joined(board), await b.joined(board)
    for _ in range(3):
        await sb.ok("note.create", note_id=new_id(), column_key="ideas", text="x")
    mark = len(sa.frames)
    await sa.send_raw(json.dumps({"type": "resync"}))
    snap = await sa.wait_for(lambda f: f["type"] == "snapshot", start=mark)
    assert snap["seq"] == await db.fetchval("SELECT seq FROM boards WHERE id = $1", board)
    assert len(snap["notes"]) == 3


async def test_ping_returns_server_time(team):
    board, (a,) = await team.make("ann")
    s = await a.joined(board)
    await s.send_raw(json.dumps({"type": "ping"}))
    pong = await s.wait_for(lambda f: f["type"] == "pong")
    assert pong["server_now"]
