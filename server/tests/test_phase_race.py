"""EDGE C6: votes racing the facilitator's `vote -> discuss`."""

import asyncio

from .helpers import advance, new_id


async def test_vote_after_discuss_is_rejected_and_nothing_persists(team, db):
    board, (fac, bob, carol) = await team.make("fac", "bob", "carol")
    f = await fac.joined(board)
    b = await bob.joined(board)
    c = await carol.joined(board)
    note = new_id()
    await f.ok("note.create", note_id=note, column_key="went_well", text="retro")
    await f.ok("budget.set", budget=10)
    await advance(f, "group", "vote")

    # Deterministic half: one vote lands, the phase changes, the next vote must be refused.
    first = await b.ok("vote.add", target_id=note)
    phase = await f.ok("phase.set", to="discuss")
    late = await c.op("vote.add", target_id=note)
    assert late["type"] == "error" and late["code"] == "phase_closed"
    assert first["seq"] < phase["seq"]
    assert await db.fetchval("SELECT coalesce(sum(count), 0) FROM votes WHERE board_id = $1", board) == 1

    # Racing half: a burst of votes from two users with the phase change fired mid-burst.
    await advance(f, "vote")
    sends = [(s, s.send("vote.add", target_id=note)) for s in (b, c) for _ in range(4)]

    async def flip() -> dict:
        await asyncio.sleep(0.005)
        return await f.ok("phase.set", to="discuss")

    op_ids = await asyncio.gather(*(coro for _, coro in sends))
    phase2 = await flip()
    replies = await asyncio.gather(*(s.reply(op) for (s, _), op in zip(sends, op_ids, strict=True)))
    ok = [r for r in replies if r["type"] == "op"]
    rejected = [r for r in replies if r["type"] == "error"]
    assert all(r["code"] == "phase_closed" for r in rejected)
    # Every persisted vote committed before the phase change, and nothing else persisted.
    assert all(r["seq"] < phase2["seq"] for r in ok)
    total = await db.fetchval("SELECT coalesce(sum(count), 0) FROM votes WHERE board_id = $1", board)
    used = await db.fetchval("SELECT coalesce(sum(votes_used), 0) FROM board_members WHERE board_id = $1", board)
    assert total == used == 1 + len(ok)
