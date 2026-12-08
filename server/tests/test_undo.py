"""Per-user undo/redo: EDGE U1-U7. Undo is compare-and-set: refused if anyone else changed the entity since."""

import asyncio
import uuid

from .helpers import advance, new_id


async def _note(db, nid: str):
    return await db.fetchrow("SELECT * FROM notes WHERE id = $1", uuid.UUID(nid))


async def test_u1_undo_is_refused_when_someone_else_changed_it_and_the_step_is_consumed(team, db):
    board, (a, b) = await team.make("ann", "ben")
    sa, sb = await a.joined(board), await b.joined(board)
    n1, n2, n3 = new_id(), new_id(), new_id()
    for n in (n1, n2):
        await sa.ok("note.create", note_id=n, column_key="ideas", text="x " + n[:4])
    await sb.ok("note.create", note_id=n3, column_key="to_improve", text="y")
    await advance(sa, "group")
    await sa.ok("note.move", note_id=n1, column_key="went_well")  # step 1 (ann)
    g = new_id()
    await sa.ok("note.move", note_id=n2, column_key="to_improve", onto_note_id=n3, new_group_id=g)  # step 2
    group_id = (await _note(db, n2))["group_id"]
    await sa.ok("group.rename", group_id=group_id, title="Ann's title")  # step 3
    await sb.ok("group.rename", group_id=group_id, title="Ben's title")  # ben changes it after
    seq = await db.fetchval("SELECT seq FROM boards WHERE id = $1", uuid.UUID(board))

    refused = await sa.op("undo")
    assert refused["type"] == "error" and refused["code"] == "conflict"
    assert await db.fetchval("SELECT title FROM groups WHERE id = $1", group_id) == "Ben's title"  # untouched
    assert await db.fetchval("SELECT seq FROM boards WHERE id = $1", uuid.UUID(board)) == seq  # nothing applied
    # The refused step is gone, so the next undo moves on to step 2 (un-grouping n2, which dissolves the group).
    await sa.ok("undo")
    assert (await _note(db, n2))["group_id"] is None
    # 3 creates + ann's first move remain undoable; the undone move can be redone; the refused rename is gone.
    await sa.wait_for(lambda f: f["type"] == "undo_state" and (f["undo"], f["redo"]) == (3, 1))


async def test_u2_undo_and_redo_round_trip_and_reach_other_workers(team, db, server_b):
    board, (a, b) = await team.make("ann", "ben")
    sa = await a.joined(board)
    watcher = await b.joined(board, via=server_b.base)  # EDGE M2: undo is an op like any other
    nid = new_id()
    await sa.ok("note.create", note_id=nid, column_key="ideas", text="first")
    await sa.ok("note.edit", note_id=nid, text="second", expected_version=1)

    undone = await sa.ok("undo")  # edit -> back to "first"
    assert undone["kind"] == "undo" and undone["changes"]["notes"][0]["text"] == "first"
    await sa.ok("undo")  # create -> deleted
    assert (await _note(db, nid))["deleted"]
    await watcher.wait_for(lambda f: f["type"] == "op" and f["changes"].get("notes", [{}])[0].get("deleted"))
    redone = await sa.ok("redo")  # restored
    assert redone["kind"] == "redo" and not (await _note(db, nid))["deleted"]
    await sa.ok("redo")  # "second" again
    row = await _note(db, nid)
    assert (row["text"], row["deleted"]) == ("second", False)
    empty = await sa.op("redo")
    assert empty["type"] == "error" and empty["code"] == "empty"


async def test_u3_undo_after_the_phase_moved_on_is_phase_closed(team, db):
    board, (a,) = await team.make("ann")
    s = await a.joined(board)
    nid = new_id()
    await s.ok("note.create", note_id=nid, column_key="ideas", text="keep me")
    await advance(s, "group")  # phase changes are not undoable (EDGE U7): undo targets the create
    err = await s.op("undo")
    assert err["type"] == "error" and err["code"] == "phase_closed"
    assert not (await _note(db, nid))["deleted"]
    assert await db.fetchval("SELECT phase FROM boards WHERE id = $1", uuid.UUID(board)) == "group"


