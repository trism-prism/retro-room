"""Mutating board ops. One transaction per op, serialized per board by the board row lock (PRD §5.3).

Every handler runs inside `run_op`, which opens the transaction and takes the board lock with
`bump_seq` before the handler sees anything. Lock order inside a handler (EDGE C9):
    board row -> groups (id asc) -> notes (id asc) -> board_members rows (user_id asc).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

import asyncpg

from . import protocol as p
from .presenter import present_action, present_note

PHASES = ("write", "group", "vote", "discuss", "closed")
MAX_LIVE_NOTES = 500
GROUP_TITLE_MAX = 40


class OpError(Exception):
    """A rejected op. Raised inside the transaction, so everything it touched rolls back (EDGE F1, W3)."""

    def __init__(self, code: str, detail: str, current: dict | None = None) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.current = current


class Duplicate(Exception):
    """A retry of an op that already committed. Rolled back (no seq bump) and acked to the sender only."""

    def __init__(self, current: dict | None = None) -> None:
        super().__init__("duplicate")
        self.current = current


@dataclass
class BoardState:
    """Everything a snapshot needs, read in one transaction at one seq."""

    board: asyncpg.Record
    members: list[asyncpg.Record]
    notes: list[asyncpg.Record]
    groups: list[asyncpg.Record]
    votes: list[asyncpg.Record]
    action_items: list[asyncpg.Record]
    server_now: datetime


@dataclass
class OpResult:
    """What one committed op changed, as raw rows. Rendered per recipient by frames.render_op."""

    board_id: UUID
    seq: int
    kind: str
    phase: str  # phase after the op; decides visibility when rendering
    op_id: UUID | None = None  # the sender's op_id; only the sender's own sockets get it back
    notes: list[Any] = field(default_factory=list)
    groups: list[Any] = field(default_factory=list)
    board: Any = None
    members: list[Any] | None = None
    action_items: list[Any] = field(default_factory=list)
    # Full vote rows per affected user: each viewer only ever receives their own entry (EDGE P3).
    votes_by_user: dict[UUID, list[Any]] = field(default_factory=dict)
    # Set by phase changes: each recipient gets a full per-recipient snapshot at this seq (EDGE P2).
    state: BoardState | None = None


@dataclass(frozen=True)
class Ctx:
    board_id: UUID
    user_id: UUID
    op_id: UUID


# ---------------------------------------------------------------------------------------------- shared SQL


async def bump_seq(conn: asyncpg.Connection, board_id: UUID, user_id: UUID) -> asyncpg.Record | None:
    """Take the board row lock and allocate the next seq; membership is checked in the same statement.

    Every write path starts here (PRD §5.3.1). The row lock serializes all writers of one board, so `seq`
    is commit-ordered and gap-free (a rolled-back op rolls its increment back too).
    """
    return await conn.fetchrow(
        """UPDATE boards b SET seq = b.seq + 1, updated_at = now()
           WHERE b.id = $1
             AND EXISTS (SELECT 1 FROM board_members m WHERE m.board_id = b.id AND m.user_id = $2)
           RETURNING b.*""",
        board_id,
        user_id,
    )


async def load_members(conn: asyncpg.Connection, board_id: UUID) -> list[asyncpg.Record]:
    return await conn.fetch(
        """SELECT m.user_id, u.username, m.votes_used, m.joined_at FROM board_members m
           JOIN users u ON u.id = m.user_id WHERE m.board_id = $1 ORDER BY m.joined_at, m.user_id""",
        board_id,
    )


async def load_state(conn: asyncpg.Connection, board_id: UUID, *, lock: bool) -> BoardState | None:
    """Read a consistent board state. Callers outside an op pass lock=True: FOR SHARE waits for in-flight
    writers (they all hold the board row FOR UPDATE), so every row read below belongs to one seq."""
    board = await conn.fetchrow(
        "SELECT * FROM boards WHERE id = $1" + (" FOR SHARE" if lock else ""), board_id
    )
    if board is None:
        return None
    return BoardState(
        board=board,
        members=await load_members(conn, board_id),
        notes=await conn.fetch(
            "SELECT * FROM notes WHERE board_id = $1 AND NOT deleted ORDER BY created_at, id", board_id
        ),
        groups=await conn.fetch(
            "SELECT * FROM groups WHERE board_id = $1 AND NOT deleted ORDER BY created_at, id", board_id
        ),
        votes=await conn.fetch("SELECT * FROM votes WHERE board_id = $1", board_id),
        action_items=await conn.fetch(
            "SELECT * FROM action_items WHERE board_id = $1 AND NOT deleted ORDER BY created_at, id", board_id
        ),
        server_now=await conn.fetchval("SELECT clock_timestamp()"),
    )


async def _votes_for(conn: asyncpg.Connection, board_id: UUID, users: Iterable[UUID]) -> dict[UUID, list]:
    out: dict[UUID, list] = {u: [] for u in users}
    if out:
        rows = await conn.fetch(
            "SELECT * FROM votes WHERE board_id = $1 AND user_id = ANY($2::uuid[])", board_id, list(out)
        )
        for r in rows:
            out[r["user_id"]].append(r)
    return out


async def _refund_votes(conn: asyncpg.Connection, board_id: UUID, target_ids: Iterable[UUID]) -> set[UUID]:
    """Give back every vote on targets that stopped being top-level items, in the same transaction
    (EDGE P4). Returns the users whose budgets changed."""
    targets = [t for t in target_ids if t is not None]
    if not targets:
        return set()
    rows = await conn.fetch(
        "DELETE FROM votes WHERE board_id = $1 AND target_id = ANY($2::uuid[]) RETURNING user_id, count",
        board_id,
        targets,
    )
    per_user: dict[UUID, int] = {}
    for r in rows:
        per_user[r["user_id"]] = per_user.get(r["user_id"], 0) + r["count"]
    for user_id in sorted(per_user):  # member rows last, in user_id order (EDGE C9)
        await conn.execute(
            "UPDATE board_members SET votes_used = votes_used - $3 WHERE board_id = $1 AND user_id = $2",
            board_id,
            user_id,
            per_user[user_id],
        )
    return set(per_user)


def _require_phase(board: asyncpg.Record, *allowed: str) -> None:
    if board["phase"] not in allowed:
        raise OpError("phase_closed", f"Not allowed in the {board['phase']} phase")


def _require_column(board: asyncpg.Record, column_key: str) -> None:
    """EDGE X1: columns come from the board's template, read from the row locked by bump_seq."""
    raw = board["columns"]
    columns = json.loads(raw) if isinstance(raw, str) else raw
    if column_key not in {c["key"] for c in columns}:
        raise OpError("invalid", f"This retro has no column '{column_key}'")


