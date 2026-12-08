"""Load test for retro-room (PRD §4.3, docs/LOADTEST.md).

    server/.venv/Scripts/python scripts/loadtest.py ramp --workers 1 --out docs/loadtest/ramp-w1.csv
    server/.venv/Scripts/python scripts/loadtest.py ramp --workers 2 --out docs/loadtest/ramp-w2.csv
    server/.venv/Scripts/python scripts/loadtest.py boards --workers 2 --out docs/loadtest/boards.csv

Starts its own uvicorn workers (like simulate.py) against a separate database, sets up boards in the `group`
phase with every client holding a few notes, then drives `note.move` ops (a note to another column: board row
lock, note row, op log append, NOTIFY, per-recipient rendering for every socket on the board).

It's **open loop**: each socket sends on a fixed schedule whether or not earlier ops were answered, so a slow
server shows up as latency, not as a politely reduced send rate (no coordinated omission). Latency is from
send to the sender's own `op` frame, which is delivered from the op log like everyone else's. Clients are split
over several agent processes so the Python client isn't the bottleneck; each agent reports how far its sends
fell behind schedule, so a client-bound step is visible in the output instead of silently skewing it.

  ramp    one board, the target rate stepped up until p99 passes --p99-limit
  boards  a fixed per-board rate on 1, 2, 4, 8 boards at once: is the ceiling per board or global?

Each step also samples pg_stat_activity every 100 ms for backends waiting on a lock in the test database.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
import types
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

sys.path.insert(0, str(ROOT / "scripts"))
import asyncpg
import httpx
from simulate import ORIGIN, PASSWORD, ServerProcess, _free_port, prepare_db
from websockets.asyncio.client import connect

COLUMNS = ["went_well", "to_improve", "ideas"]
NOTES_PER_CLIENT = 6
MAX_IN_FLIGHT = 400  # per socket; past this the agent stops sending and counts the op as `shed`


# ---------------------------------------------------------------------------------------------- agent


async def agent(spec_path: str, out_path: str) -> None:
    """One process driving some of the sockets. Writes one JSON line per op."""
    spec = json.loads(Path(spec_path).read_text())
    loop = asyncio.get_running_loop()
    records: list[list] = []  # [step, latency_ms or None, outcome]
    lag: dict[int, float] = {}
    closed = 0

    async def drive(user: dict) -> None:
        nonlocal closed
        url = f"ws://{user['base']}/ws?board={user['board']}"
        headers = {"Origin": ORIGIN, "Cookie": f"rr_session={user['token']}"}
        async with connect(url, additional_headers=headers, max_size=2**23, max_queue=None) as ws:
            await ws.recv()  # snapshot
            pending: dict[str, tuple[int, float]] = {}
            where = dict.fromkeys(user["notes"], user["column"])

            async def reader() -> None:
                nonlocal closed
                try:
                    async for raw in ws:
                        if '"op_id"' not in raw:  # someone else's op: received (that's the fan-out load), not parsed
                            continue
                        f = json.loads(raw)
                        sent = pending.pop(f.get("op_id"), None)
                        if sent is not None:
                            ok = f["type"] == "op"
                            records.append([sent[0], (time.perf_counter() - sent[1]) * 1000, "ok" if ok else f["code"]])
                except Exception:  # noqa: BLE001 (a dropped socket is a result, recorded below)
                    closed += 1

            rd = asyncio.create_task(reader())
            t0 = loop.time() + (spec["start_at"] - time.time())
            per_socket = spec["sockets"]
            n = 0
            for step, (rate, seconds) in enumerate(spec["steps"]):
                interval = per_socket / rate
                start = t0 + sum(s for _, s in spec["steps"][:step])
                end = start + seconds
                nxt = start + (hash(user["token"]) % 1000) / 1000 * interval  # spread the sockets' phases
                while nxt < end:
                    await asyncio.sleep(max(0.0, nxt - loop.time()))
                    lag[step] = max(lag.get(step, 0.0), loop.time() - nxt)
                    if len(pending) >= MAX_IN_FLIGHT or rd.done():
                        records.append([step, None, "shed"])
                    else:
                        note = user["notes"][n % len(user["notes"])]
                        n += 1
                        col = COLUMNS[(COLUMNS.index(where[note]) + 1) % len(COLUMNS)]
                        where[note] = col
                        op_id = str(uuid.uuid4())
                        pending[op_id] = (step, time.perf_counter())  # Windows: loop.time() ticks every 15.6 ms
                        await ws.send(json.dumps({"type": "note.move", "op_id": op_id, "note_id": note,
                                                  "column_key": col}))
                    nxt += interval
            await asyncio.sleep(spec["drain"])  # let the last replies arrive
            for step, _ in pending.values():
                records.append([step, None, "no_reply"])
            rd.cancel()

    await asyncio.gather(*(drive(u) for u in spec["users"]))
    Path(out_path).write_text(json.dumps({"records": records, "lag": lag, "closed": closed}))


# --------------------------------------------------------------------------------------------- driver


class Env:
    def __init__(self, workers: int, db_name: str, async_commit: bool = False) -> None:
        self.workers, self.db_name, self.async_commit = workers, db_name, async_commit
        self.servers: list[ServerProcess] = []
        self.db_url = ""

    async def __aenter__(self) -> Env:  # noqa: PYI034
        os.environ["AUTH_RATE_PER_MINUTE"] = "0"  # the workers inherit it: dozens of signups from one IP
        admin = os.environ.get("SIM_ADMIN_DATABASE_URL", "postgresql://retro:retro@127.0.0.1:5433/retro")
        self.db_url = await prepare_db(admin, self.db_name)
        conn = await asyncpg.connect(self.db_url)
        try:  # a fresh run: the schema is applied by the first worker
            await conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
        finally:
            await conn.close()
        # asyncpg passes unknown DSN parameters to the server as settings: the workers skip the WAL fsync wait.
        server_url = self.db_url + ("?synchronous_commit=off" if self.async_commit else "")
        for _ in range(self.workers):
            s = ServerProcess(server_url, _free_port())
            await s.start()
            self.servers.append(s)
        return self

    async def __aexit__(self, *exc: object) -> None:
        for s in self.servers:
            s.kill()

    @property
    def bases(self) -> list[str]:
        return [f"127.0.0.1:{s.port}" for s in self.servers]


async def setup_board(env: Env, n_clients: int, tag: str) -> list[dict]:
    """Sign up clients, create a board, add NOTES_PER_CLIENT notes each, move it to `group`."""
    bases = env.bases
    users: list[dict] = []
    async with httpx.AsyncClient(timeout=30) as http:
        for i in range(n_clients):
            name = f"lt_{tag}_{i}_{uuid.uuid4().hex[:4]}"
            r = await http.post(f"http://{bases[0]}/api/auth/signup",
                                json={"username": name, "email": f"{name}@load.test", "password": PASSWORD})
            r.raise_for_status()
            users.append({"name": name, "id": r.json()["id"], "token": r.cookies["rr_session"],
                          "base": bases[i % len(bases)]})
        board = str(uuid.uuid4())
        fac = {"rr_session": users[0]["token"]}
        r = await http.post(f"http://{bases[0]}/api/retros", json={"id": board, "title": f"Load {tag}"},
                            cookies=fac, headers={"Origin": ORIGIN})
        r.raise_for_status()
        for u in users[1:]:
            r = await http.post(f"http://{bases[0]}/api/retros/{board}/invites", json={"identifier": u["name"]},
                                cookies=fac, headers={"Origin": ORIGIN})
            r.raise_for_status()
    for i, u in enumerate(users):
        u["board"], u["column"] = board, COLUMNS[i % len(COLUMNS)]
        u["notes"] = [str(uuid.uuid4()) for _ in range(NOTES_PER_CLIENT)]
        async with connect(f"ws://{u['base']}/ws?board={board}",
                           additional_headers={"Origin": ORIGIN, "Cookie": f"rr_session={u['token']}"}) as ws:
            await ws.recv()
            for nid in u["notes"]:
                await ws.send(json.dumps({"type": "note.create", "op_id": str(uuid.uuid4()), "note_id": nid,
                                          "column_key": u["column"], "text": f"load {nid[:8]}"}))
            await _replies(ws, len(u["notes"]))
    async with connect(f"ws://{users[0]['base']}/ws?board={board}",
                       additional_headers={"Origin": ORIGIN, "Cookie": f"rr_session={users[0]['token']}"}) as ws:
        await ws.recv()
        await ws.send(json.dumps({"type": "phase.set", "op_id": str(uuid.uuid4()), "to": "group"}))
        await _replies(ws, 1)
    return users


async def _replies(ws, n: int) -> None:
    got = 0
    while got < n:
        f = json.loads(await asyncio.wait_for(ws.recv(), 20))
        if "op_id" in f:
            if f["type"] == "error":
                raise RuntimeError(f)
            got += 1


async def run_steps(env: Env, users: list[dict], steps: list[tuple[float, float]], agents: int) -> list[dict]:
    """Run the steps across `agents` processes; return per-step stats."""
    start_at = time.time() + 3 + len(users) * 0.05
    tmp = Path(tempfile.mkdtemp(prefix="retro-load-"))
    procs, outs = [], []
    for a in range(agents):
        mine = users[a::agents]
        if not mine:
            continue
        spec, out = tmp / f"spec{a}.json", tmp / f"out{a}.json"
        spec.write_text(json.dumps({"users": mine, "steps": steps, "start_at": start_at, "sockets": len(users),
                                    "drain": 5.0}))
        procs.append(subprocess.Popen([sys.executable, __file__, "agent", str(spec), str(out)]))  # noqa: ASYNC220
        outs.append(out)
    waits = await sample_lock_waits(env.db_url, start_at, steps)
    for p in procs:
        while p.poll() is None:
            await asyncio.sleep(0.2)
    records, lag, closed = [], {}, 0
    for out in outs:
        r = json.loads(out.read_text())
        records += r["records"]
        closed += r["closed"]
        for k, v in r["lag"].items():
            lag[int(k)] = max(lag.get(int(k), 0.0), v)
    stats = []
    for step, (rate, seconds) in enumerate(steps):
        rows = [r for r in records if r[0] == step]
        lat = sorted(r[1] for r in rows if r[2] == "ok")
        q = statistics.quantiles(lat, n=100, method="inclusive") if len(lat) >= 2 else [float("nan")] * 99
        stats.append({
            "target_ops_s": rate, "achieved_ops_s": round(len(lat) / seconds, 1), "sent": len(rows),
            "ok": len(lat), "errors": sum(1 for r in rows if r[2] not in ("ok", "shed", "no_reply")),
            "shed": sum(1 for r in rows if r[2] == "shed"), "no_reply": sum(1 for r in rows if r[2] == "no_reply"),
            "p50_ms": round(q[49], 1), "p95_ms": round(q[94], 1), "p99_ms": round(q[98], 1),
            "max_ms": round(lat[-1], 1) if lat else float("nan"), "client_lag_ms": round(lag.get(step, 0) * 1000, 1),
            "lock_waiters_avg": round(waits[step], 2), "sockets_closed": closed,
        })
    return stats


async def sample_lock_waits(db_url: str, start_at: float, steps: list[tuple[float, float]]) -> list[float]:
    """Average number of backends in the test DB waiting on a heavyweight lock, per step."""
    conn = await asyncpg.connect(db_url)
    out = []
    try:
        await asyncio.sleep(max(0.0, start_at - time.time()))
        for _, seconds in steps:
            end, samples = time.time() + seconds, []
            while time.time() < end:
                samples.append(await conn.fetchval(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                    "AND wait_event_type = 'Lock'"))
                await asyncio.sleep(0.1)
            out.append(statistics.fmean(samples) if samples else 0.0)
    finally:
        await conn.close()
    return out


def write_csv(path: str, rows: list[dict], extra: dict) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=[*extra, *rows[0]])
        w.writeheader()
        for r in rows:
            w.writerow({**extra, **r})


def show(rows: list[dict], extra: dict) -> None:
    cols = ["target_ops_s", "achieved_ops_s", "p50_ms", "p95_ms", "p99_ms", "max_ms", "errors", "shed",
            "client_lag_ms", "lock_waiters_avg"]
    keys = [*extra, *cols]
    print("  ".join(f"{k:>16}" for k in keys))
    for r in rows:
        print("  ".join(f"{ {**extra, **r}[k]!s:>16}" for k in keys))


async def ramp(args: argparse.Namespace) -> None:
    rates = [float(x) for x in args.rates.split(",")]
    async with Env(args.workers, args.db_name, args.async_commit) as env:
        users = await setup_board(env, args.clients, "ramp")
        rows: list[dict] = []
        for rate in rates:  # one step per run of agents, so a collapsed step doesn't poison the next
            p99s = []
            for rep in range(args.repeats):  # near the knee one step is noisy: repeat, report the median
                await settle(env.db_url, users[0]["board"])
                [row] = await run_steps(env, users, [(rate, args.step_seconds)], args.agents)
                rows.append({"rep": rep + 1, **row})
                p99s.append(row["p99_ms"])
                show([row], {"workers": args.workers, "rep": rep + 1})
            if statistics.median(p99s) > args.p99_limit:
                print(f"  stopping: median p99 {statistics.median(p99s)} ms at {rate} ops/s")
                break
    write_csv(args.out, rows, {"workers": args.workers, "clients": args.clients,
                               "commit": "async" if args.async_commit else "durable"})


async def settle(db_url: str, board: str) -> None:
    """Wait until the board's seq stops moving: the previous step's backlog has drained."""
    conn = await asyncpg.connect(db_url)
    try:
        last, still = -1, 0
        while still < 5:
            seq = await conn.fetchval("SELECT seq FROM boards WHERE id = $1", uuid.UUID(board))
            still = still + 1 if seq == last else 0
            last = seq
            await asyncio.sleep(0.2)
    finally:
        await conn.close()


async def profile(args: argparse.Namespace) -> None:
    """Where one uncontended note.move spends its time while it holds the board row lock."""
    sys.path.insert(0, str(ROOT / "server"))
    import asyncpg.connection as apc
    from app.db import create_pool
    from app.realtime.ops import Ctx, run_op
    from app.realtime.protocol import inbound_adapter

    apc.time = types.SimpleNamespace(monotonic=time.perf_counter)  # Windows' monotonic clock ticks every 15.6 ms
    async with Env(1, args.db_name, args.async_commit) as env:
        users = await setup_board(env, 2, "profile")
        u = users[0]
        pool = await create_pool(env.db_url + ("?synchronous_commit=off" if args.async_commit else ""))
        log: list[tuple[str, float]] = []
        rows: dict[str, list[float]] = {}
        totals: list[float] = []
        try:
            col = u["column"]
            for i in range(args.ops):
                col = COLUMNS[(COLUMNS.index(col) + 1) % len(COLUMNS)]
                frame = inbound_adapter.validate_python({"type": "note.move", "op_id": str(uuid.uuid4()),
                                                         "note_id": u["notes"][0], "column_key": col})
                async with pool.acquire() as c:  # log every pooled connection's statements
                    raw = c._con
                    if not getattr(profile, "hooked", set()).__contains__(id(raw)):
                        raw.add_query_logger(lambda q: log.append((" ".join(q.query.split()), q.elapsed)))
                        profile.hooked = {*getattr(profile, "hooked", set()), id(raw)}
                log.clear()
                t = time.perf_counter()
                await run_op(pool, Ctx(uuid.UUID(u["board"]), uuid.UUID(u["id"]), frame.op_id), frame)
                if i >= 10:  # warm-up: statement preparation, caches
                    totals.append((time.perf_counter() - t) * 1000)
                    for n, (q, el) in enumerate(log):
                        rows.setdefault(f"{n:02d} {q[:70]}", []).append(el * 1000)
        finally:
            await pool.close()
    out = [{"statement": k[3:], "median_ms": round(statistics.median(v), 2), "p90_ms": round(_pct(v, 90), 2)}
           for k, v in sorted(rows.items())]
    out.append({"statement": "TOTAL run_op (incl. pool acquire/release)",
                "median_ms": round(statistics.median(totals), 2), "p90_ms": round(_pct(totals, 90), 2)})
    for row in out:
        print(f"{row['median_ms']:8.2f} {row['p90_ms']:8.2f}  {row['statement']}")
    write_csv(args.out, out, {"commit": "async" if args.async_commit else "durable"})


def _pct(v: list[float], p: int) -> float:
    return sorted(v)[min(len(v) - 1, int(len(v) * p / 100))]


async def boards(args: argparse.Namespace) -> None:
    rows: list[dict] = []
    async with Env(args.workers, args.db_name, args.async_commit) as env:
        for k in [int(x) for x in args.boards.split(",")]:
            users: list[dict] = []
            for b in range(k):
                users += await setup_board(env, args.clients, f"b{k}_{b}")
            [row] = await run_steps(env, users, [(args.rate * k, args.step_seconds)], args.agents)
            row = {"boards": k, **row}
            rows.append(row)
            show([row], {"workers": args.workers})
    write_csv(args.out, rows, {"workers": args.workers, "clients_per_board": args.clients})


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "agent":
        asyncio.run(agent(sys.argv[2], sys.argv[3]))
        return
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("profile")
    sp.add_argument("--ops", type=int, default=210)
    sp.add_argument("--db-name", default="retro_load")
    sp.add_argument("--async-commit", action="store_true")
    sp.add_argument("--out", required=True)
    for name in ("ramp", "boards"):
        s = sub.add_parser(name)
        s.add_argument("--workers", type=int, default=1)
        s.add_argument("--clients", type=int, default=8, help="sockets per board (a team on a call)")
        s.add_argument("--agents", type=int, default=4, help="client processes")
        s.add_argument("--step-seconds", type=float, default=10)
        s.add_argument("--db-name", default="retro_load")
        s.add_argument("--out", required=True)
        s.add_argument("--async-commit", action="store_true", help="synchronous_commit=off: no fsync wait")
    sub.choices["ramp"].add_argument("--rates", default="25,50,100,200,300,400,600,800,1000,1300,1600,2000")
    sub.choices["ramp"].add_argument("--repeats", type=int, default=3)
    sub.choices["ramp"].add_argument("--p99-limit", type=float, default=1000, help="ms; stop the ramp past this")
    sub.choices["boards"].add_argument("--boards", default="1,2,4,8")
    sub.choices["boards"].add_argument("--rate", type=float, default=200, help="ops/s per board")
    args = p.parse_args()
    print(f"machine: {platform.platform()} · {platform.processor()} · {os.cpu_count()} logical CPUs · "
          f"Python {platform.python_version()}")
    asyncio.run({"ramp": ramp, "boards": boards, "profile": profile}[args.cmd](args))


if __name__ == "__main__":
    main()
