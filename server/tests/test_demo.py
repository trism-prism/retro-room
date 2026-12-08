"""Demo sandboxes (EDGE D1-D6): a private, throwaway retro team per visitor, with simulated teammates."""

import asyncio
import dataclasses
import uuid

import httpx

from app.ratelimit import RateLimiter

from .helpers import ORIGIN, PASSWORD, Sock, User, advance


async def start_demo(base: str) -> tuple[User, dict]:
    """A visitor clicking "Try the demo": a fresh browser (cookie jar) and POST /api/demo."""
    guest = User(base, "")
    r = await guest.http.post("/api/demo", headers={"Origin": ORIGIN})
    assert r.status_code == 201, r.text
    body = r.json()
    guest.id, guest.name = body["id"], body["username"]
    guest.token = r.cookies["rr_session"]
    guest.http.cookies.set("rr_session", guest.token)
    return guest, body


async def test_d1_each_visit_gets_its_own_seeded_sandbox(live_server):
    a, body = await start_demo(live_server)
    b, _ = await start_demo(live_server)
    try:
        me = (await a.http.get("/api/auth/me")).json()
        assert me["guest"] is True and me["expires_at"] == body["expires_at"]

        retros = {r["title"]: r for r in (await a.http.get("/api/retros")).json()}
        assert set(retros) == {"Sprint 13 retro", "Sprint 14 retro"}
        assert retros["Sprint 13 retro"]["phase"] == "closed" and retros["Sprint 14 retro"]["phase"] == "write"
        assert body["retro_id"] == retros["Sprint 14 retro"]["id"]
        assert all(r["member_count"] == 3 for r in retros.values())  # the guest and two teammates

        # The live retro starts empty, with last sprint's two unfinished action items carried over.
        sock = await a.joined(body["retro_id"])
        snap = sock.frames[0]
        assert snap["me"]["user_id"] == a.id and snap["board"]["facilitator_id"] == a.id
        assert snap["notes"] == []
        assert sorted(x["text"] for x in snap["action_items"]) == [
            "Quarantine flaky tests in CI",
            "Trial no-meeting Wednesdays for two sprints",
        ]
        assert all(x["carried_from_title"] == "Sprint 13 retro" for x in snap["action_items"])

        # The closed one was built through the op path: a full log, votes, a group.
        past = retros["Sprint 13 retro"]["id"]
        closed = (await a.joined(past)).frames[0]
        assert closed["seq"] > 20 and sum(closed["vote_totals"].values()) == 9
        assert [g["title"] for g in closed["groups"]] == ["Flaky tests"]

        # Sandboxes never see each other.
        assert {r["id"] for r in (await b.http.get("/api/retros")).json()}.isdisjoint(
            {r["id"] for r in retros.values()}
        )
        assert (await b.http.get(f"/api/retros/{body['retro_id']}")).status_code == 404
    finally:
        await a.aclose()
        await b.aclose()


async def test_d2_sandbox_accounts_cant_log_in_and_sessions_end_with_the_sandbox(live_server, db):
    guest, _ = await start_demo(live_server)
    try:
        async with httpx.AsyncClient(base_url=f"http://{live_server}") as c:
            for name in (guest.name, guest.name.replace("guest_", "sam_")):
                for pw in ("", "x", PASSWORD, "!sandbox"):
                    r = await c.post("/api/auth/login", json={"login": name, "password": pw or "x"})
                    assert r.status_code == 401
        await db.execute("UPDATE users SET expires_at = now() - interval '1 second' WHERE id = $1",
                         uuid.UUID(guest.id))
        assert (await guest.http.get("/api/auth/me")).status_code == 401  # even though the session row lives on
    finally:
        await guest.aclose()


async def test_d3_a_sandbox_is_closed_both_ways(team, live_server):
    board, (alice,) = await team.make("alice_d3")
    guest, body = await start_demo(live_server)
    try:
        r = await guest.invite(body["retro_id"], "alice_d3")
        assert r.status_code == 403
        for name in (guest.name, guest.name.replace("guest_", "kai_"), f"{guest.name}@sandbox.invalid"):
            r = await alice.invite(board, name)
            assert r.status_code == 404, name
    finally:
        await guest.aclose()


def _notes(sock: Sock) -> dict[str, dict]:
    """The note map as the client would hold it: the snapshot, then every op frame applied in order."""
    out: dict[str, dict] = {}
    for f in sock.frames:
        if f["type"] == "snapshot":
            out = {n["id"]: n for n in f["notes"]}
        elif f["type"] == "op":
            for n in f["changes"].get("notes", []):
                out[n["id"]] = n
    return out


