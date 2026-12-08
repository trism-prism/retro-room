"""Demo sandboxes: "Try the demo" without signing up (docs/tasks/v3-7-demo-sandbox.md, EDGE D1-D6).

Each visit gets its own throwaway guest account, two simulated teammates and two retros: a closed one to look
around, and a live one (Sprint 14) where the teammates write, group, vote and add an action item as the visitor
moves through the phases. Nothing is shared between visitors, so nobody can wreck the demo for the next one.

Everything is written through `run_op` (and `insert_board` / `add_member` for REST-shaped steps), so the
sandbox gets the same seq, op log, fan-out and undo bookkeeping as anything a browser does. The teammates are
server-side drivers that run while the visitor has the live retro open on this worker; they act by checking
the board's state, and every step is idempotent (fixed ids and op_ids), so two drivers on two workers, or a
driver restarted after a reload, can't double anything.

Sandboxes expire after `demo_ttl_hours`; a periodic cleanup deletes their boards, then their accounts.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import secrets
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4, uuid5

import asyncpg
from fastapi import APIRouter, HTTPException, Request, Response

from . import templates
from .auth import CurrentUser, PoolDep, _user_json, start_session
from .realtime import protocol as p
from .realtime.ops import Ctx, Duplicate, OpError, run_op
from .realtime.rooms import PRESENCE_CHANNEL, Hub
from .retros import add_member, insert_board

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/demo", tags=["demo"])

UNUSABLE_HASH = "!sandbox"  # not an argon2 hash: verify_password is always False, so nobody can log in as one
MAX_DRIVE_SECONDS = 20 * 60  # a driver stops after this even if the tab stays open
CLEANUP_LOCK = 0x72657472  # advisory lock key: one worker cleans at a time

# --------------------------------------------------------------------------------------------------- content

# The closed retro: (author, column, text). 0 = the guest, 1 = sam, 2 = kai.
PAST_NOTES = [
    (1, "went_well", "Release went out Thursday with no rollback"),
    (2, "went_well", "New on-call runbook saved us twice"),
    (0, "went_well", "Pairing on the billing migration paid off"),
    (1, "to_improve", "Flaky integration tests blocked merges for a day"),
    (2, "to_improve", "Flaky CI again"),
    (0, "to_improve", "Too many meetings mid-sprint"),
    (2, "ideas", "No-meeting Wednesdays"),
    (1, "ideas", "Quarantine flaky tests automatically"),
]
PAST_GROUP = (4, 3, "Flaky tests")  # note 4 dropped onto note 3
PAST_ACTIONS = [  # (text, owner, done): the unfinished ones carry over into the live retro
    ("Write the release checklist", 0, True),
    ("Trial no-meeting Wednesdays for two sprints", 2, False),
    ("Quarantine flaky tests in CI", 1, False),
]

# The live retro: what the teammates write while the visitor does (1 = sam, 2 = kai).
LIVE_NOTES = [
    (1, "went_well", "The merge freeze made Friday calm"),
    (2, "to_improve", "CI was red half the week"),
    (1, "to_improve", "Flaky tests blocked merges again"),
    (2, "went_well", "On-call was quiet for once"),
    (1, "ideas", "Quarantine flaky tests automatically"),
    (2, "ideas", "Demo to the support team every Friday"),
]
LIVE_GROUP = (1, 2, "Flaky CI")  # kai drops his note 1 onto sam's note 2 in Group
LIVE_ACTION = ("Pair on the flaky test fix", 1)  # kai adds this in Discuss, owned by sam


# ------------------------------------------------------------------------------------------------- creating


async def _op(pool: asyncpg.Pool, hub: Hub | None, board: UUID, user: UUID, op_id: UUID | None = None, **f: Any):
    frame = p.inbound_adapter.validate_python({"op_id": str(op_id or uuid4()), **f})
    result = await run_op(pool, Ctx(board, user, frame.op_id), frame)
    if hub is not None:
        hub.wake(board)  # local fast path; the op's NOTIFY reaches every other worker
    return result


async def _create_accounts(pool: asyncpg.Pool, ttl: timedelta) -> tuple[list[UUID], list[str], datetime]:
    """The guest plus two teammates, sharing a random suffix. Retried on the rare name clash."""
    for _ in range(5):
        suffix = secrets.token_hex(3)
        names = [f"guest_{suffix}", f"sam_{suffix}", f"kai_{suffix}"]
        try:
            async with pool.acquire() as conn, conn.transaction():
                rows = [
                    await conn.fetchrow(
                        """INSERT INTO users (username, email, password_hash, expires_at, bot)
                           VALUES ($1, $2, $3, now() + $4::interval, $5) RETURNING id, expires_at""",
                        name,
                        f"{name}@sandbox.invalid",
                        UNUSABLE_HASH,
                        ttl,
                        i > 0,
                    )
                    for i, name in enumerate(names)
                ]
        except asyncpg.UniqueViolationError:
            continue
        return [r["id"] for r in rows], names, rows[0]["expires_at"]
    raise HTTPException(503, "Couldn't start a demo right now. Try again.")


async def create_sandbox(pool: asyncpg.Pool, hub: Hub | None, ttl: timedelta) -> dict[str, Any]:
    ids, names, expires_at = await _create_accounts(pool, ttl)
    guest, *bots = ids
    columns = templates.BUILTINS[templates.DEFAULT_TEMPLATE][1]
    past, live = uuid4(), uuid4()

    # A finished retro, built the way a team would have: write, group, vote, discuss, close.
    async with pool.acquire() as conn, conn.transaction():
        await insert_board(conn, past, "Sprint 13 retro", guest, columns)
    for bot in bots:
        await add_member(pool, past, guest, bot)
    note_ids = [uuid4() for _ in PAST_NOTES]
    for nid, (who, col, text) in zip(note_ids, PAST_NOTES, strict=True):
        await _op(pool, None, past, ids[who], type="note.create", note_id=str(nid), column_key=col, text=text)
    await _op(pool, None, past, guest, type="phase.set", to="group")
    a, b, title = PAST_GROUP
    gid = uuid4()
    await _op(pool, None, past, guest, type="note.move", note_id=str(note_ids[a]), column_key=PAST_NOTES[b][1],
              onto_note_id=str(note_ids[b]), new_group_id=str(gid))
    await _op(pool, None, past, guest, type="group.rename", group_id=str(gid), title=title)
    await _op(pool, None, past, guest, type="phase.set", to="vote")
    grouped = {a, b}
    targets = [gid] + [nid for i, nid in enumerate(note_ids) if i not in grouped]
    for n, user in enumerate(ids):
        for k in range(3):
            await _op(pool, None, past, user, type="vote.add", target_id=str(targets[(n + 2 * k) % len(targets)]))
    await _op(pool, None, past, guest, type="phase.set", to="discuss")
    for text, owner, done in PAST_ACTIONS:
        aid = uuid4()
        await _op(pool, None, past, guest, type="action.create", action_id=str(aid), text=text,
                  owner_id=str(ids[owner]))
        if done:
            await _op(pool, None, past, guest, type="action.update", action_id=str(aid), done=True)
    await _op(pool, None, past, guest, type="phase.set", to="closed")

    # The live retro: empty, with last sprint's unfinished action items (and the teammates) carried over.
    async with pool.acquire() as conn, conn.transaction():
        await insert_board(conn, live, "Sprint 14 retro", guest, columns, carry_from=past)
        await conn.execute(
            "INSERT INTO demo_boards (board_id, guest_id, bot_ids) VALUES ($1, $2, $3)", live, guest, bots
        )
    return {"guest_id": guest, "username": names[0], "expires_at": expires_at, "retro_id": live}


# --------------------------------------------------------------------------------------------- teammates


class Demo:
    """Per worker: the teammate drivers for open sandbox retros, and the expiry cleanup."""

    def __init__(self, pool: asyncpg.Pool, hub: Hub, *, delay: float, cleanup_every: float) -> None:
        self.pool = pool
        self.hub = hub
        self.delay = delay  # seconds between teammate actions (tests shorten it)
        self.cleanup_every = cleanup_every
        self.drivers: dict[UUID, asyncio.Task] = {}
        self._cleanup: asyncio.Task | None = None
        self._closing = False

    def start(self) -> None:
        self.loop = asyncio.get_running_loop()
        self._cleanup = asyncio.create_task(self._cleanup_loop(), name="demo-cleanup")

    async def shutdown(self) -> None:
        self._closing = True
        tasks = [t for t in [self._cleanup, *self.drivers.values()] if t is not None]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def on_join(self, board_id: UUID, user: CurrentUser) -> None:
        """Called when a socket joins a board. Starts the teammates if this is a guest's live sandbox retro."""
        if user.guest:
            self._start(board_id)

    def _start(self, board_id: UUID) -> None:
        if self._closing or board_id in self.drivers:
            return
        task = asyncio.create_task(self._drive(board_id), name=f"demo-{board_id}")
        self.drivers[board_id] = task  # claimed before any await, so two tabs can't start two drivers here
        task.add_done_callback(lambda t: self._finished(board_id, t))

    def _finished(self, board_id: UUID, task: asyncio.Task) -> None:
        if self.drivers.get(board_id) is task:
            del self.drivers[board_id]
        # A reload can rejoin while this driver is stopping: that join saw it still registered and didn't start
        # one. Only a driver that stopped because the visitor left restarts, so a finished retro can't loop.
        if not task.cancelled() and task.exception() is None and task.result() == "left":
            if self._visitor_here(board_id):
                self._start(board_id)

    def _visitor_here(self, board_id: UUID) -> bool:
        room = self.hub.rooms.get(board_id)
        return room is not None and bool(room.conns)

    async def _drive(self, board_id: UUID) -> str:
        """Returns "left" if it stopped because the visitor left this worker, "done" otherwise."""
        row = await self.pool.fetchrow("SELECT * FROM demo_boards WHERE board_id = $1", board_id)
        if row is None:
            return "done"
        reason = "left"
        bots: list[UUID] = list(row["bot_ids"])
        conn_ids = [uuid5(board_id, f"presence:{b}") for b in bots]
        try:
            await self._set_presence(board_id, bots, conn_ids, here=True)  # the teammates show as online
            await asyncio.sleep(self.delay)
            loop = asyncio.get_running_loop()
            deadline = loop.time() + MAX_DRIVE_SECONDS
            while self._visitor_here(board_id):
                if loop.time() >= deadline:
                    reason = "done"
                    break
                try:
                    acted = await self._step(board_id, row["guest_id"], bots)
                except (OpError, Duplicate):
                    acted = True  # someone (another driver, the visitor) got there first: look again
                if acted is None:
                    reason = "done"
                    break
                await asyncio.sleep(self.delay * random.uniform(0.7, 1.3) if acted else max(self.delay, 1.0))
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("demo teammates stopped on %s", board_id)
            reason = "done"
        finally:
            with contextlib.suppress(Exception):
                await self._set_presence(board_id, bots, conn_ids, here=False)
        return reason

    async def _set_presence(self, board_id: UUID, bots: list[UUID], conn_ids: list[UUID], *, here: bool) -> None:
        # Rows under this worker's id: the hub heartbeat keeps them fresh, and they expire if the worker dies.
        async with self.pool.acquire() as conn, conn.transaction():
            for bot, cid in zip(bots, conn_ids, strict=True):
                if here:
                    await conn.execute(
                        """INSERT INTO presence (conn_id, worker_id, board_id, user_id) VALUES ($1, $2, $3, $4)
                           ON CONFLICT (conn_id) DO UPDATE SET worker_id = $2, heartbeat_at = now()""",
                        cid,
                        self.hub.worker_id,
                        board_id,
                        bot,
                    )
                else:
                    await conn.execute("DELETE FROM presence WHERE conn_id = $1", cid)
            await conn.execute("SELECT pg_notify($1, $2)", PRESENCE_CHANNEL, str(board_id))

    async def _claim(self, board_id: UUID, step: str) -> bool:
        """Atomically take a one-off step. Only one driver (on any worker) gets True, and it then never repeats,
        even if the visitor undoes it. Callers claim only once the step can actually happen."""
        return bool(await self.pool.fetchval(
            """UPDATE demo_boards SET done = array_append(done, $2) WHERE board_id = $1 AND NOT ($2 = ANY(done))
               RETURNING true""",
            board_id,
            step,
        ))

    async def _step(self, board_id: UUID, guest: UUID, bots: list[UUID]) -> bool | None:
        """Do at most one teammate action. True = acted, False = nothing to do yet, None = finished."""
        board = await self.pool.fetchrow("SELECT phase, vote_budget FROM boards WHERE id = $1", board_id)
        done = await self.pool.fetchval("SELECT done FROM demo_boards WHERE board_id = $1", board_id)
        if board is None or done is None or board["phase"] == "closed":
            return None
        who = {1: bots[0], 2: bots[1]}
        nid = [uuid5(board_id, f"note:{i}") for i in range(len(LIVE_NOTES))]
        phase = board["phase"]

        if phase == "write":
            # Tombstones count as existing, so a note the facilitator deleted isn't written again.
            have = {r["id"] for r in await self.pool.fetch("SELECT id FROM notes WHERE board_id = $1", board_id)}
            for i, (author, col, text) in enumerate(LIVE_NOTES):
                if nid[i] not in have:
                    await _op(self.pool, self.hub, board_id, who[author], type="note.create", note_id=str(nid[i]),
                              column_key=col, text=text)
                    return True
            return False

        if phase == "group":
            a, b, title = LIVE_GROUP
            gid = uuid5(board_id, "group")
            if "group" not in done:
                notes = {r["id"]: r for r in await self.pool.fetch(
                    "SELECT id, column_key, group_id FROM notes WHERE id = ANY($1) AND NOT deleted", [nid[a], nid[b]]
                )}
                ready = nid[a] in notes and nid[b] in notes and notes[nid[a]]["group_id"] is None
                if ready and await self._claim(board_id, "group"):
                    await _op(self.pool, self.hub, board_id, who[LIVE_NOTES[a][0]], type="note.move",
                              note_id=str(nid[a]), column_key=notes[nid[b]]["column_key"], onto_note_id=str(nid[b]),
                              new_group_id=str(gid))
                    return True
                return False
            if "group-title" not in done:
                exists = await self.pool.fetchval("SELECT NOT deleted FROM groups WHERE id = $1", gid)
                if exists and await self._claim(board_id, "group-title"):
                    await _op(self.pool, self.hub, board_id, who[LIVE_NOTES[a][0]], type="group.rename",
                              group_id=str(gid), title=title)
                    return True
            return False

        if phase == "vote":
            targets = [r["id"] for r in await self.pool.fetch(
                """SELECT id, created_at FROM groups WHERE board_id = $1 AND NOT deleted
                   UNION ALL
                   SELECT n.id, n.created_at FROM notes n LEFT JOIN groups g ON g.id = n.group_id
                   WHERE n.board_id = $1 AND NOT n.deleted AND (n.group_id IS NULL OR g.deleted)
                   ORDER BY created_at, id""",
                board_id,
            )]
            if not targets:
                return False
            used = {r["user_id"]: r["votes_used"] for r in await self.pool.fetch(
                "SELECT user_id, votes_used FROM board_members WHERE board_id = $1 AND user_id = ANY($2)",
                board_id,
                bots,
            )}
            for n, bot in enumerate(bots):
                k = used.get(bot, 0)
                if k >= board["vote_budget"]:
                    continue
                op_id = uuid5(board_id, f"vote:{bot}:{k}")  # a second driver's identical vote is absorbed (EDGE C5)
                for j in range(len(targets)):
                    target = targets[(n * 3 + k * 2 + j) % len(targets)]
                    try:
                        await _op(self.pool, self.hub, board_id, bot, op_id, type="vote.add", target_id=str(target))
                        return True
                    except OpError:
                        continue  # e.g. no longer top level: try the next one
            return False

        if phase == "discuss":
            if "action" in done or not await self._claim(board_id, "action"):
                return False
            text, owner = LIVE_ACTION
            await _op(self.pool, self.hub, board_id, who[2], type="action.create",
                      action_id=str(uuid5(board_id, "action")), text=text, owner_id=str(who[owner]))
            return True
        return False

    # -- expiry --
    async def _cleanup_loop(self) -> None:
        while True:
            await asyncio.sleep(self.cleanup_every)
            try:
                gone = await self.cleanup()
                if gone:
                    log.info("deleted %d expired demo accounts", gone)
            except Exception:
                log.exception("demo cleanup failed")

    async def cleanup(self) -> int:
        """Delete expired sandboxes: their boards first (everything on them cascades), then the accounts.

        Safe because a sandbox is closed (EDGE D3): guests can't invite anyone and nobody can invite them, so
        every board with an expired member belongs to sandbox accounts only.
        """
        async with self.pool.acquire() as conn, conn.transaction():
            if not await conn.fetchval("SELECT pg_try_advisory_xact_lock($1)", CLEANUP_LOCK):
                return 0  # another worker is on it
            # A board's creator is always a member and members are never removed, so this covers every board a
            # guest made too.
            await conn.execute(
                """DELETE FROM boards WHERE id IN (
                       SELECT m.board_id FROM board_members m JOIN users u ON u.id = m.user_id
                       WHERE u.expires_at < now()
                   )"""
            )
            rows = await conn.fetch("DELETE FROM users WHERE expires_at < now() RETURNING id")
        return len(rows)


