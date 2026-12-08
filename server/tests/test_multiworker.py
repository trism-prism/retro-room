"""Two workers, one database: EDGE M1-M6.

`server_a` is the normal test server; `server_b` is a second worker whose safety poll is 30 s, so anything a
client on B receives within a test's timeout came through LISTEN/NOTIFY or the listener's reconnect catch-up.
"""

import asyncio
import uuid

from .helpers import Sock, advance, new_id

VOLATILE = ("server_now", "presence")


def _ops(sock: Sock, start: int = 0) -> list[dict]:
    return [f for f in sock.frames[start:] if f["type"] in ("op", "snapshot") and "seq" in f]


def _stable(frame: dict) -> dict:
    return {k: v for k, v in frame.items() if k not in VOLATILE}


async def _seq_reached(sock: Sock, seq: int, start: int = 0, timeout: float = 5.0) -> None:
    await sock.wait_for(lambda f: f.get("seq", 0) >= seq, timeout=timeout, start=start)


async def test_m1_same_viewer_on_two_workers_gets_identical_frames(team, server_b):
    board, (a, b, c) = await team.make("ann", "ben", "cat")
    sa = await a.joined(board)  # writer on A
    sb = await b.joined(board, via=server_b.base)  # writer on B
    watch_a = await c.joined(board)  # the same viewer, once per worker
    watch_b = await c.joined(board, via=server_b.base)
    ma, mb = len(watch_a.frames), len(watch_b.frames)

    async def burst(s: Sock, n: int) -> None:
        ops = (s.op("note.create", note_id=new_id(), column_key="ideas", text=f"t{i}") for i in range(n))
        await asyncio.gather(*ops)

    await asyncio.gather(burst(sa, 10), burst(sb, 10))
    last = max(f["seq"] for f in _ops(sa) + _ops(sb))
    await _seq_reached(watch_a, last, ma)
    await _seq_reached(watch_b, last, mb)
    fa = [_stable(f) for f in _ops(watch_a, ma)]
    fb = [_stable(f) for f in _ops(watch_b, mb)]
    assert fa == fb  # same seqs, same order, same per-recipient content (placeholders during write)
    assert [f["seq"] for f in fa] == list(range(fa[0]["seq"], last + 1))


async def test_m2_ops_committed_on_a_reach_b_in_order_without_gaps(team, server_b):
    board, (a, b) = await team.make("ann", "ben")
    sa = await a.joined(board)
    sb = await b.joined(board, via=server_b.base)
    first = sb.frames[0]["seq"]
    mark = len(sb.frames)
    for i in range(15):
        await sa.ok("note.create", note_id=new_id(), column_key="went_well", text=f"n{i}")
    await _seq_reached(sb, first + 15, mark, timeout=3)  # far below B's 30 s poll: it was the NOTIFY
    assert [f["seq"] for f in _ops(sb, mark)] == list(range(first + 1, first + 16))
    # The op_id goes back to the sender only, even though B rendered the same log rows.
    assert all("op_id" not in f for f in _ops(sb, mark))


async def test_m3_listener_reconnect_catches_up_without_losing_or_reordering(team, server_b, db):
    board, (a, b) = await team.make("ann", "ben")
    sa = await a.joined(board)
    sb = await b.joined(board, via=server_b.base)
    first = sb.frames[0]["seq"]
    mark = len(sb.frames)
    name = f"retro-listener-{server_b.app.state.hub.worker_id}"

    async def writes(n: int) -> None:
        for i in range(n):
            await sa.ok("note.create", note_id=new_id(), column_key="ideas", text=f"x{i}")

    # Kill B's LISTEN backend in the middle of a burst: notifications sent while it is down are lost for good.
    writer = asyncio.create_task(writes(20))
    await asyncio.sleep(0.05)
    killed = await db.fetchval(
        "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity WHERE application_name = $1", name
    )
    assert killed == 1
    await writer
    await _seq_reached(sb, first + 20, mark, timeout=10)  # reconnect -> catch-up read from the op log
    assert [f["seq"] for f in _ops(sb, mark)] == list(range(first + 1, first + 21))


async def test_m4_presence_spans_workers_and_ignores_dead_workers(team, server_b, db):
    board, (a, b) = await team.make("ann", "ben")
    sa = await a.joined(board)

    def tabs(f: dict) -> dict:
        return {u["user_id"]: u["tabs"] for u in f["users"]}

    await a.joined(board, via=server_b.base)  # ann's second tab, on the other worker
    await sa.wait_for(lambda f: f["type"] == "presence" and tabs(f) == {a.id: 2})
    # Ben's tab on a worker that crashed 31 s ago (it stopped heartbeating): never counted.
    await db.execute(
        """INSERT INTO presence (conn_id, worker_id, board_id, user_id, heartbeat_at)
           VALUES ($1, $2, $3, $4, now() - interval '31 seconds')""",
        uuid.uuid4(), uuid.uuid4(), uuid.UUID(board), uuid.UUID(b.id),
    )
    mark = len(sa.frames)
    sb = await b.joined(board, via=server_b.base)
    await sa.wait_for(lambda f: f["type"] == "presence" and tabs(f) == {a.id: 2, b.id: 1}, start=mark)
    await sb.close()
    mark = len(sa.frames)
    await sa.wait_for(lambda f: f["type"] == "presence" and tabs(f) == {a.id: 2}, timeout=2, start=mark)


async def test_m5_logout_on_a_closes_that_sessions_sockets_on_b(team, server_b):
    board, (a, b) = await team.make("ann", "ben")
    on_b = await a.joined(board, via=server_b.base)
    bystander = await b.joined(board, via=server_b.base)
    r = await a.http.post("/api/auth/logout")  # handled by worker A
    assert r.status_code == 204
    assert await on_b.wait_closed() == 4001
    await bystander.ok("note.create", note_id=new_id(), column_key="ideas", text="still here")


async def test_m6_phase_snapshot_on_b_matches_a_and_never_leaks_write_text(team, server_b):
    board, (a, b) = await team.make("ann", "ben")
    sa = await a.joined(board)
    ben_a = await b.joined(board)
    ben_b = await b.joined(board, via=server_b.base)
    secret = "SECRET-" + new_id()
    await sa.ok("note.create", note_id=new_id(), column_key="ideas", text=secret)
    ma, mb = len(ben_a.frames), len(ben_b.frames)
    reveal = await advance(sa, "group")
    for s, m in ((ben_a, ma), (ben_b, mb)):
        await s.wait_for(lambda f: f["type"] == "snapshot" and f["seq"] == reveal["seq"], start=m)
    snap_a = next(f for f in ben_a.frames[ma:] if f["type"] == "snapshot")
    snap_b = next(f for f in ben_b.frames[mb:] if f["type"] == "snapshot")
    assert _stable(snap_a) == _stable(snap_b)
    assert secret in str(snap_b["notes"])  # revealed at the phase change (EDGE P2)
    assert all(secret not in str(f) for f in ben_b.frames[:mb])  # but never during write (EDGE P1)