async def test_d4_teammates_act_through_the_op_path_in_every_phase(server_a, live_server, db):
    server_a.app.state.demo.delay = 0.05
    guest, body = await start_demo(live_server)
    rid = body["retro_id"]
    try:
        sock = await guest.joined(rid)
        bots = {m["user_id"] for m in sock.frames[0]["members"]} - {guest.id}
        # They show as online while the visitor is here.
        await sock.wait_for(lambda f: f["type"] == "presence" and bots <= {u["user_id"] for u in f["users"]})

        # write: six notes arrive as placeholders, never with text (EDGE P1 still holds for bots).
        await sock.wait_for(lambda f: len(_notes(sock)) >= 6, timeout=10)
        assert all(n.get("placeholder") and "text" not in n for n in _notes(sock).values())
        mine = await sock.ok("note.create", note_id=str(uuid.uuid4()), column_key="ideas", text="Ship smaller")

        # group: one of them groups two of their notes and names the group.
        await advance(sock, "group")
        g = await sock.wait_for(lambda f: f["type"] == "op" and f["kind"] == "group.rename", timeout=10)
        assert g["changes"]["groups"][0]["title"] == "Flaky CI"

        # vote: each spends the whole budget, one vote at a time.
        await advance(sock, "vote")

        async def votes_left() -> int:
            return await db.fetchval(
                "SELECT sum(vote_budget - votes_used) FROM board_members m JOIN boards b ON b.id = m.board_id"
                " WHERE m.board_id = $1 AND m.user_id = ANY($2)",
                uuid.UUID(rid),
                [uuid.UUID(x) for x in bots],
            )

        for _ in range(200):
            if await votes_left() == 0:
                break
            await asyncio.sleep(0.05)
        assert await votes_left() == 0

        # discuss: one adds an action item, which the visitor receives.
        await advance(sock, "discuss")
        a = await sock.wait_for(
            lambda f: f["type"] == "op" and f["kind"] == "action.create", timeout=10, start=len(sock.frames) - 1
        )
        assert a["changes"]["action_items"][0]["text"] == "Pair on the flaky test fix"

        # Everything the visitor received is gap-free and in order (EDGE M2), bots included.
        seqs = [f["seq"] for f in sock.frames if f["type"] in ("op", "snapshot")]
        ops = [f["seq"] for f in sock.frames if f["type"] == "op"]
        assert ops == sorted(ops) and len(set(ops)) == len(ops) and seqs[0] < ops[0]
        logged = await db.fetchval("SELECT count(*) FROM board_ops WHERE board_id = $1", uuid.UUID(rid))
        assert logged == await db.fetchval("SELECT seq FROM boards WHERE id = $1", uuid.UUID(rid))
        assert mine["type"] == "op"

        # Leaving stops them: presence drops, and a reconnect doesn't redo finished one-off steps.
        await sock.close()
        for _ in range(100):
            if not await db.fetchval("SELECT count(*) FROM presence WHERE board_id = $1", uuid.UUID(rid)):
                break
            await asyncio.sleep(0.05)
        assert await db.fetchval("SELECT count(*) FROM presence WHERE board_id = $1", uuid.UUID(rid)) == 0
        before = await db.fetchval("SELECT seq FROM boards WHERE id = $1", uuid.UUID(rid))
        again = await guest.joined(rid)
        await asyncio.sleep(0.5)
        assert await db.fetchval("SELECT seq FROM boards WHERE id = $1", uuid.UUID(rid)) == before
        await again.close()
    finally:
        server_a.app.state.demo.delay = 3.0
        await guest.aclose()


async def test_d4_a_teammate_driver_on_each_worker_doubles_nothing(server_a, server_b, live_server, db):
    """The visitor has the live retro open on two workers: two drivers, but every bot step happens once."""
    for s in (server_a, server_b):
        s.app.state.demo.delay = 0.05
    guest, body = await start_demo(live_server)
    rid = body["retro_id"]
    try:
        a = await guest.joined(rid)
        b = await guest.joined(rid, via=server_b.base)
        await a.wait_for(lambda f: len(_notes(a)) >= 6, timeout=10)
        await asyncio.sleep(0.5)
        assert len(_notes(a)) == 6 and len(_notes(b)) == 6
        await advance(a, "group")
        await b.wait_for(lambda f: f["type"] == "op" and f["kind"] == "group.rename", timeout=10)
        await asyncio.sleep(0.3)
        await advance(a, "vote")
        for _ in range(200):
            used = await db.fetch(
                "SELECT votes_used FROM board_members WHERE board_id = $1 AND user_id <> $2",
                uuid.UUID(rid),
                uuid.UUID(guest.id),
            )
            if all(r["votes_used"] == 3 for r in used):
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.3)
        assert [r["votes_used"] for r in used] == [3, 3]
        assert await db.fetchval("SELECT count(*) FROM groups WHERE board_id = $1", uuid.UUID(rid)) == 1
        renames = await db.fetchval(
            "SELECT count(*) FROM board_ops WHERE board_id = $1 AND kind = 'group.rename'", uuid.UUID(rid)
        )
        assert renames == 1  # one-off steps are claimed atomically, so two drivers can't both do them

        # The claim itself, raced directly: ten concurrent claims of one step, exactly one winner.
        demo = server_a.app.state.demo

        async def race() -> list[bool]:
            return await asyncio.gather(*[demo._claim(uuid.UUID(rid), "race") for _ in range(10)])

        wins = await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(race(), demo.loop))
        assert sum(wins) == 1
    finally:
        for s in (server_a, server_b):
            s.app.state.demo.delay = 3.0
        await guest.aclose()


