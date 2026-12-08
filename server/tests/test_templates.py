"""Templates and carry-over: EDGE X1-X5."""

import asyncio
import json
import uuid

from .helpers import advance, new_id

SSC = "builtin:start-stop-continue"


async def _create(user, **body) -> tuple[int, dict]:
    r = await user.http.post("/api/retros", json={"id": new_id(), "title": "Next sprint", **body})
    return r.status_code, r.json()


async def test_x1_ops_only_accept_the_boards_own_columns(team, db):
    _, (a,) = await team.make("ann")
    status, retro = await _create(a, template_id=SSC)
    assert status == 201
    s = await a.joined(retro["id"])
    snap = s.frames[0]
    assert [c["key"] for c in snap["board"]["columns"]] == ["start", "stop", "continue"]
    bad = await s.op("note.create", note_id=new_id(), column_key="went_well", text="wrong board")
    assert bad["type"] == "error" and bad["code"] == "invalid"
    nid = new_id()
    await s.ok("note.create", note_id=nid, column_key="stop", text="right column")
    await advance(s, "group")
    moved = await s.op("note.move", note_id=nid, column_key="ideas")
    assert moved["code"] == "invalid"
    assert await db.fetchval("SELECT column_key FROM notes WHERE id = $1", uuid.UUID(nid)) == "stop"
    assert await db.fetchval("SELECT count(*) FROM notes WHERE board_id = $1", uuid.UUID(retro["id"])) == 1


async def test_x2_carry_over_copies_unfinished_items_and_members_atomically(team, db):
    old, (a, b) = await team.make("ann", "ben")
    s = await a.joined(old)
    await advance(s, "group", "vote", "discuss")
    open_items = [new_id() for _ in range(5)]
    for i, act in enumerate(open_items):
        await s.ok("action.create", action_id=act, text=f"todo {i}", owner_id=b.id)
    done = new_id()
    await s.ok("action.create", action_id=done, text="already done")
    await s.ok("action.update", action_id=done, done=True)

    # Tick items off on the old board while the new retro is being created: the copy sees one consistent seq.
    async def tick() -> None:
        for act in open_items[:3]:
            await s.op("action.update", action_id=act, done=True)

    (status, retro), _ = await asyncio.gather(_create(a, carry_from=old), tick())
    assert status == 201
    new = uuid.UUID(retro["id"])
    copied = await db.fetch("SELECT text, owner_id, done, carried_from FROM action_items WHERE board_id = $1", new)
    still_open = await db.fetch(
        "SELECT text FROM action_items WHERE board_id = $1 AND NOT done", uuid.UUID(old)
    )
    assert retro["carried"] == len(copied)
    assert len(copied) >= len(still_open)  # nothing finished before the copy was taken got lost
    assert {r["text"] for r in copied} <= {f"todo {i}" for i in range(5)}  # never the done one
    assert all(r["owner_id"] == uuid.UUID(b.id) and not r["done"] and str(r["carried_from"]) == old for r in copied)
    members = {r["user_id"] for r in await db.fetch("SELECT user_id FROM board_members WHERE board_id = $1", new)}
    assert members == {uuid.UUID(a.id), uuid.UUID(b.id)}
    sb = await b.joined(retro["id"])  # ben can open it straight away
    items = sb.frames[0]["action_items"]
    assert {i["carried_from_title"] for i in items} == {"Sprint 1"}


async def test_x3_carry_from_a_retro_you_are_not_in_is_404_and_creates_nothing(team, db):
    theirs, _ = await team.make("ann", "ben")  # ann's retro; cat is not invited to it
    _, users = await team.make("cat")
    cat = users[-1]
    status, _ = await _create(cat, carry_from=theirs)
    assert status == 404
    assert await db.fetchval("SELECT count(*) FROM boards WHERE created_by = $1", uuid.UUID(cat.id)) == 0


async def test_x4_template_validation(team):
    _, (a,) = await team.make("ann")

    async def make(columns) -> int:
        r = await a.http.post("/api/templates", json={"id": new_id(), "name": "Mine", "columns": columns})
        return r.status_code

    col = {"key": "a", "label": "A", "color": "green"}
    assert await make([]) == 422
    assert await make([{**col, "key": f"k{i}"} for i in range(7)]) == 422
    assert await make([col, col]) == 422  # duplicate key
    assert await make([{**col, "key": "Bad Key"}]) == 422
    assert await make([{**col, "label": "x" * 41}]) == 422
    assert await make([{**col, "color": "#ff0000"}]) == 422
    assert await make([{**col, "key": "k" * 24, "label": "x" * 40}]) == 201
    assert (await _create(a, template_id=SSC, columns=[col]))[0] == 422
    assert (await _create(a, template_id="builtin:nope"))[0] == 404
    # A saved template is listed after the built-ins and usable for a new retro.
    tid = new_id()
    r = await a.http.post("/api/templates", json={"id": tid, "name": "Two", "columns": [col, {**col, "key": "b"}]})
    assert r.status_code == 201
    listed = (await a.http.get("/api/templates")).json()
    assert listed[-1]["id"] == tid and any(t["builtin"] for t in listed)
    assert (await _create(a, template_id=tid))[0] == 201


async def test_x5_boards_from_before_templates_get_the_default_columns(team, db):
    board, (a,) = await team.make("ann")
    await db.execute("UPDATE boards SET columns = DEFAULT WHERE id = $1", uuid.UUID(board))
    raw = await db.fetchval("SELECT columns FROM boards WHERE id = $1", uuid.UUID(board))
    assert [c["key"] for c in json.loads(raw)] == ["went_well", "to_improve", "ideas"]
    s = await a.joined(board)
    assert [c["label"] for c in s.frames[0]["board"]["columns"]] == ["Went well", "To improve", "Ideas"]
    # The old fixed-column CHECKs are gone; only the key format is enforced in the database.
    rows = await db.fetch("SELECT conname FROM pg_constraint WHERE conname LIKE '%column_key%'")
    names = {r["conname"] for r in rows}
    assert names == {"notes_column_key_format", "groups_column_key_format"}
