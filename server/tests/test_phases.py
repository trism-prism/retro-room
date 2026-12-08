"""Phases, visibility and validation: P2-P7, V2-V5."""

import asyncio
import uuid

from .helpers import advance, new_id


async def _seq(db, board) -> int:
    return await db.fetchval("SELECT seq FROM boards WHERE id = $1", board)


async def test_p2_reveal_is_one_seq_snapshot_for_everyone(team):
    board, (a, b, c) = await team.make("ann", "ben", "cat")
    sa, sb, sc = [await u.joined(board) for u in (a, b, c)]
    for i, s in enumerate((sa, sb, sc)):
        await s.ok("note.create", note_id=new_id(), column_key="ideas", text=f"private-{i}")
    phase = await advance(sa, "group")
    for s in (sb, sc):
        reveal = await s.wait_for(lambda f: f["type"] == "snapshot" and f["seq"] == phase["seq"])
        assert reveal["board"]["phase"] == "group"
        assert sorted(n["text"] for n in reveal["notes"]) == ["private-0", "private-1", "private-2"]
        # Exactly one frame carries that seq: the reveal and the phase change can't be observed apart.
        assert sum(1 for f in s.frames if f.get("seq") == phase["seq"]) == 1


async def test_p3_votes_hidden_until_discuss(team):
    board, (a, b) = await team.make("ann", "ben")
    sa, sb = await a.joined(board), await b.joined(board)
    nid = new_id()
    await sa.ok("note.create", note_id=nid, column_key="ideas", text="x")
    await advance(sa, "group", "vote")
    await sb.ok("vote.add", target_id=nid)
    await sb.ok("vote.add", target_id=nid)
    mark = len(sa.frames)
    await sa.ok("vote.add", target_id=nid)
    vote_frames = [f for f in sa.frames[:mark] if f["type"] == "op" and f["kind"].startswith("vote.")]
    assert vote_frames and all("my_votes" not in f["changes"] for f in vote_frames)
    fresh = (await a.joined(board)).frames[0]
    assert fresh["vote_totals"] is None and fresh["my_votes"] == {nid: 1}
    assert "votes_used" not in str(fresh["members"])
    discuss = await advance(sa, "discuss")
    assert discuss["vote_totals"] == {nid: 3}


async def test_p4_votes_on_a_dissolved_group_are_refunded(team, db):
    board, (a, b) = await team.make("ann", "ben")
    sa, sb = await a.joined(board), await b.joined(board)
    n1, n2, g = new_id(), new_id(), new_id()
    await sa.ok("note.create", note_id=n1, column_key="ideas", text="one")
    await sa.ok("note.create", note_id=n2, column_key="ideas", text="two")
    await advance(sa, "group")
    await sa.ok("note.move", note_id=n1, column_key="ideas", onto_note_id=n2, new_group_id=g)
    await advance(sa, "vote")
    await sa.ok("vote.add", target_id=g)
    await sb.ok("vote.add", target_id=g)
    await sb.ok("vote.add", target_id=g)
    await advance(sa, "group")  # stepping back keeps the votes
    assert await db.fetchval("SELECT sum(votes_used) FROM board_members WHERE board_id = $1", board) == 3
    frame = await sa.ok("note.move", note_id=n1, column_key="went_well")  # G dissolves
    assert {"id": g, "deleted": True} in frame["changes"]["groups"]
    assert frame["changes"]["my_votes"] == {}
    ben_sees = await sb.wait_for(lambda f: f.get("seq") == frame["seq"])
    assert ben_sees["changes"]["my_votes"] == {}  # each voter gets their own refund in the same seq
    assert await db.fetchval("SELECT sum(votes_used) FROM board_members WHERE board_id = $1", board) == 0
    assert await db.fetchval("SELECT count(*) FROM votes WHERE board_id = $1", board) == 0


