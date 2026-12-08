"""Inbound WebSocket frames: a Pydantic discriminated union on `type` (PRD §5.6, EDGE W2).

`extra="forbid"` rejects server-owned fields (seq, author_id, version, ...) and `strict=True` stops type
coercion ("3" is not an int). Limits mirror the DB CHECKs (EDGE V2).
"""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter

MAX_FRAME_BYTES = 16 * 1024

# Which keys exist depends on the board's template; ops check membership under the board lock (EDGE X1).
ColumnKey = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{1,24}$")]
Phase = Literal["write", "group", "vote", "discuss", "closed"]
NoteText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=280)]
GroupTitle = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
ActionText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=280)]
# UUIDs arrive as JSON strings; strict mode would refuse them, so this one field type is lax.
Id = Annotated[UUID, Field(strict=False)]


class _Frame(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class _Op(_Frame):
    op_id: Id


class NoteCreate(_Op):
    type: Literal["note.create"]
    note_id: Id
    column_key: ColumnKey
    text: NoteText


class NoteEdit(_Op):
    type: Literal["note.edit"]
    note_id: Id
    text: NoteText
    expected_version: Annotated[int, Field(ge=1, le=2_000_000_000)]


class NoteMove(_Op):
    type: Literal["note.move"]
    note_id: Id
    column_key: ColumnKey
    group_id: Id | None = None
    onto_note_id: Id | None = None
    new_group_id: Id | None = None  # client-generated id for the group created by a note-on-note drop


class NoteDelete(_Op):
    type: Literal["note.delete"]
    note_id: Id


class GroupRename(_Op):
    type: Literal["group.rename"]
    group_id: Id
    title: GroupTitle


class VoteAdd(_Op):
    type: Literal["vote.add"]
    target_id: Id


class VoteRemove(_Op):
    type: Literal["vote.remove"]
    target_id: Id


class PhaseSet(_Op):
    type: Literal["phase.set"]
    to: Phase


class BudgetSet(_Op):
    type: Literal["budget.set"]
    budget: Annotated[int, Field(ge=1, le=10)]  # EDGE V5


class TimerStart(_Op):
    type: Literal["timer.start"]
    minutes: Annotated[int, Field(ge=1, le=30)]  # EDGE V5


class TimerExtend(_Op):
    type: Literal["timer.extend"]


class TimerCancel(_Op):
    type: Literal["timer.cancel"]


class FacilitatorSet(_Op):
    type: Literal["facilitator.set"]
    user_id: Id


class ActionCreate(_Op):
    type: Literal["action.create"]
    action_id: Id
    text: ActionText
    owner_id: Id | None = None


class ActionUpdate(_Op):
    type: Literal["action.update"]
    action_id: Id
    text: ActionText | None = None
    owner_id: Id | None = None  # present-and-null clears the owner; absent leaves it unchanged
    done: bool | None = None


class Undo(_Op):
    type: Literal["undo"]  # EDGE U1-U7: undo this user's latest undoable op on this board


class Redo(_Op):
    type: Literal["redo"]


class Resync(_Frame):
    type: Literal["resync"]


class Ping(_Frame):
    type: Literal["ping"]


Inbound = Annotated[
    NoteCreate | NoteEdit | NoteMove | NoteDelete | GroupRename | VoteAdd | VoteRemove | PhaseSet | BudgetSet
    | TimerStart | TimerExtend | TimerCancel | FacilitatorSet | ActionCreate | ActionUpdate | Undo | Redo | Resync
    | Ping,
    Field(discriminator="type"),
]

inbound_adapter: TypeAdapter[Inbound] = TypeAdapter(Inbound)
