"""EDGE C3: a merge into a group that another member just dissolved."""

import asyncio

from .helpers import advance, new_id


async def _setup(team):
    board, (alice, bob) = await team.make("alice", "bob")
    a = await alice.joined(board)
    b = await bob.joined(board)
    notes = [new_id() for _ in range(3)]
    for i, n in enumerate(notes):
        await a.ok("note.create", note_id=n, column_key="went_well", text=f"note {i}")
    await advance(a, "group")
    return board, a, b, notes


async def _assert_no_orphans(db, board) -> None:
    orphans = await db.fetchval(
        """SELECT count(*) FROM notes n JOIN groups g ON g.id = n.group_id
           WHERE n.board_id = $1 AND NOT n.deleted AND g.deleted""",
        board,
    )
    thin = await db.fetchval(
        """SELECT count(*) FROM groups g WHERE g.board_id = $1 AND NOT g.deleted
           AND (SELECT count(*) FROM notes n WHERE n.group_id = g.id AND NOT n.deleted) < 2""",
        board,
    )
    assert orphans == 0, "a live note points at a deleted group"
    assert thin == 0, "a live group has fewer than two notes"


async def test_merge_into_dissolved_group_is_rejected(team, db):
    board, a, b, (n0, n1, n2) = await _setup(team)
    group = new_id()
    made = await a.ok("note.move", note_id=n0, column_key="went_well", onto_note_id=n1, new_group_id=group)
    assert {g["id"] for g in made["changes"]["groups"]} == {group}

    # Bob drags n1 out: G is left with one note and dissolves in the same transaction.
    out = await b.ok("note.move", note_id=n1, column_key="ideas")
    assert out["changes"]["groups"] == [{"id": group, "deleted": True}]

    # Alice's drop into G commits second and must see that G is gone.
    late = await a.op("note.move", note_id=n2, column_key="went_well", group_id=group)
    assert late["type"] == "error" and late["code"] == "target_gone"
    rows = {r["id"]: r for r in await db.fetch("SELECT id, group_id FROM notes WHERE board_id = $1", board)}
    assert all(r["group_id"] is None for r in rows.values())
    assert await db.fetchval("SELECT deleted FROM groups WHERE id = $1", group) is True
    await _assert_no_orphans(db, board)


async def test_concurrent_merge_and_dissolve_leave_no_orphans(team, db):
    board, a, b, (n0, n1, n2) = await _setup(team)
    for _ in range(5):
        group = new_id()
        await a.ok("note.move", note_id=n0, column_key="went_well", onto_note_id=n1, new_group_id=group)
        r1, r2 = await asyncio.gather(
            a.op("note.move", note_id=n2, column_key="went_well", group_id=group),
            b.op("note.move", note_id=n1, column_key="went_well"),
        )
        assert r2["type"] == "op"
        assert r1["type"] == "op" or r1["code"] == "target_gone"
        await _assert_no_orphans(db, board)
        # Reset: everything back to top level.
        for n in (n0, n1, n2):
            await a.ok("note.move", note_id=n, column_key="went_well")
        await _assert_no_orphans(db, board)
