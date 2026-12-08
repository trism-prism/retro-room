"""Test clients: an HTTP client per user and a recording WebSocket wrapper."""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from collections.abc import Callable
from typing import Any

import httpx
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

ORIGIN = "http://localhost:5173"
PASSWORD = "correct horse battery"


class Sock:
    """Records every frame (raw text too, for leak checks) and the close code."""

    def __init__(self, ws: ClientConnection) -> None:
        self.ws = ws
        self.raw: list[str] = []
        self.frames: list[dict] = []
        self.close_code: int | None = None
        self._changed = asyncio.Event()
        self._task = asyncio.create_task(self._read())

    async def _read(self) -> None:
        try:
            async for msg in self.ws:
                assert isinstance(msg, str)
                self.raw.append(msg)
                self.frames.append(json.loads(msg))
                self._changed.set()
        except ConnectionClosed:
            pass
        finally:
            self.close_code = self.ws.close_code or 1006
            self._changed.set()

    async def send_raw(self, text: str) -> None:
        await self.ws.send(text)

    async def send(self, type_: str, **fields: Any) -> str:
        op_id = str(uuid.uuid4())
        frame = {"type": type_, "op_id": op_id, **{k: (str(v) if isinstance(v, uuid.UUID) else v)
                                                   for k, v in fields.items()}}
        await self.ws.send(json.dumps(frame))
        return op_id

    async def wait_for(self, pred: Callable[[dict], bool], timeout: float = 5.0, start: int = 0) -> dict:
        async def _wait() -> dict:
            seen = start
            while True:
                for f in self.frames[seen:]:
                    if pred(f):
                        return f
                seen = len(self.frames)
                if self.close_code is not None:
                    raise AssertionError(f"socket closed ({self.close_code}) while waiting")
                self._changed.clear()
                await self._changed.wait()

        return await asyncio.wait_for(_wait(), timeout)

    async def reply(self, op_id: str, timeout: float = 5.0) -> dict:
        """The frame answering op_id: an op/snapshot broadcast, an error or an ack."""
        return await self.wait_for(lambda f: f.get("op_id") == op_id, timeout)

    async def op(self, type_: str, **fields: Any) -> dict:
        return await self.reply(await self.send(type_, **fields))

    async def ok(self, type_: str, **fields: Any) -> dict:
        frame = await self.op(type_, **fields)
        assert frame["type"] in ("op", "snapshot"), frame
        return frame

    async def wait_closed(self, timeout: float = 5.0) -> int:
        await asyncio.wait_for(self._task, timeout)
        assert self.close_code is not None
        return self.close_code

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await self.ws.close()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self._task, 5)


class User:
    def __init__(self, base: str, name: str) -> None:
        self.base = base
        self.name = name
        self.http = httpx.AsyncClient(base_url=f"http://{base}", timeout=15)
        self.id: str = ""
        self.token: str = ""
        self.socks: list[Sock] = []

    async def signup(self) -> User:
        r = await self.http.post(
            "/api/auth/signup", json={"username": self.name, "email": f"{self.name}@example.com", "password": PASSWORD}
        )
        assert r.status_code == 201, r.text
        self.id = r.json()["id"]
        self.token = r.cookies["rr_session"]
        self.http.cookies.set("rr_session", self.token)
        return self

    async def create_retro(self, title: str = "Sprint 1") -> str:
        r = await self.http.post("/api/retros", json={"id": str(uuid.uuid4()), "title": title})
        assert r.status_code == 201, r.text
        return r.json()["id"]

    async def invite(self, board: str, identifier: str) -> httpx.Response:
        return await self.http.post(f"/api/retros/{board}/invites", json={"identifier": identifier})

    async def ws(
        self, board: str, *, origin: str | None = ORIGIN, token: str | None = None, via: str | None = None
    ) -> Sock:
        """Open a board socket, on this user's server or on another worker (`via`, EDGE M1-M6)."""
        headers = {}
        tok = self.token if token is None else token
        if tok:
            headers["Cookie"] = f"rr_session={tok}"
        ws = await connect(
            f"ws://{via or self.base}/ws?board={board}",
            origin=origin,  # type: ignore[arg-type]
            additional_headers=headers,
            open_timeout=10,
            max_size=2**20,
        )
        sock = Sock(ws)
        self.socks.append(sock)
        return sock

    async def joined(self, board: str, via: str | None = None) -> Sock:
        """Connect and wait for the initial snapshot."""
        sock = await self.ws(board, via=via)
        await sock.wait_for(lambda f: f["type"] == "snapshot")
        return sock

    async def aclose(self) -> None:
        for s in self.socks:
            await s.close()
        await self.http.aclose()


class Team:
    """A facilitator plus members on one fresh board."""

    def __init__(self, base: str) -> None:
        self.base = base
        self.users: list[User] = []

    async def make(self, *names: str) -> tuple[str, list[User]]:
        for n in names:
            self.users.append(await User(self.base, n).signup())
        board = await self.users[0].create_retro()
        for u in self.users[1:]:
            r = await self.users[0].invite(board, u.name)
            assert r.status_code == 200, r.text
        return board, self.users

    async def aclose(self) -> None:
        for u in self.users:
            await u.aclose()


async def advance(sock: Sock, *phases: str) -> dict:
    frame: dict = {}
    for ph in phases:
        frame = await sock.ok("phase.set", to=ph)
    return frame


def new_id() -> str:
    return str(uuid.uuid4())
