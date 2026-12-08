"""Test harness: a real uvicorn server on a free port against a separate test database (PRD §6 Testing).

Real sockets (not a sequential TestClient) so concurrent ops from several clients actually race on the
board lock. The DB is truncated before every test.
"""

import asyncio
import inspect
import os
import socket
import threading
import time
from urllib.parse import urlparse, urlunparse

import asyncpg
import pytest
import uvicorn

from app.config import Settings
from app.main import create_app

from .helpers import ORIGIN, Team

ADMIN_URL = os.environ.get("TEST_ADMIN_DATABASE_URL", "postgresql://retro:retro@127.0.0.1:5433/retro")
TEST_DB = os.environ.get("TEST_DATABASE_NAME", "retro_test")
TEST_URL = urlunparse(urlparse(ADMIN_URL)._replace(path=f"/{TEST_DB}"))

TABLES = (
    "demo_boards, templates, undo_steps, presence, board_ops, applied_ops, votes, action_items, "
    "notes, groups, board_members, boards, sessions, users"
)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if inspect.iscoroutinefunction(getattr(item, "function", None)):
            item.add_marker(pytest.mark.anyio)


@pytest.fixture(scope="session")
def anyio_backend() -> str:
    return "asyncio"


async def _ensure_test_db() -> None:
    conn = await asyncpg.connect(ADMIN_URL)
    try:
        exists = await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", TEST_DB)
        if not exists:
            await conn.execute(f'CREATE DATABASE "{TEST_DB}"')
    finally:
        await conn.close()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ServerThread:
    """A real uvicorn server in a background thread. Tests that need a restart stop one and start another."""

    def __init__(self, poll: float = 2.0) -> None:
        self.port = _free_port()
        self.base = f"127.0.0.1:{self.port}"
        self.app = create_app(
            Settings(database_url=TEST_URL, allowed_origins=frozenset({ORIGIN}), fanout_poll_seconds=poll)
        )
        self.server = uvicorn.Server(
            uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="warning", ws_max_size=65536)
        )
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def start(self) -> "ServerThread":
        self.thread.start()
        deadline = time.monotonic() + 30
        while not self.server.started:
            if not self.thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("test server failed to start (is `docker compose up -d db` running?)")
            time.sleep(0.05)
        return self

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=15)


@pytest.fixture(scope="session")
def server_a() -> ServerThread:
    asyncio.run(_ensure_test_db())
    srv = ServerThread().start()
    yield srv
    srv.stop()


@pytest.fixture(scope="session")
def live_server(server_a: ServerThread) -> str:
    return server_a.base


@pytest.fixture(scope="session")
def server_b(server_a: ServerThread) -> ServerThread:
    """A second worker on the same database (EDGE M1-M6). Its safety poll is 30 s, so within a test's timeout
    anything it delivers must have come through LISTEN/NOTIFY or the listener's reconnect catch-up."""
    srv = ServerThread(poll=30.0).start()
    yield srv
    srv.stop()


async def _truncate() -> None:
    conn = await asyncpg.connect(TEST_URL)
    try:
        await conn.execute(f"TRUNCATE {TABLES} CASCADE")
    finally:
        await conn.close()


@pytest.fixture(autouse=True)
def clean_db(live_server: str) -> None:
    asyncio.run(_truncate())


@pytest.fixture
async def db():
    conn = await asyncpg.connect(TEST_URL)
    try:
        yield conn
    finally:
        await conn.close()


@pytest.fixture
async def team(live_server: str):
    t = Team(live_server)
    try:
        yield t
    finally:
        await t.aclose()
