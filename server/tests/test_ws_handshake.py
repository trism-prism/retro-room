"""EDGE W1: handshake rejection happens before the room is joined; no data frame is ever sent."""

from .helpers import User


async def _rejected(sock) -> None:
    code = await sock.wait_closed()
    assert code == 1008
    assert sock.frames == []  # no snapshot, no presence: nothing leaked before the close


async def test_member_gets_snapshot_first(team):
    board, (alice,) = await team.make("alice")
    sock = await alice.ws(board)
    first = await sock.wait_for(lambda f: True)
    assert first["type"] == "snapshot"
    assert first["board"]["id"] == board


async def test_no_session_is_rejected(team):
    board, (alice,) = await team.make("alice")
    await _rejected(await alice.ws(board, token=""))


async def test_invalid_session_is_rejected(team):
    board, (alice,) = await team.make("alice")
    await _rejected(await alice.ws(board, token="not-a-real-token"))


async def test_foreign_origin_is_rejected(team):
    board, (alice,) = await team.make("alice")
    await _rejected(await alice.ws(board, origin="http://evil.example"))


async def test_missing_origin_is_rejected(team):
    board, (alice,) = await team.make("alice")
    await _rejected(await alice.ws(board, origin=None))


async def test_non_member_is_rejected(team, live_server):
    board, _ = await team.make("alice")
    mallory = await User(live_server, "mallory").signup()
    team.users.append(mallory)
    await _rejected(await mallory.ws(board))


async def test_unknown_board_is_rejected(team):
    _, (alice,) = await team.make("alice")
    await _rejected(await alice.ws("00000000-0000-0000-0000-000000000000"))
    await _rejected(await alice.ws("not-a-uuid"))
