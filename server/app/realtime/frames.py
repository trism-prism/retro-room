"""Outbound frames, rendered per recipient. Notes and groups only ever go through presenter.present_*."""

from typing import Any
from uuid import UUID

from .ops import BoardState, OpResult
from .presenter import (
    my_votes,
    present_action,
    present_board,
    present_group,
    present_member,
    present_note,
    vote_totals,
)


def render_snapshot(
    state: BoardState, viewer_id: UUID, viewer_name: str, presence: list[dict], op_id: UUID | None = None
) -> dict[str, Any]:
    phase = state.board["phase"]
    frame: dict[str, Any] = {
        "type": "snapshot",
        "seq": state.board["seq"],
        "server_now": state.server_now,
        "me": {"user_id": viewer_id, "username": viewer_name},
        "board": present_board(state.board),
        "members": [present_member(m) for m in state.members],
        "notes": [present_note(n, viewer_id, phase) for n in state.notes],
        "groups": [present_group(g, phase) for g in state.groups],
        "my_votes": my_votes(state.votes, viewer_id),
        "vote_totals": vote_totals(state.votes, phase),
        "action_items": [present_action(a) for a in state.action_items],
        "presence": presence,
    }
    if op_id is not None:
        frame["op_id"] = op_id
    return frame


def render_op(result: OpResult, viewer_id: UUID, *, is_origin: bool) -> dict[str, Any]:
    changes: dict[str, Any] = {}
    if result.notes:
        changes["notes"] = [present_note(n, viewer_id, result.phase) for n in result.notes]
    if result.groups:
        changes["groups"] = [present_group(g, result.phase) for g in result.groups]
    if result.board is not None:
        changes["board"] = present_board(result.board)
    if result.members is not None:
        changes["members"] = [present_member(m) for m in result.members]
    if result.action_items:
        changes["action_items"] = [present_action(a) for a in result.action_items]
    if viewer_id in result.votes_by_user:  # EDGE P3: only your own votes
        changes["my_votes"] = my_votes(result.votes_by_user[viewer_id], viewer_id)
    frame: dict[str, Any] = {"type": "op", "seq": result.seq, "kind": result.kind, "changes": changes}
    if is_origin and result.op_id is not None:
        frame["op_id"] = result.op_id
    return frame
