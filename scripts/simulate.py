"""Load/convergence simulation for retro-room (PRD §4.2, docs/tasks/v2-polish.md).

    server/.venv/Scripts/python scripts/simulate.py --users 8 --seconds 60 --restart     (Windows)
    server/.venv/bin/python     scripts/simulate.py --users 8 --seconds 60 --restart     (macOS/Linux)

Starts its own uvicorn server (a subprocess, so `--restart` can kill it) against a separate database
(`retro_sim` on the compose Postgres by default). N scripted clients sign up, join one board and drive it
through every phase with randomized bursts: creates, edits, moves, merges, votes at the budget edge, a
phase change in the middle of a vote burst, random disconnects/reconnects and, with --restart, a forced
server restart. Each client keeps its own state the way the browser does (snapshot + seq-ordered ops, gap
buffer, resync). At the end it checks:

  1. every client's state == a fresh snapshot for that user          (sync converges)
  2. every fresh snapshot == the database                             (snapshots are truthful)
  3. votes_used == sum(votes) per user, and <= the budget             (EDGE C4)
  4. no live note points at a deleted group; live groups have >= 2 notes (EDGE C3)
  5. no frame received during `write` carried another user's text    (EDGE P1)

Prints a table and exits non-zero on any failure.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import random
import re
import socket
import subprocess
import sys
import time
import uuid
from collections import Counter
from pathlib import Path
from urllib.parse import urlparse, urlunparse

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "server"
VENV_PY = SERVER / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")

try:
    import asyncpg
    import httpx
    from websockets.asyncio.client import ClientConnection, connect
    from websockets.exceptions import ConnectionClosed
except ImportError:  # re-run under the server venv, which has all three
    if VENV_PY.exists() and Path(sys.executable).resolve() != VENV_PY.resolve():
        sys.exit(subprocess.call([str(VENV_PY), *sys.argv]))
    raise SystemExit("Missing deps: run `pwsh -NoProfile -File scripts/setup.ps1` first.") from None

ORIGIN = "http://localhost:5173"
PASSWORD = "simulation-password"
TEMPLATES = ["builtin:went-well", "builtin:start-stop-continue", "builtin:mad-sad-glad", "builtin:4ls"]
TEXT_RE = re.compile(r"SIMTXT-([a-z0-9_]+)-")


# --------------------------------------------------------------------------------------------- server


class ServerProcess:
    def __init__(self, db_url: str, port: int) -> None:
        self.db_url = db_url
        self.port = port
        self.proc: subprocess.Popen | None = None
        self.log = open(ROOT / "server" / ".simulate-server.log", "a", encoding="utf-8")  # noqa: SIM115

    async def start(self) -> None:
        env = {**os.environ, "DATABASE_URL": self.db_url, "ALLOWED_ORIGINS": ORIGIN}
        self.proc = subprocess.Popen(  # noqa: ASYNC220 (Popen returns immediately)
            [sys.executable, "-m", "uvicorn", "app.main:app", "--app-dir", str(SERVER), "--host", "127.0.0.1",
             "--port", str(self.port), "--ws-max-size", "65536", "--log-level", "warning"],
            env=env, stdout=self.log, stderr=self.log,
        )
        async with httpx.AsyncClient() as c:
            for _ in range(200):
                with contextlib.suppress(httpx.HTTPError):
                    if (await c.get(f"http://127.0.0.1:{self.port}/api/health")).status_code == 200:
                        return
                if self.proc.poll() is not None:
                    raise RuntimeError("server exited during startup; see server/.simulate-server.log")
                await asyncio.sleep(0.1)
        raise RuntimeError("server did not start")

    def kill(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.kill()  # a crash, not a graceful shutdown
            self.proc.wait(10)


async def prepare_db(admin_url: str, name: str) -> str:
    conn = await asyncpg.connect(admin_url)
    try:
        if not await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", name):
            await conn.execute(f'CREATE DATABASE "{name}"')
    finally:
        await conn.close()
    return urlunparse(urlparse(admin_url)._replace(path=f"/{name}"))


# --------------------------------------------------------------------------------------------- client


class SimClient:
    """A scripted user with its own copy of board state, maintained exactly like the browser store."""

    def __init__(self, base: str, name: str, rng: random.Random) -> None:
        self.base, self.name, self.rng = base, name, rng
        self.http = httpx.AsyncClient(base_url=f"http://{base}", timeout=30)
        self.id = ""
        self.token = ""
        self.ws: ClientConnection | None = None
        self.state: dict | None = None
        self.last_seq = 0
        self.buffer: dict[int, dict] = {}
        self.gap_task: asyncio.Task | None = None
        self.stats: Counter = Counter()
        self.leaks: list[str] = []
        self.connected = asyncio.Event()
        self.stopping = False
        self.counter = 0
        self.outstanding: set[str] = set()  # op_ids sent and not yet answered
        self.board = ""
        self._runner: asyncio.Task | None = None

    async def signup(self) -> None:
        r = await self.http.post("/api/auth/signup", json={"username": self.name,
                                                           "email": f"{self.name}@sim.test", "password": PASSWORD})
        r.raise_for_status()
        self.id = r.json()["id"]
        self.token = r.cookies["rr_session"]

    # -- connection management (reconnect with backoff, like the browser) --
    def start(self, board: str) -> None:
        self.board = board
        self._runner = asyncio.create_task(self._run())

    async def _run(self) -> None:
        attempt = 0
        while not self.stopping:
            try:
                async with connect(f"ws://{self.base}/ws?board={self.board}", origin=ORIGIN,  # type: ignore[arg-type]
                                   additional_headers={"Cookie": f"rr_session={self.token}"},
                                   open_timeout=5, max_size=2**22) as ws:
                    self.ws = ws
                    self.state = None
                    self.buffer.clear()
                    self.outstanding.clear()  # anything in flight on the old socket is lost or already applied
                    async for raw in ws:
                        self._on_frame(str(raw))
                        attempt = 0
            except (OSError, ConnectionClosed, TimeoutError) as exc:
                self.stats["conn_errors"] += 1
                if isinstance(exc, ConnectionClosed) and exc.rcvd and exc.rcvd.code in (1008, 4001):
                    raise
            finally:
                self.ws = None
                self.connected.clear()
            if self.stopping:
                return
            self.stats["reconnects"] += 1
            await asyncio.sleep(min(2.0, 0.1 * 2**attempt) * (0.5 + self.rng.random() / 2))
            attempt += 1

    async def drop(self) -> None:
        """Simulate a network blip / tab close (EDGE W5, W6)."""
        if self.ws is not None:
            self.stats["forced_drops"] += 1
            with contextlib.suppress(Exception):
                await self.ws.close()

    async def stop(self) -> None:
        self.stopping = True
        await self.drop()
        if self._runner:
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await asyncio.wait_for(self._runner, 5)
        await self.http.aclose()

    # -- inbound: the same rules as client/src/board/store.ts --
    def _leak_check(self, frame: dict, raw: str) -> None:
        phase_now = self.state["board"]["phase"] if self.state else None
        if frame["type"] == "snapshot":
            in_write = frame["board"]["phase"] == "write"
        else:
            in_write = phase_now == "write"
        if in_write:
            for author in set(TEXT_RE.findall(raw)):
                if author != self.name:
                    self.leaks.append(f"{frame['type']} seq={frame.get('seq')} carried {author}'s text")

    def _on_frame(self, raw: str) -> None:
        frame = json.loads(raw)
        self.stats["frames"] += 1
        self._leak_check(frame, raw)
        t = frame["type"]
        if t == "snapshot":
            if self.state is None or frame["seq"] >= self.last_seq:
                self._apply(frame)
                self.connected.set()
            self._flush()
        elif t == "op":
            if frame["seq"] == self.last_seq + 1:
                self._apply(frame)
            elif frame["seq"] > self.last_seq + 1:
                self.buffer[frame["seq"]] = frame
            self._flush()
        elif t == "error":
            self.stats[f"err:{frame['code']}"] += 1
        elif t == "ack":
            self.stats["acks"] += 1
        if t in ("op", "snapshot") and frame.get("op_id"):
            self.stats["ok"] += 1
        if frame.get("op_id"):
            self.outstanding.discard(frame["op_id"])

    def _apply(self, f: dict) -> None:
        if f["type"] == "snapshot":
            self.state = {
                "board": f["board"], "members": f["members"],
                "notes": {n["id"]: n for n in f["notes"]}, "groups": {g["id"]: g for g in f["groups"]},
                "my_votes": f["my_votes"], "vote_totals": f["vote_totals"],
                "action_items": {a["id"]: a for a in f["action_items"]},
            }
        elif self.state is not None:
            c = f["changes"]
            for n in c.get("notes", []):
                if n.get("deleted"):
                    self.state["notes"].pop(n["id"], None)
                else:
                    self.state["notes"][n["id"]] = n
            for g in c.get("groups", []):
                if g.get("deleted"):
                    self.state["groups"].pop(g["id"], None)
                else:
                    self.state["groups"][g["id"]] = g
            for a in c.get("action_items", []):
                if a.get("deleted"):  # an undone action.create (EDGE U2)
                    self.state["action_items"].pop(a["id"], None)
                else:
                    self.state["action_items"][a["id"]] = a
            if "board" in c:
                self.state["board"] = c["board"]
            if "members" in c:
                self.state["members"] = c["members"]
            if "my_votes" in c:
                self.state["my_votes"] = c["my_votes"]
        self.last_seq = f["seq"]

    def _flush(self) -> None:
        for seq in [s for s in self.buffer if s <= self.last_seq]:
            del self.buffer[seq]
        while self.last_seq + 1 in self.buffer:
            self._apply(self.buffer.pop(self.last_seq + 1))
        if self.buffer and (self.gap_task is None or self.gap_task.done()):
            self.gap_task = asyncio.create_task(self._gap_watch())

    async def _gap_watch(self) -> None:
        await asyncio.sleep(0.5)  # EDGE W11
        if self.buffer and self.ws is not None:
            self.stats["resyncs"] += 1
            with contextlib.suppress(Exception):
                await self.ws.send(json.dumps({"type": "resync"}))

    # -- outbound --
    async def send(self, type_: str, **fields) -> None:
        if self.ws is None or not self.connected.is_set():
            self.stats["skipped_offline"] += 1  # the UI disables editing while offline
            return
        frame = {"type": type_, "op_id": str(uuid.uuid4()), **fields}
        self.stats["sent"] += 1
        self.outstanding.add(frame["op_id"])
        with contextlib.suppress(Exception):
            await self.ws.send(json.dumps(frame))

    def text(self) -> str:
        self.counter += 1
        return f"SIMTXT-{self.name}-{self.counter} " + self.rng.choice(["ship", "flaky", "docs", "pairing", "ci"])

    def column(self) -> str:
        """One of the board's own columns, or now and then one it doesn't have (EDGE X1: must be refused)."""
        keys = [c["key"] for c in self.state["board"]["columns"]] if self.state else ["went_well"]
        return "no_such_column" if self.rng.random() < 0.03 else self.rng.choice(keys)

    # -- behaviour per phase --
    def _top_level(self) -> list[str]:
        if not self.state:
            return []
        groups = list(self.state["groups"])
        return [n for n, v in self.state["notes"].items() if not v.get("group_id")] + groups

    async def act(self) -> None:
        if not self.state:
            return
        phase = self.state["board"]["phase"]
        notes = self.state["notes"]
        mine = [n for n in notes.values() if n["author_id"] == self.id]
        r = self.rng.random()
        if phase != "closed" and self.rng.random() < 0.08:
            # Undo/redo mixed into every phase (EDGE U1-U7): many are refused (conflict, phase_closed,
            # target_gone, empty), and none of that may break convergence.
            await self.send("undo" if self.rng.random() < 0.7 else "redo")
            return
        if phase == "write":
            if r < 0.6 or not mine:
                await self.send("note.create", note_id=str(uuid.uuid4()), column_key=self.column(),
                                text=self.text())
            elif r < 0.85:
                n = self.rng.choice(mine)
                await self.send("note.edit", note_id=n["id"], text=self.text(), expected_version=n["version"])
            else:
                await self.send("note.delete", note_id=self.rng.choice(mine)["id"])
        elif phase == "group" and notes:
            note = self.rng.choice(list(notes.values()))
            if r < 0.4 and len(notes) > 1:
                onto = self.rng.choice([n for n in notes.values() if n["id"] != note["id"]])
                await self.send("note.move", note_id=note["id"], column_key=onto["column_key"],
                                onto_note_id=onto["id"], new_group_id=str(uuid.uuid4()))
            elif r < 0.65 and self.state["groups"]:
                g = self.rng.choice(list(self.state["groups"].values()))
                await self.send("note.move", note_id=note["id"], column_key=g["column_key"], group_id=g["id"])
            elif r < 0.9:
                await self.send("note.move", note_id=note["id"], column_key=self.column())
            elif self.state["groups"]:
                g = self.rng.choice(list(self.state["groups"]))
                await self.send("group.rename", group_id=g, title=f"Theme {self.rng.randint(1, 99)}")
        elif phase == "vote":
            targets = self._top_level()
            if not targets:
                return
            if r < 0.8:
                # A burst at the budget edge: several adds at once, some must be refused (EDGE C4).
                burst = self.rng.randint(1, 4)
                await asyncio.gather(*(self.send("vote.add", target_id=self.rng.choice(targets))
                                       for _ in range(burst)))
            elif self.state["my_votes"]:
                await self.send("vote.remove", target_id=self.rng.choice(list(self.state["my_votes"])))
        elif phase == "discuss":
            items = list(self.state["action_items"].values())
            members = [m["user_id"] for m in self.state["members"]]
            if r < 0.4 or not items:
                await self.send("action.create", action_id=str(uuid.uuid4()), text=f"Action {self.text()}",
                                owner_id=self.rng.choice([*members, None]))
            elif r < 0.7:
                await self.send("action.update", action_id=self.rng.choice(items)["id"], done=self.rng.random() < .5)
            else:
                await self.send("action.update", action_id=self.rng.choice(items)["id"],
                                owner_id=self.rng.choice([*members, None]), text=f"Edited {self.text()}")
        elif phase == "closed":
            items = list(self.state["action_items"].values())
            if items:
                await self.send("action.update", action_id=self.rng.choice(items)["id"], done=self.rng.random() < .5)


# --------------------------------------------------------------------------------------------- checks


def normalize(state: dict) -> dict:
    return {
        "board": state["board"],
        "members": sorted(state["members"], key=lambda m: m["user_id"]),
        "notes": state["notes"] if isinstance(state["notes"], dict) else {n["id"]: n for n in state["notes"]},
        "groups": state["groups"] if isinstance(state["groups"], dict) else {g["id"]: g for g in state["groups"]},
        "my_votes": state["my_votes"],
        "vote_totals": state["vote_totals"],
        "action_items": (state["action_items"] if isinstance(state["action_items"], dict)
                         else {a["id"]: a for a in state["action_items"]}),
    }


async def fresh_snapshot(base: str, board: str, token: str) -> dict:
    async with connect(f"ws://{base}/ws?board={board}", origin=ORIGIN,  # type: ignore[arg-type]
                       additional_headers={"Cookie": f"rr_session={token}"}, max_size=2**22) as ws:
        return json.loads(await asyncio.wait_for(ws.recv(), 10))


async def db_view(db_url: str, board: str) -> tuple[dict, list[str]]:
    conn = await asyncpg.connect(db_url)
    problems: list[str] = []
    try:
        b = await conn.fetchrow("SELECT * FROM boards WHERE id = $1", uuid.UUID(board))
        notes = await conn.fetch("SELECT * FROM notes WHERE board_id = $1 AND NOT deleted", b["id"])
        groups = await conn.fetch("SELECT * FROM groups WHERE board_id = $1 AND NOT deleted", b["id"])
        votes = await conn.fetch("SELECT * FROM votes WHERE board_id = $1", b["id"])
        members = await conn.fetch("SELECT user_id, votes_used FROM board_members WHERE board_id = $1", b["id"])
        actions = await conn.fetch("SELECT * FROM action_items WHERE board_id = $1 AND NOT deleted", b["id"])
        per_user: Counter = Counter()
        for v in votes:
            per_user[v["user_id"]] += v["count"]
        for m in members:  # EDGE C4
            if m["votes_used"] != per_user[m["user_id"]]:
                problems.append(f"votes_used {m['votes_used']} != sum(votes) {per_user[m['user_id']]} for {m['user_id']}")
            if m["votes_used"] > b["vote_budget"]:
                problems.append(f"votes_used {m['votes_used']} exceeds budget {b['vote_budget']}")
        live_groups = {g["id"] for g in groups}
        for n in notes:  # EDGE C3
            if n["group_id"] is not None and n["group_id"] not in live_groups:
                problems.append(f"note {n['id']} points at deleted group {n['group_id']}")
        sizes = Counter(n["group_id"] for n in notes if n["group_id"])
        for g in live_groups:
            if sizes[g] < 2:
                problems.append(f"live group {g} has {sizes[g]} notes")
        totals: Counter = Counter()
        for v in votes:
            totals[str(v["target_id"])] += v["count"]
        view = {
            "seq": b["seq"], "phase": b["phase"],
            "notes": {str(n["id"]): (n["text"], str(n["group_id"]) if n["group_id"] else None, n["column_key"],
                                     n["version"]) for n in notes},
            "groups": {str(g["id"]): (g["title"], g["column_key"]) for g in groups},
            "totals": dict(totals),
            "actions": {str(a["id"]): (a["text"], str(a["owner_id"]) if a["owner_id"] else None, a["done"])
                        for a in actions},
            "votes": {str(u): {str(v["target_id"]): v["count"] for v in votes if v["user_id"] == u}
                      for u in {m["user_id"] for m in members}},
        }
        return view, problems
    finally:
        await conn.close()


def snapshot_matches_db(snap: dict, view: dict, user_id: str) -> list[str]:
    out = []
    if snap["seq"] != view["seq"] or snap["board"]["phase"] != view["phase"]:
        out.append(f"seq/phase {snap['seq']}/{snap['board']['phase']} != db {view['seq']}/{view['phase']}")
    notes = {n["id"]: (n.get("text"), n["group_id"], n["column_key"], n.get("version")) for n in snap["notes"]}
    if notes != view["notes"]:
        out.append("notes differ from db")
    if {g["id"]: (g.get("title"), g["column_key"]) for g in snap["groups"]} != view["groups"]:
        out.append("groups differ from db")
    if (snap["vote_totals"] or {}) != view["totals"]:
        out.append("vote totals differ from db")
    if snap["my_votes"] != view["votes"].get(user_id, {}):
        out.append("my_votes differ from db")
    if {a["id"]: (a["text"], a["owner_id"], a["done"]) for a in snap["action_items"]} != view["actions"]:
        out.append("action items differ from db")
    return out


# --------------------------------------------------------------------------------------------- main


async def main(args: argparse.Namespace) -> int:
    rng = random.Random(args.seed)
    db_url = await prepare_db(args.admin_db_url, args.db_name)
    ports = [args.port or _free_port()] + [_free_port() for _ in range(args.workers - 1)]
    servers = [ServerProcess(db_url, p) for p in ports]
    await asyncio.gather(*(s.start() for s in servers))
    bases = [f"127.0.0.1:{p}" for p in ports]
    run = uuid.uuid4().hex[:6]
    # Clients are spread over the workers (EDGE M1); they share one board and one database.
    clients = [
        SimClient(bases[i % len(bases)], f"sim{run}_{i}", random.Random(rng.random())) for i in range(args.users)
    ]
    restarted = False
    reveal_seq = None
    try:
        await asyncio.gather(*(c.signup() for c in clients))
        fac = clients[0]
        template = rng.choice(TEMPLATES)  # EDGE X1: the board's own columns, whichever template it uses
        r = await fac.http.post("/api/retros", json={"id": str(uuid.uuid4()), "title": f"Simulation {run}",
                                                     "template_id": template},
                                cookies={"rr_session": fac.token})
        board = r.json()["id"]
        for c in clients[1:]:
            await fac.http.post(f"/api/retros/{board}/invites", json={"identifier": c.name},
                                cookies={"rr_session": fac.token})
        for c in clients:
            c.start(board)
        await asyncio.wait_for(asyncio.gather(*(c.connected.wait() for c in clients)), 20)
        await fac.send("budget.set", budget=args.budget)

        share = {"write": 0.25, "group": 0.25, "vote": 0.25, "discuss": 0.15, "closed": 0.10}
        restart_at = time.monotonic() + args.seconds * 0.55 if args.restart else None
        for phase, frac in share.items():
            if phase != "write":
                if phase == "discuss":
                    # The facilitator advances in the middle of a vote burst (EDGE C6).
                    await asyncio.gather(*(c.act() for c in clients[1:]), fac.send("phase.set", to="discuss"))
                else:
                    await fac.send("phase.set", to=phase)
                await _wait_phase(clients, phase)
                if phase == "group":
                    reveal_seq = fac.last_seq
            end = time.monotonic() + args.seconds * frac
            while time.monotonic() < end:
                if restart_at and not restarted and time.monotonic() >= restart_at:
                    victim = servers[-1]  # with several workers, only one crashes; the others keep serving
                    print(f"  .. forcing a restart of worker {len(servers)} of {len(servers)} during `{phase}`")
                    victim.kill()
                    await asyncio.sleep(1.0)
                    await victim.start()
                    restarted = True
                    await asyncio.wait_for(asyncio.gather(*(c.connected.wait() for c in clients)), 30)
                actors = rng.sample(clients, k=max(1, len(clients) // 2))
                await asyncio.gather(*(c.act() for c in actors))
                if rng.random() < 0.03:
                    await rng.choice(clients[1:] or clients).drop()
                await asyncio.sleep(rng.uniform(0.02, 0.12))

        # Quiesce: every op answered, the DB seq stable, everyone online and caught up to it.
        await asyncio.wait_for(asyncio.gather(*(c.connected.wait() for c in clients)), 30)
        await _settle(clients, db_url, board)
        view, problems = await db_view(db_url, board)
        await _caught_up(clients, view["seq"])

        results = []
        for c in clients:
            snap = await fresh_snapshot(c.base, board, c.token)
            issues = []
            if c.state is None or normalize(c.state) != normalize(snap):
                issues.append("client state != fresh snapshot")
            issues += snapshot_matches_db(snap, view, c.id)
            issues += c.leaks[:3]
            results.append((c, issues))
    finally:
        for c in clients:
            await c.stop()
        for srv in servers:
            srv.kill()

    print()
    print(f"{'client':<20}{'sent':>6}{'ok':>6}{'acks':>6}{'errors':>8}{'frames':>8}{'reconn':>8}{'resync':>8}  result")
    failed = bool(problems)
    for c, issues in results:
        errors = sum(v for k, v in c.stats.items() if k.startswith("err:"))
        status = "PASS" if not issues else "FAIL: " + "; ".join(issues)
        failed |= bool(issues)
        print(f"{c.name:<20}{c.stats['sent']:>6}{c.stats['ok']:>6}{c.stats['acks']:>6}{errors:>8}"
              f"{c.stats['frames']:>8}{c.stats['reconnects']:>8}{c.stats['resyncs']:>8}  {status}")
    codes = Counter()
    for c in clients:
        codes.update({k[4:]: v for k, v in c.stats.items() if k.startswith("err:")})
    print(f"\nboard seq {view['seq']} · notes {len(view['notes'])} · groups {len(view['groups'])} · "
          f"votes {sum(view['totals'].values())} · action items {len(view['actions'])} · "
          f"template {template.split(':')[1]} · workers {len(servers)} · restart {'yes' if restarted else 'no'} · reveal seq {reveal_seq}")
    print("rejections by code: " + (", ".join(f"{k}={v}" for k, v in codes.most_common()) or "none"))
    checks = [
        ("client state == fresh snapshot (every client)", all("client state != fresh snapshot" not in i
                                                              for _, i in results)),
        ("fresh snapshot == DB (every client)", all(not any("db" in x for x in i) for _, i in results)),
        ("votes_used == sum(votes) <= budget", not any("votes_used" in p for p in problems)),
        ("no orphan or thin groups", not any("group" in p for p in problems)),
        ("no text leaked during write", all(not c.leaks for c in clients)),
    ]
    print()
    for name, ok in checks:
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}")
    for p in problems[:10]:
        print(f"    db: {p}")
    print(f"\nSIMULATION {'FAILED' if failed else 'PASSED'}")
    return 1 if failed else 0


async def _wait_phase(clients: list[SimClient], phase: str, timeout: float = 20) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if all(c.state and c.state["board"]["phase"] == phase for c in clients):
            return
        await asyncio.sleep(0.05)
    raise RuntimeError(f"clients did not all reach phase {phase}")


async def _settle(clients: list[SimClient], db_url: str, board: str, timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    conn = await asyncpg.connect(db_url)
    try:
        last = None
        while time.monotonic() < deadline:
            seq = await conn.fetchval("SELECT seq FROM boards WHERE id = $1", uuid.UUID(board))
            if seq == last and not any(c.outstanding for c in clients):
                return
            last = seq
            await asyncio.sleep(0.5)
        raise RuntimeError("board did not settle: ops still unanswered")
    finally:
        await conn.close()


async def _caught_up(clients: list[SimClient], seq: int, timeout: float = 20) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if all(c.last_seq >= seq and c.connected.is_set() for c in clients):
            return
        await asyncio.sleep(0.05)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--users", type=int, default=8)
    p.add_argument("--seconds", type=float, default=60)
    p.add_argument("--restart", action="store_true", help="kill and restart a server mid-run")
    p.add_argument("--workers", type=int, default=1, help="server processes sharing the database (EDGE M1-M6)")
    p.add_argument("--budget", type=int, default=3)
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--port", type=int, default=0)
    p.add_argument("--admin-db-url", default=os.environ.get("TEST_ADMIN_DATABASE_URL",
                                                            "postgresql://retro:retro@127.0.0.1:5433/retro"))
    p.add_argument("--db-name", default="retro_sim")
    sys.exit(asyncio.run(main(p.parse_args())))
