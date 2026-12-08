"""Race tests over real sockets: C1, C2, C5, C7, C10, C11, I2."""

import asyncio
import json
import uuid

import httpx

from .helpers import PASSWORD, User, advance, new_id


async def test_c1_simultaneous_creates_all_persist_in_seq_order(team, db):
    board, (a, b, c) = await team.make("ann", "ben", "cat")
    socks = [await u.joined(board) for u in (a, b, c)]
    ids = [[new_id() for _ in range(5)] for _ in socks]
    sends = [
        s.send("note.create", note_id=i, column_key="ideas", text=f"n{i}")
        for s, row in zip(socks, ids, strict=True)
        for i in row
    ]
    await asyncio.gather(*sends)
    all_ids = {i for row in ids for i in row}
    # Every client sees every create, in strictly increasing, gap-free seq order.
    for s in socks:
        await s.wait_for(lambda f, s=s: _created(s) >= all_ids)
        seqs = [f["seq"] for f in s.frames if f["type"] == "op"]
        assert seqs == list(range(seqs[0], seqs[0] + len(seqs)))
    assert await db.fetchval("SELECT count(*) FROM notes WHERE board_id = $1", board) == 15


def _created(sock) -> set[str]:
    return {n["id"] for f in sock.frames if f["type"] == "op" for n in f["changes"].get("notes", [])}


async def test_c1_i2_retried_create_is_not_duplicated(team, db):
    board, (a,) = await team.make("ann")
    s = await a.joined(board)
    nid = new_id()
    first = await s.ok("note.create", note_id=nid, column_key="ideas", text="once")
    seq_before = await db.fetchval("SELECT seq FROM boards WHERE id = $1", board)
    # The same frame again (a retry after a dropped ack), with a fresh op_id like a reconnecting client sends.
    retry = await s.op("note.create", note_id=nid, column_key="ideas", text="once")
    assert retry["type"] == "ack"
    assert retry["current"]["notes"][0]["text"] == "once"
    assert await db.fetchval("SELECT count(*) FROM notes WHERE id = $1", nid) == 1
    assert await db.fetchval("SELECT seq FROM boards WHERE id = $1", board) == seq_before  # no empty op
    assert first["seq"] == seq_before


async def test_c2_concurrent_edits_one_wins_other_gets_conflict(team, db):
    board, (a,) = await team.make("ann")
    tab1, tab2 = await a.joined(board), await a.joined(board)
    nid = new_id()
    await tab1.ok("note.create", note_id=nid, column_key="ideas", text="v1")
    r1, r2 = await asyncio.gather(
        tab1.op("note.edit", note_id=nid, text="from tab 1", expected_version=1),
        tab2.op("note.edit", note_id=nid, text="from tab 2", expected_version=1),
    )
    results = sorted([r1, r2], key=lambda r: r["type"])
    err, ok = results
    assert (err["type"], ok["type"]) == ("error", "op")
    assert err["code"] == "conflict"
    winner = ok["changes"]["notes"][0]["text"]
    assert err["current"]["notes"][0]["text"] == winner  # the loser is told what won
    row = await db.fetchrow("SELECT text, version FROM notes WHERE id = $1", nid)
    assert (row["text"], row["version"]) == (winner, 2)


async def test_c5_retried_vote_frame_applies_once(team, db):
    board, (a,) = await team.make("ann")
    s = await a.joined(board)
    nid = new_id()
    await s.ok("note.create", note_id=nid, column_key="ideas", text="x")
    await advance(s, "group", "vote")
    op_id = str(uuid.uuid4())
    frame = json.dumps({"type": "vote.add", "op_id": op_id, "target_id": nid})
    # Sequential retry, then a concurrent duplicate burst from a second tab.
    await s.send_raw(frame)
    await s.send_raw(frame)
    tab2 = await a.joined(board)
    await asyncio.gather(*(tab2.send_raw(frame) for _ in range(3)))
    await s.wait_for(lambda f: sum(1 for x in s.frames if x.get("op_id") == op_id) == 2)
    await tab2.wait_for(lambda f: sum(1 for x in tab2.frames if x.get("op_id") == op_id) == 3)
    replies = [f for f in s.frames + tab2.frames if f.get("op_id") == op_id]
    assert sum(1 for f in replies if f["type"] == "op") == 1
    assert all(f["type"] in ("op", "ack") for f in replies)
    assert await db.fetchval("SELECT votes_used FROM board_members WHERE board_id = $1", board) == 1
    assert await db.fetchval("SELECT count FROM votes WHERE board_id = $1", board) == 1


async def test_c7_facilitator_ops_race_and_the_second_is_rechecked(team, db):
    board, (fac, bob) = await team.make("fac", "bob")
    f1, f2 = await fac.joined(board), await fac.joined(board)
    # Deterministic: after the handoff commits, the old facilitator's phase change is forbidden.
    await f1.ok("facilitator.set", user_id=bob.id)
    late = await f2.op("phase.set", to="group")
    assert late["type"] == "error" and late["code"] == "forbidden"
    assert await db.fetchval("SELECT phase FROM boards WHERE id = $1", board) == "write"

    # Racing: bob hands back while advancing; whichever commits second is checked against the new facilitator.
    b1, b2 = await bob.joined(board), await bob.joined(board)  # two tabs: one socket handles frames in order
    for _ in range(5):
        r_handoff, r_phase = await asyncio.gather(
            b1.op("facilitator.set", user_id=fac.id), b2.op("timer.start", minutes=5)
        )
        assert r_handoff["type"] == "op"
        if r_phase["type"] == "op":
            assert r_phase["seq"] < r_handoff["seq"]
        else:
            assert r_phase["code"] == "forbidden" and r_phase.get("op_id")
        await f1.ok("facilitator.set", user_id=bob.id)
    assert await db.fetchval("SELECT facilitator_id FROM boards WHERE id = $1", board) == uuid.UUID(bob.id)


async def test_c10_concurrent_invites_make_one_membership(team, live_server, db):
    board, (fac,) = await team.make("fac")
    guest = await User(live_server, "guest").signup()
    team.users.append(guest)
    rs = await asyncio.gather(*(fac.invite(board, ident) for ident in ["guest", "GUEST", "guest@example.com"] * 3))
    assert all(r.status_code == 200 for r in rs)
    assert sum(r.json()["added"] for r in rs) == 1
    count = await db.fetchval(
        "SELECT count(*) FROM board_members WHERE board_id = $1 AND user_id = $2", board, uuid.UUID(guest.id)
    )
    assert count == 1


async def test_c11_concurrent_signups_one_wins(live_server, db):
    async def attempt(name: str, email: str) -> int:
        async with httpx.AsyncClient(base_url=f"http://{live_server}", timeout=30) as c:
            r = await c.post("/api/auth/signup", json={"username": name, "email": email, "password": PASSWORD})
            return r.status_code

    names = ["racer", "RACER", "Racer"]
    codes = await asyncio.gather(*(attempt(n, f"racer{i}@example.com") for i, n in enumerate(names)))
    assert sorted(codes) == [201, 409, 409]
    codes = await asyncio.gather(*(attempt(f"mail{i}", e) for i, e in enumerate(["same@x.com", "SAME@x.com"])))
    assert sorted(codes) == [201, 409]
    assert await db.fetchval("SELECT count(*) FROM users WHERE username = 'racer'") == 1
