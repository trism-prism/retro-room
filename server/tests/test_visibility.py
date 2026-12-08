"""EDGE P1/P2: private writing. No frame of any kind carries another user's note text during `write`."""

from .helpers import advance, new_id


async def test_no_text_leaks_during_write_then_reveal(team):
    board, (alice, bob) = await team.make("alice", "bob")
    a = await alice.joined(board)
    b = await bob.joined(board)
    note = new_id()
    await a.ok("note.create", note_id=note, column_key="to_improve", text="SECRET-alpha")
    await a.ok("note.edit", note_id=note, text="SECRET-beta", expected_version=1)

    # Broadcasts Bob received for Alice's ops are placeholders without text or length.
    seen = await b.wait_for(lambda f: f["type"] == "op" and f["kind"] == "note.edit")
    assert seen["changes"]["notes"][0] == {
        "id": note, "column_key": "to_improve", "author_id": alice.id, "group_id": None,
        "created_at": seen["changes"]["notes"][0]["created_at"], "placeholder": True,
    }
    # An error reply's `current` payload goes through the same filter.
    err = await b.op("note.edit", note_id=note, text="mine now", expected_version=2)
    assert err["code"] == "forbidden"
    assert "text" not in err["current"]["notes"][0]
    # A fresh snapshot is filtered too.
    b2 = await bob.joined(board)
    snap = b2.frames[0]
    assert snap["notes"][0]["placeholder"] is True

    for sock in (b, b2):
        assert not any("SECRET" in raw for raw in sock.raw), "note text leaked to a non-author during write"
    # The author does see their own text.
    assert any("SECRET-beta" in raw for raw in a.raw)

    # EDGE P2: write -> group reveals everything in one seq, as a per-recipient snapshot.
    phase = await advance(a, "group")
    reveal = await b.wait_for(lambda f: f["type"] == "snapshot" and f["seq"] == phase["seq"])
    assert reveal["board"]["phase"] == "group"
    assert reveal["notes"][0]["text"] == "SECRET-beta"
