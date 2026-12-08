"""One LISTEN connection per worker: turns Postgres notifications into room wake-ups (EDGE M2, M3, M4, M5).

Notifications are only a doorbell. Rooms always read the op log itself (`seq > last ORDER BY seq`), so a
notification that is lost (the listener reconnecting, a full queue) can delay delivery but never drop or reorder
it. On every (re)connect the hub wakes all rooms and refreshes presence, which is the catch-up for anything
committed while the listener was down (EDGE M3). Rooms also poll on a slow timer as a last resort.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from typing import Any

import asyncpg

log = logging.getLogger("retro.fanout")

HEALTH_INTERVAL = 2.0  # seconds between liveness pings on the listener connection
RECONNECT_DELAY = 0.5
APP_NAME = "retro-listener"  # + worker id: lets tests find (and kill) one worker's backend in pg_stat_activity


class Listener:
    def __init__(
        self,
        url: str,
        handlers: dict[str, Callable[[str], Any]],
        on_connected: Callable[[], Any],
        name: str = APP_NAME,
    ) -> None:
        self.url = url
        self.name = name
        self.handlers = handlers
        self.on_connected = on_connected
        self.connected = asyncio.Event()
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="fanout-listener")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    def _dispatch(self, _conn: Any, _pid: int, channel: str, payload: str) -> None:
        handler = self.handlers.get(channel)
        if handler is None:
            return
        try:
            handler(payload)
        except Exception:
            log.exception("bad notification on %s: %r", channel, payload)

    async def _run(self) -> None:
        while True:
            conn: asyncpg.Connection | None = None
            try:
                conn = await asyncpg.connect(self.url, server_settings={"application_name": self.name})
                lost = asyncio.Event()
                conn.add_termination_listener(lambda _c, ev=lost: ev.set())
                for channel in self.handlers:
                    await conn.add_listener(channel, self._dispatch)
                self.connected.set()
                self.on_connected()  # EDGE M3: catch up on anything committed while we weren't listening
                while not lost.is_set():
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(lost.wait(), HEALTH_INTERVAL)
                    if not lost.is_set():
                        await asyncio.wait_for(conn.fetchval("SELECT 1"), HEALTH_INTERVAL)
                log.warning("listener connection lost; reconnecting")
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # DB restarting, network blip: retry forever
                log.warning("listener error (%s); reconnecting", exc)
            finally:
                self.connected.clear()
                if conn is not None:
                    conn.terminate()
            await asyncio.sleep(RECONNECT_DELAY)