async def test_p5_non_facilitator_is_forbidden_and_nothing_persists(team, db):
    board, (fac, bob) = await team.make("fac", "bob")
    sb = await bob.joined(board)
    before = await _seq(db, board)
    for type_, fields in [
        ("phase.set", {"to": "group"}),
        ("timer.start", {"minutes": 5}),
        ("timer.extend", {}),
        ("timer.cancel", {}),
        ("budget.set", {"budget": 5}),
        ("facilitator.set", {"user_id": bob.id}),
    ]:
        r = await sb.op(type_, **fields)
        assert r["type"] == "error" and r["code"] == "forbidden", (type_, r)
    assert await _seq(db, board) == before
    row = await db.fetchrow("SELECT phase, vote_budget, timer_ends_at, facilitator_id FROM boards WHERE id = $1", board)
    assert (row["phase"], row["vote_budget"], row["timer_ends_at"]) == ("write", 3, None)
    assert row["facilitator_id"] == uuid.UUID(fac.id)


async def test_p6_ops_outside_their_phase_are_phase_closed(team, db):
    board, (a,) = await team.make("ann")
    s = await a.joined(board)
    n1, n2, act = new_id(), new_id(), new_id()
    await s.ok("note.create", note_id=n1, column_key="ideas", text="a")
    await s.ok("note.create", note_id=n2, column_key="ideas", text="b")
    assert (await s.op("note.move", note_id=n1, column_key="ideas", onto_note_id=n2))["code"] == "phase_closed"
    assert (await s.op("vote.add", target_id=n1))["code"] == "phase_closed"
    assert (await s.op("action.create", action_id=new_id(), text="x"))["code"] == "phase_closed"
    await advance(s, "group", "vote")
    assert (await s.op("note.create", note_id=new_id(), column_key="ideas", text="late"))["code"] == "phase_closed"
    assert (await s.op("note.edit", note_id=n1, text="late", expected_version=1))["code"] == "phase_closed"
    assert (await s.op("note.delete", note_id=n1))["code"] == "phase_closed"
    assert (await s.op("budget.set", budget=5))["code"] == "phase_closed"
    await advance(s, "discuss")
    await s.ok("action.create", action_id=act, text="do it")
    await advance(s, "closed")
    assert (await s.op("action.update", action_id=act, text="changed"))["code"] == "phase_closed"
    assert (await s.op("action.update", action_id=act, done=True, text="changed"))["code"] == "phase_closed"
    assert (await s.op("action.create", action_id=new_id(), text="x"))["code"] == "phase_closed"
    assert (await s.op("timer.start", minutes=1))["code"] == "phase_closed"
    done = await s.ok("action.update", action_id=act, done=True)  # the one thing a closed retro allows
    assert done["changes"]["action_items"][0]["done"] is True
    assert await db.fetchval("SELECT text FROM action_items WHERE id = $1", uuid.UUID(act)) == "do it"


async def test_p7_closed_is_terminal(team, db):
    board, (a,) = await team.make("ann")
    s = await a.joined(board)
    await advance(s, "group", "vote", "discuss", "closed")
    for to in ("discuss", "write", "closed"):
        assert (await s.op("phase.set", to=to))["code"] == "phase_closed"
    assert await db.fetchval("SELECT phase FROM boards WHERE id = $1", board) == "closed"


async def test_phase_skips_are_rejected(team):
    board, (a,) = await team.make("ann")
    s = await a.joined(board)
    assert (await s.op("phase.set", to="vote"))["code"] == "invalid"
    assert (await s.op("phase.set", to="write"))["code"] == "invalid"
    await advance(s, "group", "write")  # one step back is allowed


async def test_v2_limits_exact(team):
    board, (a,) = await team.make("ann")
    s = await a.joined(board)
    assert (await s.op("note.create", note_id=new_id(), column_key="ideas", text="x" * 280))["type"] == "op"
    assert (await s.op("note.create", note_id=new_id(), column_key="ideas", text="x" * 281))["code"] == "invalid"
    n1, n2, g = new_id(), new_id(), new_id()
    await s.ok("note.create", note_id=n1, column_key="ideas", text="a")
    await s.ok("note.create", note_id=n2, column_key="ideas", text="b")
    await advance(s, "group")
    await s.ok("note.move", note_id=n1, column_key="ideas", onto_note_id=n2, new_group_id=g)
    assert (await s.op("group.rename", group_id=g, title="t" * 120))["type"] == "op"
    assert (await s.op("group.rename", group_id=g, title="t" * 121))["code"] == "invalid"
    await advance(s, "vote", "discuss")
    assert (await s.op("action.create", action_id=new_id(), text="a" * 280))["type"] == "op"
    assert (await s.op("action.create", action_id=new_id(), text="a" * 281))["code"] == "invalid"


