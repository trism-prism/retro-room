"""Vote budget under concurrency (EDGE C4)."""

import asyncio

from .helpers import advance, new_id


async def test_concurrent_votes_never_exceed_budget(team, db):
    """EDGE C4: N concurrent vote.add from one user (five tabs) with budget B -> exactly B applied."""
    board, (alice,) = await team.make("alice")
    main = await alice.joined(board)
    note = new_id()
    await main.ok("note.create", note_id=note, column_key="went_well", text="ship it")
    await advance(main, "group", "vote")
    budget = 3

    tabs = [await alice.joined(board) for _ in range(5)]
    sends = [tab.send("vote.add", target_id=note) for tab in tabs for _ in range(3)]
    op_ids = await asyncio.gather(*sends)
    by_tab = [op_ids[i * 3:(i + 1) * 3] for i in range(5)]
    replies = await asyncio.gather(*(tab.reply(op) for tab, ops in zip(tabs, by_tab, strict=True) for op in ops))

    applied = [r for r in replies if r["type"] == "op"]
    refused = [r for r in replies if r["type"] == "error"]
    assert len(applied) == budget
    assert {r["code"] for r in refused} == {"budget_exhausted"}
    assert len(refused) == 15 - budget

    used = await db.fetchval("SELECT votes_used FROM board_members WHERE board_id = $1", board)
    total = await db.fetchval("SELECT coalesce(sum(count), 0) FROM votes WHERE board_id = $1", board)
    assert used == budget
    assert total == budget


async def test_unvote_returns_the_vote(team, db):
    board, (alice,) = await team.make("alice")
    s = await alice.joined(board)
    note = new_id()
    await s.ok("note.create", note_id=note, column_key="ideas", text="x")
    await advance(s, "group", "vote")
    for _ in range(3):
        await s.ok("vote.add", target_id=note)
    assert (await s.op("vote.add", target_id=note))["code"] == "budget_exhausted"
    frame = await s.ok("vote.remove", target_id=note)
    assert frame["changes"]["my_votes"] == {note: 2}
    await s.ok("vote.add", target_id=note)
    assert await db.fetchval("SELECT votes_used FROM board_members WHERE board_id = $1", board) == 3
    # Unvote can't go below zero.
    other = new_id()
    await advance(s, "group")
    await s.ok("note.move", note_id=note, column_key="went_well")
    await advance(s, "vote")
    assert (await s.op("vote.remove", target_id=other))["code"] == "no_vote"
