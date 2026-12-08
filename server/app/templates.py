"""Retro templates: a board's columns are data, chosen when it is created (PRD §4.3, EDGE X1-X5)."""

import json
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from .auth import PoolDep, UserDep

router = APIRouter(prefix="/api/templates", tags=["templates"])

# Named colors from a fixed palette (defined per theme in the client's CSS), never free-form hex: every column
# keeps readable contrast in both themes.
Color = Literal["green", "orange", "purple", "blue", "red", "teal"]
ColumnKey = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{1,24}$")]
MAX_COLUMNS = 6


class Column(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    key: ColumnKey
    label: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
    color: Color


Columns = Annotated[list[Column], Field(min_length=1, max_length=MAX_COLUMNS)]


def check_unique_keys(columns: list[Column]) -> list[Column]:
    keys = [c.key for c in columns]
    if len(set(keys)) != len(keys):
        raise ValueError("column keys must be unique")  # EDGE X4
    return columns


def _cols(*spec: tuple[str, str, str]) -> list[Column]:
    return [Column(key=k, label=label, color=c) for k, label, c in spec]


DEFAULT_TEMPLATE = "builtin:went-well"
BUILTINS: dict[str, tuple[str, list[Column]]] = {
    DEFAULT_TEMPLATE: (
        "Went well / To improve / Ideas",
        _cols(("went_well", "Went well", "green"), ("to_improve", "To improve", "orange"),
              ("ideas", "Ideas", "purple")),
    ),
    "builtin:start-stop-continue": (
        "Start / Stop / Continue",
        _cols(("start", "Start", "green"), ("stop", "Stop", "red"), ("continue", "Continue", "blue")),
    ),
    "builtin:mad-sad-glad": (
        "Mad / Sad / Glad",
        _cols(("mad", "Mad", "red"), ("sad", "Sad", "blue"), ("glad", "Glad", "green")),
    ),
    "builtin:4ls": (
        "4 Ls",
        _cols(("liked", "Liked", "green"), ("learned", "Learned", "blue"), ("lacked", "Lacked", "orange"),
              ("longed_for", "Longed for", "purple")),
    ),
}


def columns_json(columns: list[Column]) -> str:
    return json.dumps([c.model_dump() for c in columns])


def _template_json(id_: str, name: str, columns: list, builtin: bool) -> dict:
    return {"id": id_, "name": name, "columns": columns, "builtin": builtin}


class TemplateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID  # client-generated (EDGE I2)
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
    columns: Columns

    @field_validator("columns")
    @classmethod
    def _unique(cls, v: list[Column]) -> list[Column]:
        return check_unique_keys(v)


@router.get("")
async def list_templates(user: UserDep, pool: PoolDep) -> list[dict]:
    rows = await pool.fetch(
        "SELECT id, name, columns FROM templates WHERE owner_id = $1 ORDER BY created_at, id", user.id
    )
    builtins = [_template_json(k, name, [c.model_dump() for c in cols], True) for k, (name, cols) in BUILTINS.items()]
    mine = [_template_json(str(r["id"]), r["name"], json.loads(r["columns"]), False) for r in rows]
    return builtins + mine


@router.post("", status_code=201)
async def create_template(body: TemplateIn, user: UserDep, pool: PoolDep) -> dict:
    row = await pool.fetchrow(
        """INSERT INTO templates (id, owner_id, name, columns) VALUES ($1, $2, $3, $4::jsonb)
           ON CONFLICT (id) DO NOTHING RETURNING id""",
        body.id, user.id, body.name, columns_json(body.columns),
    )
    if row is None:
        existing = await pool.fetchrow("SELECT owner_id FROM templates WHERE id = $1", body.id)
        if existing is None or existing["owner_id"] != user.id:
            raise HTTPException(409, "Template id already in use")
    return _template_json(str(body.id), body.name, [c.model_dump() for c in body.columns], False)


@router.delete("/{template_id}", status_code=204)
async def delete_template(template_id: UUID, user: UserDep, pool: PoolDep) -> None:
    await pool.execute("DELETE FROM templates WHERE id = $1 AND owner_id = $2", template_id, user.id)


async def resolve(pool: PoolDep, user_id: UUID, template_id: str) -> list[Column]:
    """The columns of a built-in or one of the caller's own templates; 404 otherwise."""
    if template_id in BUILTINS:
        return BUILTINS[template_id][1]
    try:
        tid = UUID(template_id)
    except ValueError:
        raise HTTPException(404, "Template not found") from None
    raw = await pool.fetchval("SELECT columns FROM templates WHERE id = $1 AND owner_id = $2", tid, user_id)
    if raw is None:
        raise HTTPException(404, "Template not found")
    return [Column(**c) for c in json.loads(raw)]