def _require_facilitator(board: asyncpg.Record, ctx: Ctx) -> None:
    # EDGE P5, C7: read from the row locked by bump_seq, so a handoff that committed first is seen here.
    if board["facilitator_id"] != ctx.user_id:
        raise OpError("forbidden", "Only the facilitator can do that")


def _default_group_title(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= GROUP_TITLE_MAX else text[: GROUP_TITLE_MAX - 1].rstrip() + "…"


def _result(ctx: Ctx, locked: asyncpg.Record, kind: str, **changes: Any) -> OpResult:
    """`locked` is the board row from bump_seq: its seq is this op's seq."""
    phase = changes["board"]["phase"] if changes.get("board") is not None else locked["phase"]
    return OpResult(board_id=ctx.board_id, seq=locked["seq"], kind=kind, phase=phase, op_id=ctx.op_id, **changes)


# ---------------------------------------------------------------------------------------------- notes


async def note_create(conn: asyncpg.Connection, ctx: Ctx, b: asyncpg.Record, f: p.NoteCreate) -> OpResult:
    existing = await conn.fetchrow("SELECT * FROM notes WHERE id = $1", f.note_id)
    if existing is not None:
        if existing["board_id"] == ctx.board_id and existing["author_id"] == ctx.user_id:
            # EDGE C1, I2: a retried create (same client UUID) is a no-op that returns the canonical row.
            raise Duplicate({"notes": [present_note(existing, ctx.user_id, b["phase"])]})
        raise OpError("conflict", "Note id already in use")
    _require_phase(b, "write")
    _require_column(b, f.column_key)
    live = await conn.fetchval("SELECT count(*) FROM notes WHERE board_id = $1 AND NOT deleted", ctx.board_id)
    if live >= MAX_LIVE_NOTES:
        raise OpError("limit", f"A retro can hold at most {MAX_LIVE_NOTES} notes")
    row = await conn.fetchrow(
        """INSERT INTO notes (id, board_id, column_key, author_id, text) VALUES ($1, $2, $3, $4, $5)
           ON CONFLICT (id) DO NOTHING RETURNING *""",
        f.note_id, ctx.board_id, f.column_key, ctx.user_id, f.text,
    )
    if row is None:  # same id created concurrently on another board (not serialized by our board lock)
        raise OpError("conflict", "Note id already in use")
    return _result(ctx, b, f.type, notes=[row])


async def note_edit(conn: asyncpg.Connection, ctx: Ctx, b: asyncpg.Record, f: p.NoteEdit) -> OpResult:
    _require_phase(b, "write")
    # EDGE C2: compare-and-set on version. Text is never merged or overwritten silently.
    row = await conn.fetchrow(
        """UPDATE notes SET text = $1, version = version + 1
           WHERE id = $2 AND board_id = $3 AND author_id = $4 AND version = $5 AND NOT deleted RETURNING *""",
        f.text, f.note_id, ctx.board_id, ctx.user_id, f.expected_version,
    )
    if row is not None:
        return _result(ctx, b, f.type, notes=[row])
    cur = await conn.fetchrow("SELECT * FROM notes WHERE id = $1 AND board_id = $2", f.note_id, ctx.board_id)
    if cur is None:
        raise OpError("not_found", "Note not found")
    current = {"notes": [present_note(cur, ctx.user_id, b["phase"])]}
    if cur["deleted"]:
        raise OpError("gone", "That note was deleted", current)
    if cur["author_id"] != ctx.user_id:
        raise OpError("forbidden", "You can only edit your own notes", current)
    raise OpError("conflict", "Note changed by someone else", current)


async def _lock_rows(
    conn: asyncpg.Connection, board_id: UUID, group_ids: set[UUID], note_ids: set[UUID]
) -> tuple[dict[UUID, asyncpg.Record], dict[UUID, asyncpg.Record]]:
    """Row locks after the board lock, groups then notes, each in id order (EDGE C9). Every writer already
    holds the board lock, so these are defense in depth; the fixed order is what keeps them deadlock-free.
    Also locks every note currently in one of `group_ids`, since a group may dissolve."""
    gids = sorted(g for g in group_ids if g is not None)
    groups = await conn.fetch(
        "SELECT * FROM groups WHERE board_id = $1 AND id = ANY($2::uuid[]) ORDER BY id FOR UPDATE", board_id, gids
    )
    notes = await conn.fetch(
        """SELECT * FROM notes WHERE board_id = $1 AND (id = ANY($2::uuid[]) OR group_id = ANY($3::uuid[]))
           ORDER BY id FOR UPDATE""",
        board_id, sorted(note_ids), gids,
    )
    return {g["id"]: g for g in groups}, {n["id"]: n for n in notes}


async def _dissolve_if_needed(
    conn: asyncpg.Connection, board_id: UUID, group_id: UUID | None
) -> tuple[list, list, set[UUID]]:
    """A group left with <= 1 live note dissolves in the same transaction as the op that emptied it."""
    if group_id is None:
        return [], [], set()
    remaining = await conn.fetch(
        "SELECT id FROM notes WHERE board_id = $1 AND group_id = $2 AND NOT deleted", board_id, group_id
    )
    if len(remaining) > 1:
        return [], [], set()
    group = await conn.fetchrow("UPDATE groups SET deleted = true WHERE id = $1 RETURNING *", group_id)
    notes = await conn.fetch(
        "UPDATE notes SET group_id = NULL WHERE board_id = $1 AND group_id = $2 RETURNING *", board_id, group_id
    )
    refunded = await _refund_votes(conn, board_id, [group_id])  # EDGE P4
    return [group], list(notes), refunded


async def note_delete(conn: asyncpg.Connection, ctx: Ctx, b: asyncpg.Record, f: p.NoteDelete) -> OpResult:
    _require_phase(b, "write")
    note = await conn.fetchrow("SELECT * FROM notes WHERE id = $1 AND board_id = $2", f.note_id, ctx.board_id)
    if note is None:
        raise OpError("not_found", "Note not found")
    if note["deleted"]:
        raise OpError("gone", "That note was already deleted")
    if note["author_id"] != ctx.user_id and b["facilitator_id"] != ctx.user_id:
        raise OpError("forbidden", "You can only delete your own notes")
    await _lock_rows(conn, ctx.board_id, {note["group_id"]}, {note["id"]})
    # Tombstone (EDGE: a late edit/move gets `gone`, never a resurrection).
    deleted = await conn.fetchrow(
        "UPDATE notes SET deleted = true, group_id = NULL WHERE id = $1 RETURNING *", note["id"]
    )
    refunded = await _refund_votes(conn, ctx.board_id, [note["id"]])
    groups, dissolved_notes, refunded2 = await _dissolve_if_needed(conn, ctx.board_id, note["group_id"])
    users = refunded | refunded2
    return _result(ctx, b, f.type, notes=[deleted, *dissolved_notes], groups=groups,
                   votes_by_user=await _votes_for(conn, ctx.board_id, users))


async def note_move(conn: asyncpg.Connection, ctx: Ctx, b: asyncpg.Record, f: p.NoteMove) -> OpResult:
    """Last writer wins under the board lock; the target is re-resolved inside this transaction (EDGE C3)."""
    _require_phase(b, "group")
    note = await conn.fetchrow("SELECT * FROM notes WHERE id = $1 AND board_id = $2", f.note_id, ctx.board_id)
    if note is None:
        raise OpError("not_found", "Note not found")
    if note["deleted"]:
        raise OpError("gone", "That note was deleted")
    onto = None
    if f.onto_note_id is not None:
        if f.onto_note_id == f.note_id:
            raise OpError("invalid", "Can't drop a note onto itself")
        onto = await conn.fetchrow(
            "SELECT * FROM notes WHERE id = $1 AND board_id = $2", f.onto_note_id, ctx.board_id
        )
        if onto is None or onto["deleted"]:
            raise OpError("target_gone", "That note is no longer there")
    target_group_id = onto["group_id"] if onto is not None else f.group_id

    groups, notes = await _lock_rows(
        conn, ctx.board_id, {note["group_id"], target_group_id}, {note["id"]} | ({onto["id"]} if onto else set())
    )
    note = notes[note["id"]]
    old_group_id = note["group_id"]
    changed_notes: list = []
    changed_groups: list = []
    no_longer_top_level: list[UUID] = []

    if target_group_id is not None:
        target = groups.get(target_group_id)
        # EDGE C3: the group may have dissolved in an op that committed just before ours.
        if target is None or target["deleted"]:
            raise OpError("target_gone", "That group no longer exists")
        column_key = target["column_key"]
    elif onto is not None:
        # Dropping onto an ungrouped note creates a group in that note's column, titled after it.
        new_id = f.new_group_id or uuid.uuid4()
        target = await conn.fetchrow(
            """INSERT INTO groups (id, board_id, column_key, title) VALUES ($1, $2, $3, $4)
               ON CONFLICT (id) DO NOTHING RETURNING *""",
            new_id, ctx.board_id, onto["column_key"], _default_group_title(onto["text"]),
        )
        if target is None:
            raise OpError("conflict", "Group id already in use")
        changed_groups.append(target)
        changed_notes.append(
            await conn.fetchrow("UPDATE notes SET group_id = $1 WHERE id = $2 RETURNING *", target["id"], onto["id"])
        )
        no_longer_top_level.append(onto["id"])
        target_group_id = target["id"]
        column_key = target["column_key"]
    else:
        _require_column(b, f.column_key)
        column_key = f.column_key

    moved = await conn.fetchrow(
        "UPDATE notes SET group_id = $1, column_key = $2 WHERE id = $3 RETURNING *",
        target_group_id, column_key, note["id"],
    )
    changed_notes.insert(0, moved)
    if old_group_id is None and target_group_id is not None:
        no_longer_top_level.append(note["id"])
    refunded = await _refund_votes(conn, ctx.board_id, no_longer_top_level)
    if old_group_id is not None and old_group_id != target_group_id:
        dg, dn, refunded2 = await _dissolve_if_needed(conn, ctx.board_id, old_group_id)
        changed_groups += dg
        changed_notes += dn
        refunded |= refunded2
    return _result(ctx, b, f.type, notes=changed_notes, groups=changed_groups,
                   votes_by_user=await _votes_for(conn, ctx.board_id, refunded))


async def group_rename(conn: asyncpg.Connection, ctx: Ctx, b: asyncpg.Record, f: p.GroupRename) -> OpResult:
    _require_phase(b, "group")
    row = await conn.fetchrow(
        "UPDATE groups SET title = $1 WHERE id = $2 AND board_id = $3 AND NOT deleted RETURNING *",
        f.title, f.group_id, ctx.board_id,
    )
    if row is None:
        raise OpError("target_gone", "That group no longer exists")
    return _result(ctx, b, f.type, groups=[row])


# ---------------------------------------------------------------------------------------------- votes


async def _record_op(conn: asyncpg.Connection, ctx: Ctx) -> None:
    # EDGE C5: the op_id is recorded in the same transaction as the vote, so a retry is applied once.
    fresh = await conn.fetchval(
        "INSERT INTO applied_ops (board_id, op_id) VALUES ($1, $2) ON CONFLICT DO NOTHING RETURNING op_id",
        ctx.board_id, ctx.op_id,
    )
    if fresh is None:
        raise Duplicate()


async def _require_top_level(conn: asyncpg.Connection, ctx: Ctx, target_id: UUID) -> None:
    ok = await conn.fetchval(
        """SELECT EXISTS (SELECT 1 FROM notes WHERE id = $1 AND board_id = $2 AND NOT deleted AND group_id IS NULL)
               OR EXISTS (SELECT 1 FROM groups WHERE id = $1 AND board_id = $2 AND NOT deleted)""",
        target_id, ctx.board_id,
    )
    if not ok:
        raise OpError("target_gone", "You can only vote on a note or group that's still on the board")


async def vote_add(conn: asyncpg.Connection, ctx: Ctx, b: asyncpg.Record, f: p.VoteAdd) -> OpResult:
    await _record_op(conn, ctx)
    # EDGE C6: phase read from the locked board row, so a vote behind `vote -> discuss` is rejected whole.
    _require_phase(b, "vote")
    await _require_top_level(conn, ctx, f.target_id)
    # EDGE C4: the budget check and the increment are one conditional UPDATE on the member row, under the
    # board lock. Concurrent votes from the same user can't both pass it.
    used = await conn.fetchval(
        """UPDATE board_members SET votes_used = votes_used + 1
           WHERE board_id = $1 AND user_id = $2 AND votes_used < $3 RETURNING votes_used""",
        ctx.board_id, ctx.user_id, b["vote_budget"],
    )
    if used is None:
        raise OpError("budget_exhausted", f"You've used all {b['vote_budget']} votes")
    await conn.execute(
        """INSERT INTO votes (board_id, user_id, target_id, count) VALUES ($1, $2, $3, 1)
           ON CONFLICT (board_id, user_id, target_id) DO UPDATE SET count = votes.count + 1""",
        ctx.board_id, ctx.user_id, f.target_id,
    )
    return _result(ctx, b, f.type, votes_by_user=await _votes_for(conn, ctx.board_id, [ctx.user_id]))


async def vote_remove(conn: asyncpg.Connection, ctx: Ctx, b: asyncpg.Record, f: p.VoteRemove) -> OpResult:
    await _record_op(conn, ctx)
    _require_phase(b, "vote")
    # Member row before the vote row, same order as vote_add.
    await conn.execute(
        "SELECT 1 FROM board_members WHERE board_id = $1 AND user_id = $2 FOR UPDATE", ctx.board_id, ctx.user_id
    )
    count = await conn.fetchval(
        "SELECT count FROM votes WHERE board_id = $1 AND user_id = $2 AND target_id = $3",
        ctx.board_id, ctx.user_id, f.target_id,
    )
    if not count:
        raise OpError("no_vote", "You have no vote on that item")
    if count == 1:
        await conn.execute(
            "DELETE FROM votes WHERE board_id = $1 AND user_id = $2 AND target_id = $3",
            ctx.board_id, ctx.user_id, f.target_id,
        )
    else:
        await conn.execute(
            "UPDATE votes SET count = count - 1 WHERE board_id = $1 AND user_id = $2 AND target_id = $3",
            ctx.board_id, ctx.user_id, f.target_id,
        )
    # Never below zero: the CHECK (votes_used >= 0) backs this up.
    await conn.execute(
        "UPDATE board_members SET votes_used = votes_used - 1 WHERE board_id = $1 AND user_id = $2",
        ctx.board_id, ctx.user_id,
    )
    return _result(ctx, b, f.type, votes_by_user=await _votes_for(conn, ctx.board_id, [ctx.user_id]))


# ---------------------------------------------------------------------------------------------- facilitator


async def phase_set(conn: asyncpg.Connection, ctx: Ctx, b: asyncpg.Record, f: p.PhaseSet) -> OpResult:
    _require_facilitator(b, ctx)
    current = b["phase"]
    if current == "closed":
        raise OpError("phase_closed", "A closed retro can't be reopened")  # EDGE P7
    i = PHASES.index(current)
    if f.to not in (PHASES[i + 1], PHASES[i - 1] if i > 0 else None):
        raise OpError("invalid", f"Can't go from {current} to {f.to}")
    await conn.execute("UPDATE boards SET phase = $1 WHERE id = $2", f.to, ctx.board_id)
    state = await load_state(conn, ctx.board_id, lock=False)
    assert state is not None
    # EDGE P2: write -> group reveals every note in the same seq as the phase change, via a snapshot.
    return OpResult(board_id=ctx.board_id, seq=b["seq"], kind=f.type, phase=f.to, op_id=ctx.op_id, state=state)


async def budget_set(conn: asyncpg.Connection, ctx: Ctx, b: asyncpg.Record, f: p.BudgetSet) -> OpResult:
    _require_facilitator(b, ctx)
    _require_phase(b, "write", "group")  # only before voting starts
    most = await conn.fetchval("SELECT coalesce(max(votes_used), 0) FROM board_members WHERE board_id = $1",
                               ctx.board_id)
    if f.budget < most:
        raise OpError("invalid", f"Someone has already used {most} votes")
    row = await conn.fetchrow("UPDATE boards SET vote_budget = $1 WHERE id = $2 RETURNING *", f.budget, ctx.board_id)
    return _result(ctx, b, f.type, board=row)


async def timer_start(conn: asyncpg.Connection, ctx: Ctx, b: asyncpg.Record, f: p.TimerStart) -> OpResult:
    _require_facilitator(b, ctx)
    _require_phase(b, "write", "group", "vote", "discuss")
    # DB time, not the server's or a client's clock (PRD §5.4 Timer, EDGE T1/T2).
    row = await conn.fetchrow(
        "UPDATE boards SET timer_ends_at = now() + make_interval(mins => $1) WHERE id = $2 RETURNING *",
        f.minutes, ctx.board_id,
    )
    return _result(ctx, b, f.type, board=row)


async def timer_extend(conn: asyncpg.Connection, ctx: Ctx, b: asyncpg.Record, f: p.TimerExtend) -> OpResult:
    _require_facilitator(b, ctx)
    _require_phase(b, "write", "group", "vote", "discuss")
    if b["timer_ends_at"] is None:
        raise OpError("invalid", "No timer is running")
    row = await conn.fetchrow(
        """UPDATE boards SET timer_ends_at = greatest(timer_ends_at, now()) + interval '1 minute'
           WHERE id = $1 RETURNING *""",
        ctx.board_id,
    )
    return _result(ctx, b, f.type, board=row)


async def timer_cancel(conn: asyncpg.Connection, ctx: Ctx, b: asyncpg.Record, f: p.TimerCancel) -> OpResult:
    _require_facilitator(b, ctx)
    row = await conn.fetchrow("UPDATE boards SET timer_ends_at = NULL WHERE id = $1 RETURNING *", ctx.board_id)
    return _result(ctx, b, f.type, board=row)


async def facilitator_set(conn: asyncpg.Connection, ctx: Ctx, b: asyncpg.Record, f: p.FacilitatorSet) -> OpResult:
    _require_facilitator(b, ctx)  # EDGE C7: re-checked against the facilitator at commit time
    is_member = await conn.fetchval(
        "SELECT EXISTS (SELECT 1 FROM board_members WHERE board_id = $1 AND user_id = $2)", ctx.board_id, f.user_id
    )
    if not is_member:
        raise OpError("not_found", "That person isn't a member of this retro")
    row = await conn.fetchrow(
        "UPDATE boards SET facilitator_id = $1 WHERE id = $2 RETURNING *", f.user_id, ctx.board_id
    )
    return _result(ctx, b, f.type, board=row)


# ---------------------------------------------------------------------------------------------- action items


async def _require_owner_member(conn: asyncpg.Connection, ctx: Ctx, owner_id: UUID | None) -> None:
    if owner_id is None:
        return
    ok = await conn.fetchval(
        "SELECT EXISTS (SELECT 1 FROM board_members WHERE board_id = $1 AND user_id = $2)", ctx.board_id, owner_id
    )
    if not ok:
        raise OpError("not_found", "The owner must be a member of this retro")  # EDGE V4


async def action_create(conn: asyncpg.Connection, ctx: Ctx, b: asyncpg.Record, f: p.ActionCreate) -> OpResult:
    existing = await conn.fetchrow("SELECT * FROM action_items WHERE id = $1", f.action_id)
    if existing is not None:
        if existing["board_id"] == ctx.board_id and existing["created_by"] == ctx.user_id:
            raise Duplicate({"action_items": [present_action(existing)]})  # EDGE I2
        raise OpError("conflict", "Action item id already in use")
    _require_phase(b, "discuss")
    await _require_owner_member(conn, ctx, f.owner_id)
    row = await conn.fetchrow(
        """INSERT INTO action_items (id, board_id, text, owner_id, created_by) VALUES ($1, $2, $3, $4, $5)
           ON CONFLICT (id) DO NOTHING RETURNING *""",
        f.action_id, ctx.board_id, f.text, f.owner_id, ctx.user_id,
    )
    if row is None:
        raise OpError("conflict", "Action item id already in use")
    return _result(ctx, b, f.type, action_items=[row])


async def action_update(conn: asyncpg.Connection, ctx: Ctx, b: asyncpg.Record, f: p.ActionUpdate) -> OpResult:
    fields = f.model_fields_set - {"type", "op_id", "action_id"}
    if not fields:
        raise OpError("invalid", "Nothing to update")
    # A closed retro is read-only except for ticking action items off (PRD §4.1.13, EDGE P6).
    if b["phase"] == "closed" and fields != {"done"}:
        raise OpError("phase_closed", "A closed retro only allows marking action items done")
    _require_phase(b, "discuss", "closed")
    cur = await conn.fetchrow(
        "SELECT * FROM action_items WHERE id = $1 AND board_id = $2 FOR UPDATE", f.action_id, ctx.board_id
    )
    if cur is None:
        raise OpError("not_found", "Action item not found")
    if cur["deleted"]:
        raise OpError("gone", "That action item was removed")
    if "owner_id" in fields:
        await _require_owner_member(conn, ctx, f.owner_id)
    # Text and owner are last-writer-wins (low contention). `done` is an explicit value, so a retried
    # frame converges instead of flipping twice (EDGE I3).
    row = await conn.fetchrow(
        """UPDATE action_items SET text = $2, owner_id = $3, done = $4 WHERE id = $1 RETURNING *""",
        f.action_id,
        f.text if "text" in fields and f.text is not None else cur["text"],
        f.owner_id if "owner_id" in fields else cur["owner_id"],
        f.done if "done" in fields and f.done is not None else cur["done"],
    )
    return _result(ctx, b, f.type, action_items=[row])


Handler = Callable[[asyncpg.Connection, Ctx, asyncpg.Record, Any], Awaitable[OpResult]]

HANDLERS: dict[str, Handler] = {
    "note.create": note_create,
    "note.edit": note_edit,
    "note.move": note_move,
    "note.delete": note_delete,
    "group.rename": group_rename,
    "vote.add": vote_add,
    "vote.remove": vote_remove,
    "phase.set": phase_set,
    "budget.set": budget_set,
    "timer.start": timer_start,
    "timer.extend": timer_extend,
    "timer.cancel": timer_cancel,
    "facilitator.set": facilitator_set,
    "action.create": action_create,
    "action.update": action_update,
}


async def run_op(pool: asyncpg.Pool, ctx: Ctx, frame: Any) -> OpResult:
    """One op = one transaction (EDGE F1). Raises OpError or Duplicate after rolling back."""
    from . import undo  # both import this module
    from .oplog import append

    if frame.type in ("undo", "redo"):
        return await undo.run(pool, ctx, frame)
    handler = HANDLERS[frame.type]
    async with pool.acquire() as conn, conn.transaction():
        board = await bump_seq(conn, ctx.board_id, ctx.user_id)
        if board is None:
            raise OpError("not_found", "Retro not found")
        before = await undo.capture(conn, ctx, frame)
        result = await handler(conn, ctx, board, frame)
        await undo.record(conn, ctx, frame, before, result)  # EDGE U7: also clears this user's redo chain
        await append(conn, result, ctx.user_id)  # EDGE M2: logged and notified in the op's own transaction
        return result
