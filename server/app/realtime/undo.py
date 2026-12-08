"""Per-user undo/redo (PRD §4.3, EDGE U1-U7).

Each undoable op records one `undo_steps` row in its own transaction: an `undo` spec and a `redo` spec. A spec is
an op plus a compare-and-set precondition describing what the entity must still look like ("note X is at
version 4", "the group is still titled 'Infra'"). Undo and redo are ordinary ops:
- one transaction starting with the board seq bump, so they serialize with everything else (EDGE U4, C9)
- logged and fanned out like any op (EDGE M2)
- applied through the normal handlers, so phase gates, budgets and tombstones still apply (EDGE U3, U5, U6)

If the precondition fails, someone else changed the entity since: the undo is refused with `conflict` and
nothing changes (EDGE U1, the owner's rule: never overwrite another person's later change). A refused step is
consumed in a separate small transaction after the rollback, so the next undo moves on to the step before it.

Not undoable: facilitator controls (phase, budget, timer, handoff). Rewinding a phase is its own op (EDGE U7).
"""

from __future__ import annotations

import json
import uuid
from typing import Any
from uuid import UUID

import asyncpg

from . import protocol as p
from .oplog import append, encode_value, json_hook
from .ops import (
    MAX_LIVE_NOTES,
    Ctx,
    OpError,
    OpResult,
    _record_op,
    _require_phase,
    _result,
    action_update,
    bump_seq,
    group_rename,
    note_delete,
    note_edit,
    note_move,
    vote_add,
    vote_remove,
)

UNDOABLE = {
    "note.create", "note.edit", "note.delete", "note.move", "group.rename",
    "vote.add", "vote.remove", "action.create", "action.update",
}
MAX_STEPS = 100  # per member per board; older steps fall off the bottom of the stack
ACTION_FIELDS = ("text", "owner_id", "done")


def _changed_elsewhere(what: str) -> OpError:
    return OpError("conflict", f"Couldn't undo: {what} was changed by someone else since")


# ------------------------------------------------------------------------------------------ recording


async def capture(conn: asyncpg.Connection, ctx: Ctx, frame: Any) -> asyncpg.Record | None:
    """The row an op is about to change, read under the board lock (so it can't move before the handler runs)."""
    if frame.type in ("note.edit", "note.delete", "note.move"):
        return await conn.fetchrow("SELECT * FROM notes WHERE id = $1 AND board_id = $2", frame.note_id, ctx.board_id)
    if frame.type == "group.rename":
        return await conn.fetchrow(
            "SELECT * FROM groups WHERE id = $1 AND board_id = $2", frame.group_id, ctx.board_id
        )
    if frame.type == "action.update":
        return await conn.fetchrow(
            "SELECT * FROM action_items WHERE id = $1 AND board_id = $2", frame.action_id, ctx.board_id
        )
    return None


def _specs(frame: Any, before: asyncpg.Record | None, result: OpResult) -> tuple[dict, dict] | None:
    t = frame.type
    # Preconditions compare values, not version numbers: undo and redo themselves bump the version, so a
    # version recorded at op time would no longer match after the user's own edit -> undo -> redo -> undo.
    if t == "note.create":
        return ({"op": "note.delete", "note_id": frame.note_id},
                {"op": "note.restore", "note_id": frame.note_id})
    if t == "note.edit":
        new = result.notes[0]["text"]
        return ({"op": "note.edit", "note_id": frame.note_id, "text": before["text"], "expect_text": new},
                {"op": "note.edit", "note_id": frame.note_id, "text": new, "expect_text": before["text"]})
    if t == "note.delete":
        return ({"op": "note.restore", "note_id": frame.note_id},
                {"op": "note.delete", "note_id": frame.note_id})
    if t == "note.move":
        after = result.notes[0]
        was = {"column_key": before["column_key"], "group_id": before["group_id"]}
        now = {"column_key": after["column_key"], "group_id": after["group_id"]}
        back = {"note_id": frame.note_id, **was}
        # Redo replays the original drop (a note-on-note drop makes a fresh group again).
        again = {"note_id": frame.note_id, "column_key": frame.column_key, "group_id": frame.group_id,
                 "onto_note_id": frame.onto_note_id}
        return ({"op": "note.move", "expect": now, "frame": back},
                {"op": "note.move", "expect": was, "frame": again})
    if t == "group.rename":
        title = result.groups[0]["title"]
        return ({"op": "group.rename", "group_id": frame.group_id, "title": before["title"], "expect_title": title},
                {"op": "group.rename", "group_id": frame.group_id, "title": title, "expect_title": before["title"]})
    if t in ("vote.add", "vote.remove"):
        other = "vote.remove" if t == "vote.add" else "vote.add"
        return {"op": other, "target_id": frame.target_id}, {"op": t, "target_id": frame.target_id}
    if t == "action.create":
        row = result.action_items[0]
        expect = {k: row[k] for k in ACTION_FIELDS}
        return ({"op": "action.delete", "action_id": frame.action_id, "expect": expect},
                {"op": "action.restore", "action_id": frame.action_id})
    if t == "action.update":
        after = result.action_items[0]
        changed = [k for k in ACTION_FIELDS if k in frame.model_fields_set]
        old = {k: before[k] for k in changed}
        new = {k: after[k] for k in changed}
        return ({"op": "action.update", "action_id": frame.action_id, "fields": old, "expect": new},
                {"op": "action.update", "action_id": frame.action_id, "fields": new, "expect": old})
    return None