async def test_u4_concurrent_undos_from_two_tabs_never_undo_a_step_twice(team, db):
    board, (a,) = await team.make("ann")
    tab1, tab2 = await a.joined(board), await a.joined(board)
    ids = [new_id() for _ in range(3)]
    for i, nid in enumerate(ids):
        await tab1.ok("note.create", note_id=nid, column_key="ideas", text=f"n{i}")
    replies = await asyncio.gather(*(t.op("undo") for t in (tab1, tab2, tab1, tab2)))
    assert sorted(r["type"] for r in replies) == ["error", "op", "op", "op"]
    assert [r["code"] for r in replies if r["type"] == "error"] == ["empty"]
    assert await db.fetchval("SELECT count(*) FROM notes WHERE board_id = $1 AND deleted", uuid.UUID(board)) == 3
    assert await db.fetchval("SELECT count(*) FROM undo_steps WHERE undone") == 3


async def test_u5_undo_of_a_move_whose_group_dissolved_is_target_gone(team, db):
    board, (a, b) = await team.make("ann", "ben")
    sa, sb = await a.joined(board), await b.joined(board)
    x, y, z = new_id(), new_id(), new_id()
    for n in (x, y, z):
        await sa.ok("note.create", note_id=n, column_key="ideas", text="t" + n[:4])
    await advance(sa, "group")
    await sb.ok("note.move", note_id=y, column_key="ideas", onto_note_id=x, new_group_id=new_id())
    gid = (await _note(db, x))["group_id"]
    await sb.ok("note.move", note_id=z, column_key="ideas", group_id=gid)
    await sa.ok("note.move", note_id=x, column_key="went_well")  # ann takes x out of the group
    await sb.ok("note.move", note_id=y, column_key="to_improve")  # ben takes y out: only z left, group dissolves
    err = await sa.op("undo")
    assert err["type"] == "error" and err["code"] == "target_gone"
    assert (await _note(db, x))["column_key"] == "went_well"


async def test_u6_vote_undo_and_redo_go_through_the_budget(team, db):
    board, (a,) = await team.make("ann")
    s = await a.joined(board)
    n1, n2 = new_id(), new_id()
    for n in (n1, n2):
        await s.ok("note.create", note_id=n, column_key="ideas", text="v" + n[:4])
    await s.ok("budget.set", budget=1)
    await advance(s, "group", "vote")
    await s.ok("vote.add", target_id=n1)
    full = await s.op("vote.add", target_id=n2)
    assert full["code"] == "budget_exhausted"
    await s.ok("undo")  # refund
    assert await db.fetchval("SELECT votes_used FROM board_members WHERE user_id = $1", uuid.UUID(a.id)) == 0
    await s.ok("redo")  # spends it again, through the conditional budget UPDATE
    used = await db.fetchval("SELECT votes_used FROM board_members WHERE user_id = $1", uuid.UUID(a.id))
    total = await db.fetchval("SELECT coalesce(sum(count), 0) FROM votes WHERE user_id = $1", uuid.UUID(a.id))
    assert used == total == 1


async def test_u7_a_new_op_clears_redo_and_facilitator_controls_are_not_undoable(team, db):
    board, (a,) = await team.make("ann")
    s = await a.joined(board)
    n1, n2 = new_id(), new_id()
    await s.ok("note.create", note_id=n1, column_key="ideas", text="one")
    await s.ok("undo")
    await s.ok("note.create", note_id=n2, column_key="ideas", text="two")  # a new future
    err = await s.op("redo")
    assert err["type"] == "error" and err["code"] == "empty"
    await s.ok("timer.start", minutes=5)
    await s.ok("budget.set", budget=4)
    await s.ok("undo")  # skips the facilitator controls: removes note two
    assert (await _note(db, n2))["deleted"]
    board_row = await db.fetchrow("SELECT vote_budget, timer_ends_at FROM boards WHERE id = $1", uuid.UUID(board))
    assert board_row["vote_budget"] == 4 and board_row["timer_ends_at"] is not None


async def test_action_items_undo_and_redo(team, db):
    board, (a, b) = await team.make("ann", "ben")
    sa = await a.joined(board)
    await advance(sa, "group", "vote", "discuss")
    act = new_id()
    await sa.ok("action.create", action_id=act, text="ship it")
    await sa.ok("action.update", action_id=act, owner_id=b.id)
    await sa.ok("undo")
    assert await db.fetchval("SELECT owner_id FROM action_items WHERE id = $1", uuid.UUID(act)) is None
    gone = await sa.ok("undo")
    assert gone["changes"]["action_items"] == [{"id": act, "deleted": True}]
    await sa.ok("redo")
    assert await db.fetchval("SELECT deleted FROM action_items WHERE id = $1", uuid.UUID(act)) is False
