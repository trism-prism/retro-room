"""Restart and cold start: T2, F5, F6."""

import asyncio
from datetime import datetime

import asyncpg

from app.db import apply_schema

from .conftest import TABLES, TEST_URL, ServerThread
from .helpers import Team, User, advance, new_id

VOLATILE = ("server_now", "presence")


def _stable(snapshot: dict) -> dict:
    return {k: v for k, v in snapshot.items() if k not in VOLATILE}


def _same_user_on(base: str, user: User) -> User:
    u = User(base, user.name)
    u.id, u.token = user.id, user.token
    u.http.cookies.set("rr_session", user.token)
    return u


async def test_t2_f6_everything_survives_a_server_restart():
    srv = await asyncio.to_thread(lambda: ServerThread().start())
    team = Team(srv.base)
    try:
        board, (a, b) = await team.make("ann", "ben")
        sa, sb = await a.joined(board), await b.joined(board)
        n1, n2, n3, g, act = new_id(), new_id(), new_id(), new_id(), new_id()
        for nid, s in ((n1, sa), (n2, sb), (n3, sb)):
            await s.ok("note.create", note_id=nid, column_key="ideas", text=f"text {nid[:4]}")
        await advance(sa, "group")
        await sb.ok("note.move", note_id=n1, column_key="ideas", onto_note_id=n2, new_group_id=g)
        await sa.ok("group.rename", group_id=g, title="Grouped")
        await advance(sa, "vote")
        await sa.ok("vote.add", target_id=g)
        await sb.ok("vote.add", target_id=n3)
        await sa.ok("timer.start", minutes=10)
        await sa.ok("vote.add", target_id=g)
        await advance(sa, "discuss")
        await sb.ok("action.create", action_id=act, text="Fix flaky CI", owner_id=a.id)
        before = {u.id: (await u.joined(board)).frames[0] for u in (a, b)}
        await team.aclose()
    finally:
        await asyncio.to_thread(srv.stop)

    srv2 = await asyncio.to_thread(lambda: ServerThread().start())
    users = [_same_user_on(srv2.base, u) for u in (a, b)]
    try:
        for u in users:
            after = (await u.joined(board)).frames[0]
            # F6: notes, groups, votes, phase, action items and the timer are identical after reopening.
            assert _stable(after) == _stable(before[u.id])
            # T2: the deadline came from the DB, so remaining time just kept counting down.
            ends = datetime.fromisoformat(after["board"]["timer_ends_at"])
            left_before = ends - datetime.fromisoformat(before[u.id]["server_now"])
            left_after = ends - datetime.fromisoformat(after["server_now"])
            assert left_after < left_before
            assert 500 < left_after.total_seconds() <= 600
        assert before[a.id]["vote_totals"] == {g: 2, n3: 1}
        assert len(before[a.id]["action_items"]) == 1
        done = await users[0].socks[0].ok("action.update", action_id=act, done=True)  # and it keeps working
        assert done["changes"]["action_items"][0]["done"] is True
    finally:
        for u in users:
            await u.aclose()
        await asyncio.to_thread(srv2.stop)


async def test_f5_schema_apply_is_idempotent_and_serialized():
    pools = [await asyncpg.create_pool(TEST_URL, min_size=1, max_size=2) for _ in range(3)]
    try:
        # Three "servers" cold-starting at once against an already-migrated DB: no error, no duplicate objects.
        await asyncio.gather(*(apply_schema(p) for p in pools))
        await apply_schema(pools[0])
        tables = await pools[0].fetchval(
            "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'"
        )
        assert tables == len(TABLES.split(","))  # every table exactly once
    finally:
        for p in pools:
            await p.close()