async def record(conn: asyncpg.Connection, ctx: Ctx, frame: Any, before: asyncpg.Record | None,
                 result: OpResult) -> None:
    if frame.type not in UNDOABLE:
        return
    specs = _specs(frame, before, result)
    if specs is None:
        return
    # EDGE U7: a new op starts a new future; whatever could have been redone is gone.
    await conn.execute(
        "DELETE FROM undo_steps WHERE board_id = $1 AND user_id = $2 AND undone", ctx.board_id, ctx.user_id
    )
    await conn.execute(
        "INSERT INTO undo_steps (board_id, user_id, undo, redo) VALUES ($1, $2, $3::jsonb, $4::jsonb)",
        ctx.board_id, ctx.user_id, json.dumps(encode_value(specs[0])), json.dumps(encode_value(specs[1])),
    )
    await conn.execute(
        """DELETE FROM undo_steps WHERE id IN (
               SELECT id FROM undo_steps WHERE board_id = $1 AND user_id = $2 ORDER BY id DESC OFFSET $3)""",
        ctx.board_id, ctx.user_id, MAX_STEPS,
    )


async def depth(pool: asyncpg.Pool, board_id: UUID, user_id: UUID) -> dict[str, int]:
    row = await pool.fetchrow(
        """SELECT count(*) FILTER (WHERE NOT undone) AS undo, count(*) FILTER (WHERE undone) AS redo
           FROM undo_steps WHERE board_id = $1 AND user_id = $2""",
        board_id, user_id,
    )
    return {"undo": row["undo"], "redo": row["redo"]}


# ------------------------------------------------------------------------------------------ applying


def _frame(type_: str, op_id: UUID, **fields: Any) -> Any:
    return p.inbound_adapter.validate_python({"type": type_, "op_id": op_id, **fields})