# ---------------------------------------------------------------------------------------------- endpoint


def _limit(request: Request) -> None:
    limiter = request.app.state.demo_limiter
    if limiter is None:
        return
    wait = limiter.check(request.client.host if request.client else "unknown")
    if wait is not None:
        raise HTTPException(429, "Too many demos from here. Try again in a minute.",
                            headers={"Retry-After": str(int(wait) + 1)})


@router.post("", status_code=201)
async def start_demo(request: Request, response: Response, pool: PoolDep) -> dict:
    """EDGE D1: a fresh sandbox per call, logged in as its guest. EDGE D5: rate limited and capped."""
    settings = request.app.state.settings
    if not settings.demo_enabled:
        raise HTTPException(404, "Not found")
    _limit(request)
    active = await pool.fetchval("SELECT count(*) FROM users WHERE expires_at > now() AND NOT bot")
    if active >= settings.demo_max_sandboxes:
        raise HTTPException(503, "The demo is busy right now. Try again later, or sign up.")
    ttl = timedelta(hours=settings.demo_ttl_hours)
    box = await create_sandbox(pool, request.app.state.hub, ttl)
    await start_session(pool, request, response, box["guest_id"], ttl=ttl)
    user = _user_json(box["guest_id"], box["username"], f"{box['username']}@sandbox.invalid", box["expires_at"])
    return {**user, "retro_id": str(box["retro_id"])}