async def test_d4_rejoining_while_the_teammates_stop_restarts_them(server_a, live_server, db):
    """A reload can rejoin while the previous driver is stopping. That join sees a driver still registered and
    starts none, so the stopping driver must restart itself. The stop is slowed down to hit the window."""
    demo = server_a.app.state.demo
    demo.delay = 0.02
    real = demo._set_presence

    async def slow(board_id, bots, conn_ids, *, here):
        if not here:
            await asyncio.sleep(0.5)  # the old driver is now "stopping"
        await real(board_id, bots, conn_ids, here=here)

    demo._set_presence = slow
    guest, body = await start_demo(live_server)
    rid = uuid.UUID(body["retro_id"])
    try:
        first = await guest.joined(str(rid))
        bots = {m["user_id"] for m in first.frames[0]["members"]} - {guest.id}
        await asyncio.sleep(0.2)  # the driver is running
        await first.close()
        await asyncio.sleep(0.15)  # it has noticed and is stopping
        again = await guest.joined(str(rid))
        await asyncio.sleep(1.2)  # past the slowed stop, and any restart's presence insert
        here = {str(r["user_id"]) for r in await db.fetch("SELECT user_id FROM presence WHERE board_id = $1", rid)}
        assert bots <= here
        await again.wait_for(lambda f: len(_notes(again)) >= 6, timeout=10)  # and they're working again
    finally:
        demo._set_presence = real
        demo.delay = 3.0
        await guest.aclose()


async def test_d5_rate_limited_and_capped(server_a, live_server):
    settings = server_a.app.state.settings
    server_a.app.state.demo_limiter = RateLimiter(per_minute=1)
    try:
        g, _ = await start_demo(live_server)
        async with httpx.AsyncClient(base_url=f"http://{live_server}") as c:
            assert (await c.post("/api/demo")).status_code == 429
        await g.aclose()
    finally:
        server_a.app.state.demo_limiter = None
    server_a.app.state.settings = dataclasses.replace(settings, demo_max_sandboxes=1)
    try:
        async with httpx.AsyncClient(base_url=f"http://{live_server}") as c:
            r = await c.post("/api/demo")
            assert r.status_code == 503  # one live sandbox already
    finally:
        server_a.app.state.settings = settings


async def test_d6_cleanup_deletes_expired_sandboxes_and_nothing_else(team, server_a, live_server, db):
    board, (alice, _bob) = await team.make("alice_d6", "bob_d6")
    sock = await alice.joined(board)
    await sock.ok("note.create", note_id=str(uuid.uuid4()), column_key="ideas", text="keep me")
    old, old_body = await start_demo(live_server)
    fresh, _ = await start_demo(live_server)
    try:
        # The old visitor also made a retro of their own.
        await old.create_retro("My own")
        await db.execute(
            "UPDATE users SET expires_at = now() - interval '1 second' WHERE username LIKE $1",
            "%" + old.name.removeprefix("guest_"),
        )
        demo = server_a.app.state.demo

        async def cleanup() -> int:  # on the server's loop, which owns the pool
            return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(demo.cleanup(), demo.loop))

        assert await cleanup() == 3  # the guest and both teammates
        assert await cleanup() == 0  # idempotent
        assert await db.fetchval("SELECT count(*) FROM boards WHERE created_by = $1", uuid.UUID(old.id)) == 0
        assert await db.fetchval("SELECT count(*) FROM demo_boards WHERE board_id = $1",
                                 uuid.UUID(old_body["retro_id"])) == 0
        # The fresh sandbox and the real team are untouched.
        assert len((await fresh.http.get("/api/retros")).json()) == 2
        assert [r["id"] for r in (await alice.http.get("/api/retros")).json()] == [board]
        assert await db.fetchval("SELECT count(*) FROM notes WHERE board_id = $1", uuid.UUID(board)) == 1
        assert await db.fetchval("SELECT count(*) FROM users WHERE username IN ('alice_d6', 'bob_d6')") == 2
    finally:
        await old.aclose()
        await fresh.aclose()