async def _apply(conn: asyncpg.Connection, ctx: Ctx, b: asyncpg.Record, spec: dict) -> OpResult:
    """Check the spec's precondition, then run it through the normal handler (or a tombstone flip)."""
    # Handlers that record their own op_id (votes, EDGE C5) get a derived one, so they can't collide with
    # the undo frame's op_id, which is recorded in applied_ops for idempotency.
    inner = Ctx(ctx.board_id, ctx.user_id, uuid.uuid5(ctx.op_id, "undo-inner"))
    op = spec["op"]

    if op in ("note.delete", "note.restore"):
        note = await conn.fetchrow(
            "SELECT * FROM notes WHERE id = $1 AND board_id = $2 FOR UPDATE", spec["note_id"], ctx.board_id
        )
        if note is None:
            raise OpError("not_found", "Note not found")
        if note["deleted"] != (op == "note.restore"):  # deleted or restored by someone else since
            raise _changed_elsewhere("that note")
        if op == "note.delete":
            return await note_delete(conn, inner, b, _frame(op, inner.op_id, note_id=note["id"]))
        _require_phase(b, "write")
        live = await conn.fetchval("SELECT count(*) FROM notes WHERE board_id = $1 AND NOT deleted", ctx.board_id)
        if live >= MAX_LIVE_NOTES:
            raise OpError("limit", f"A retro can hold at most {MAX_LIVE_NOTES} notes")
        row = await conn.fetchrow("UPDATE notes SET deleted = false WHERE id = $1 RETURNING *", note["id"])
        return _result(ctx, b, "note.restore", notes=[row])

    if op == "note.edit":
        note = await conn.fetchrow(
            "SELECT * FROM notes WHERE id = $1 AND board_id = $2 FOR UPDATE", spec["note_id"], ctx.board_id
        )
        if note is None:
            raise OpError("not_found", "Note not found")
        if note["deleted"]:
            raise OpError("gone", "That note was deleted")
        if note["text"] != spec["expect_text"]:
            raise _changed_elsewhere("that note")
        # The edit handler still runs its own compare-and-set and phase/author checks (EDGE C2, U3).
        return await note_edit(conn, inner, b, _frame(
            op, inner.op_id, note_id=note["id"], text=spec["text"], expected_version=note["version"]
        ))

    if op == "note.move":
        note = await conn.fetchrow(
            "SELECT * FROM notes WHERE id = $1 AND board_id = $2", spec["frame"]["note_id"], ctx.board_id
        )
        if note is None:
            raise OpError("not_found", "Note not found")
        if note["deleted"]:
            raise OpError("gone", "That note was deleted")
        here = {"column_key": note["column_key"], "group_id": note["group_id"]}
        if here != spec["expect"]:
            raise _changed_elsewhere("that note's place")
        fields = {k: v for k, v in spec["frame"].items() if v is not None}
        if fields.get("onto_note_id"):
            fields["new_group_id"] = uuid.uuid4()
        return await note_move(conn, inner, b, _frame(op, inner.op_id, **fields))  # EDGE U5: target_gone

    if op == "group.rename":
        group = await conn.fetchrow(
            "SELECT * FROM groups WHERE id = $1 AND board_id = $2", spec["group_id"], ctx.board_id
        )
        if group is None or group["deleted"]:
            raise OpError("target_gone", "That group no longer exists")
        if group["title"] != spec["expect_title"]:
            raise _changed_elsewhere("that group's title")
        return await group_rename(conn, inner, b, _frame(op, inner.op_id, group_id=group["id"], title=spec["title"]))

    if op in ("vote.add", "vote.remove"):  # EDGE U6: the normal budget and phase checks
        handler = vote_add if op == "vote.add" else vote_remove
        return await handler(conn, inner, b, _frame(op, inner.op_id, target_id=spec["target_id"]))

    if op in ("action.delete", "action.restore", "action.update"):
        item = await conn.fetchrow(
            "SELECT * FROM action_items WHERE id = $1 AND board_id = $2 FOR UPDATE", spec["action_id"], ctx.board_id
        )
        if item is None:
            raise OpError("not_found", "Action item not found")
        if op == "action.restore":
            if not item["deleted"]:
                raise _changed_elsewhere("that action item")
        else:
            if item["deleted"]:
                raise OpError("gone", "That action item was removed")
            if any(item[k] != v for k, v in spec["expect"].items()):
                raise _changed_elsewhere("that action item")
        if op == "action.update":
            return await action_update(conn, inner, b, _frame(op, inner.op_id, action_id=item["id"], **spec["fields"]))
        _require_phase(b, "discuss")
        row = await conn.fetchrow(
            "UPDATE action_items SET deleted = $2 WHERE id = $1 RETURNING *", item["id"], op == "action.delete"
        )
        return _result(ctx, b, op, action_items=[row])

    raise OpError("internal", f"Unknown undo step {op}")


async def run(pool: asyncpg.Pool, ctx: Ctx, frame: Any) -> OpResult:
    """`undo` / `redo`: one transaction, like every op. A refusal rolls back, then consumes the step."""
    undoing = frame.type == "undo"
    refused_step: int | None = None
    try:
        async with pool.acquire() as conn, conn.transaction():
            b = await bump_seq(conn, ctx.board_id, ctx.user_id)
            if b is None:
                raise OpError("not_found", "Retro not found")
            await _record_op(conn, ctx)  # a retried undo frame (same op_id) undoes once (EDGE C5, U4)
            # The board lock already serializes this user's tabs (EDGE U4); FOR UPDATE states the intent.
            step = await conn.fetchrow(
                f"""SELECT * FROM undo_steps WHERE board_id = $1 AND user_id = $2 AND undone = $3
                    ORDER BY id {'DESC' if undoing else 'ASC'} LIMIT 1 FOR UPDATE""",
                ctx.board_id, ctx.user_id, not undoing,
            )
            if step is None:
                raise OpError("empty", "Nothing to undo" if undoing else "Nothing to redo")
            spec = json.loads(step["undo" if undoing else "redo"], object_hook=json_hook)
            try:
                result = await _apply(conn, ctx, b, spec)
            except OpError:
                refused_step = step["id"]
                raise
            await conn.execute("UPDATE undo_steps SET undone = $2 WHERE id = $1", step["id"], undoing)
            result.kind = frame.type
            result.op_id = ctx.op_id  # the undo frame's sender gets the confirmation (EDGE W9)
            await append(conn, result, ctx.user_id)
            return result
    except OpError:
        if refused_step is not None:
            await _consume(pool, ctx, refused_step, undoing)
        raise


async def _consume(pool: asyncpg.Pool, ctx: Ctx, step_id: int, undoing: bool) -> None:
    """Drop a refused step (EDGE U1). Private to this user, so no seq: nobody else's view changes. A refused
    redo also drops the rest of the redo chain, which was built on top of it."""
    if undoing:
        await pool.execute("DELETE FROM undo_steps WHERE id = $1 AND NOT undone", step_id)
    else:
        await pool.execute(
            "DELETE FROM undo_steps WHERE board_id = $1 AND user_id = $2 AND undone AND id >= $3",
            ctx.board_id, ctx.user_id, step_id,
        )
