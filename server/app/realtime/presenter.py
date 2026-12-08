"""Per-recipient serialization (PRD §5.5). Every note and group that leaves the server passes through here.

`present_note` is the only function that decides whether a viewer may see a note's text. Snapshots, op
broadcasts and error `current` payloads all call it; nothing else serializes a note row.
"""

import json
from collections.abc import Iterable, Mapping
from typing import Any
from uuid import UUID

Row = Mapping[str, Any]

TOTALS_VISIBLE_PHASES = frozenset({"discuss", "closed"})


def present_note(note: Row, viewer_id: UUID, phase: str) -> dict:
    if note["deleted"]:
        return {"id": note["id"], "deleted": True}
    base = {
        "id": note["id"],
        "column_key": note["column_key"],
        "author_id": note["author_id"],
        "group_id": note["group_id"],
        "created_at": note["created_at"],
    }
    if phase == "write" and note["author_id"] != viewer_id:
        # EDGE P1: no text, no length, no version (an edit count would leak activity) for other people's notes.
        base["placeholder"] = True
        return base
    base["text"] = note["text"]
    base["version"] = note["version"]
    return base


def present_group(group: Row, phase: str) -> dict:
    if group["deleted"]:
        return {"id": group["id"], "deleted": True}
    out = {
        "id": group["id"],
        "column_key": group["column_key"],
        "created_at": group["created_at"],
    }
    # EDGE P1: a group's default title is its first note's text, so it is hidden while writing too
    # (reachable only after the facilitator steps back from `group` to `write`).
    if phase == "write":
        out["placeholder"] = True
    else:
        out["title"] = group["title"]
    return out


def present_board(board: Row) -> dict:
    return {
        "id": board["id"],
        "title": board["title"],
        "phase": board["phase"],
        "facilitator_id": board["facilitator_id"],
        "vote_budget": board["vote_budget"],
        "timer_ends_at": board["timer_ends_at"],
        "columns": json.loads(cols) if isinstance(cols := board["columns"], str) else cols,  # EDGE X5
    }


def present_member(m: Row) -> dict:
    # votes_used is deliberately absent: other people's voting activity is hidden until discuss (EDGE P3).
    return {"user_id": m["user_id"], "username": str(m["username"])}


def present_action(a: Row) -> dict:
    if a.get("deleted"):
        return {"id": a["id"], "deleted": True}  # an undone action.create (EDGE U2)
    return {
        "id": a["id"],
        "text": a["text"],
        "owner_id": a["owner_id"],
        "done": a["done"],
        "created_by": a["created_by"],
        "carried_from": a.get("carried_from"),
        "carried_from_title": a.get("carried_from_title"),
        "created_at": a["created_at"],
    }


def my_votes(vote_rows: Iterable[Row], viewer_id: UUID) -> dict[str, int]:
    return {str(v["target_id"]): v["count"] for v in vote_rows if v["user_id"] == viewer_id}


def vote_totals(vote_rows: Iterable[Row], phase: str) -> dict[str, int] | None:
    # EDGE P3: totals exist only from discuss on; before that each viewer sees only their own votes.
    if phase not in TOTALS_VISIBLE_PHASES:
        return None
    totals: dict[str, int] = {}
    for v in vote_rows:
        key = str(v["target_id"])
        totals[key] = totals.get(key, 0) + v["count"]
    return totals