async def test_v3_strings_are_trimmed_and_blank_is_rejected(team, db):
    board, (a,) = await team.make("ann")
    s = await a.joined(board)
    nid = new_id()
    frame = await s.ok("note.create", note_id=nid, column_key="ideas", text="   padded \n ")
    assert frame["changes"]["notes"][0]["text"] == "padded"
    assert (await s.op("note.create", note_id=new_id(), column_key="ideas", text=" \n\t "))["code"] == "invalid"
    assert (await s.op("note.edit", note_id=nid, text="   ", expected_version=1))["code"] == "invalid"


async def test_v4_foreign_and_unknown_ids_are_not_found(team, live_server, db):
    board, (a, b) = await team.make("ann", "ben")
    other_board = await b.create_retro("Ben's own")
    sb_other = await b.joined(other_board)
    foreign = new_id()
    await sb_other.ok("note.create", note_id=foreign, column_key="ideas", text="ben's")
    s = await a.joined(board)
    # A note id from a board you're not on behaves exactly like an unknown id.
    assert (await s.op("note.edit", note_id=foreign, text="hijack", expected_version=1))["code"] == "not_found"
    assert (await s.op("note.delete", note_id=foreign))["code"] == "not_found"
    assert (await s.op("note.create", note_id=foreign, column_key="ideas", text="steal id"))["code"] == "conflict"
    assert (await s.op("note.delete", note_id=new_id()))["code"] == "not_found"
    await advance(s, "group", "vote", "discuss")
    outsider = str(uuid.uuid4())
    assert (await s.op("action.create", action_id=new_id(), text="x", owner_id=outsider))["code"] == "not_found"
    assert (await s.op("action.update", action_id=new_id(), done=True))["code"] == "not_found"
    assert (await s.op("facilitator.set", user_id=outsider))["code"] == "not_found"
    assert await db.fetchval("SELECT text FROM notes WHERE id = $1", uuid.UUID(foreign)) == "ben's"


async def test_v5_budget_and_timer_ranges(team):
    board, (a,) = await team.make("ann")
    s = await a.joined(board)
    for bad in (0, 11, -1):
        assert (await s.op("budget.set", budget=bad))["code"] == "invalid"
    for good in (1, 10):
        assert (await s.op("budget.set", budget=good))["type"] == "op"
    for bad in (0, 31):
        assert (await s.op("timer.start", minutes=bad))["code"] == "invalid"
    for good in (1, 30):
        assert (await s.op("timer.start", minutes=good))["type"] == "op"


async def test_budget_cannot_drop_below_votes_already_cast(team):
    board, (a,) = await team.make("ann")
    s = await a.joined(board)
    nid = new_id()
    await s.ok("note.create", note_id=nid, column_key="ideas", text="x")
    await advance(s, "group", "vote")
    for _ in range(3):
        await s.ok("vote.add", target_id=nid)
    await advance(s, "group")
    assert (await s.op("budget.set", budget=2))["code"] == "invalid"
    assert (await s.op("budget.set", budget=3))["type"] == "op"


async def test_i3_done_is_an_explicit_value_so_retries_converge(team, db):
    board, (a, b) = await team.make("ann", "ben")
    sa, sb = await a.joined(board), await b.joined(board)
    await advance(sa, "group", "vote", "discuss")
    act = new_id()
    await sa.ok("action.create", action_id=act, text="ship it", owner_id=b.id)
    # The same "done" frame delivered twice (a retry), plus a concurrent one from another user: no flip-flop.
    await asyncio.gather(sa.op("action.update", action_id=act, done=True), sb.op("action.update", action_id=act,
                                                                                 done=True))
    await sa.ok("action.update", action_id=act, done=True)
    assert await db.fetchval("SELECT done FROM action_items WHERE id = $1", uuid.UUID(act)) is True
    await sb.ok("action.update", action_id=act, owner_id=None)  # explicit null clears the owner
    assert await db.fetchval("SELECT owner_id FROM action_items WHERE id = $1", uuid.UUID(act)) is None
