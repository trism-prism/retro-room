# Load test: where one board tops out, and why

**Short version:** on this laptop, one board serves about **30 ops/s** with a p99 round trip around 200 ms. Past roughly 35 ops/s, ops queue on the board row lock and p99 jumps to seconds. Adding a second uvicorn worker doesn't move that ceiling, because every op on a board serializes on the same row. Turning off the commit's wait for the WAL disk write raises it about fourfold, to around 100 ops/s, which says much of the lock hold is time spent waiting for fsync while still holding the lock. Eight boards at once served 160 ops/s in total, so the limit is per board, though boards share some cost: see [Many boards](#many-boards).

A team of 8 on a call produces a few ops/s at peak, even while dragging notes around. So that's roughly 10× headroom per board. The design choice it buys is a single total order per board that the database enforces.

![p99 round trip vs offered load on one board, for 1 worker, 2 workers, and 1 worker with async commit](loadtest/latency.svg)

## Setup

| | |
|---|---|
| Machine | 13th Gen Intel Core i7-1355U (10 cores / 12 threads), 16 GB RAM, Windows 11, **on mains power** |
| Database | PostgreSQL 16.15 in Docker Desktop 29.8 (WSL 2), defaults (`synchronous_commit = on`, `fsync = on`) |
| Server | uvicorn workers started by the script (one process per worker, each with its own port), Python 3.12, asyncpg pool of 20 |
| Clients | 8 sockets per board (a team), split over 4 client processes |

Reproduce (each run creates its own database, `retro_load`, on the compose Postgres):

```sh
docker compose up -d db
server/.venv/Scripts/python scripts/loadtest.py profile                 --out docs/loadtest/profile-durable.csv
server/.venv/Scripts/python scripts/loadtest.py profile --async-commit  --out docs/loadtest/profile-async.csv
server/.venv/Scripts/python scripts/loadtest.py ramp --workers 1 --rates 10,20,30,40,50,65,80,100 --out docs/loadtest/ramp-w1.csv
server/.venv/Scripts/python scripts/loadtest.py ramp --workers 2 --rates 10,20,30,40,50,65,80,100 --out docs/loadtest/ramp-w2.csv
server/.venv/Scripts/python scripts/loadtest.py ramp --workers 1 --async-commit --rates 10,20,30,40,50,65,80,100,125,150 --out docs/loadtest/ramp-w1-async.csv
server/.venv/Scripts/python scripts/loadtest.py boards --workers 2 --rate 20 --boards 1,2,4,8 --step-seconds 15 --out docs/loadtest/boards.csv
server/.venv/Scripts/python scripts/loadtest_charts.py
```

(`bin/python` on macOS/Linux.)

## Method

- **The op:** `note.move` of the sender's own note to another column, in the `group` phase. This is the representative write path:
  - board row lock (the seq bump)
  - note and group rows
  - undo bookkeeping
  - op log insert and `pg_notify`
  - delivery from the log to every socket on the board, rendered per recipient
- **Open loop.** Each socket sends on a fixed schedule whether or not its earlier ops were answered. A slow server shows up as latency, not as the client politely sending less (no coordinated omission).
- **Latency** is from send to the sender's own `op` frame. That frame comes from the op log like everyone else's, so it includes the commit, the NOTIFY and the fan-out.
- **Steps and repeats.** Each rate is a 10 s step, run 3 times. Before each run, the script waits until the board's seq stops moving, so a collapsed step can't leak its backlog into the next. The tables show medians; the chart's whiskers show min and max.
- **Lock waiters.** Every 100 ms the script counts backends in the test database waiting on a heavyweight lock (`pg_stat_activity.wait_event_type = 'Lock'`).
- **What the timestamps can and can't see.** Clients timestamp with `time.perf_counter()`; `loop.time()` ticks every 15.6 ms on Windows. Sends are paced with `asyncio.sleep`, so they can run up to about 25 ms late. Each run records that lag (`client_lag_ms` in the CSVs), and it never grew with load, so the clients weren't the bottleneck.

## What one op costs, uncontended

`loadtest.py profile` runs 200 `note.move` ops one at a time through `run_op` and times every statement (asyncpg's query logger, with its clock swapped for `perf_counter`). Medians, in ms:

| | durable commit | async commit |
|---|---|---|
| 12 statements inside the transaction (`BEGIN` … `pg_notify`) | 7.1 | 5.5 |
| `COMMIT` | **2.24** (p90 11.3) | 0.50 (p90 0.7) |
| Pool connection reset after release | 0.67 | 0.47 |
| **Whole `run_op`** | **10.4** (p90 25.4) | **7.2** (p90 9.0) |

The board row is locked from the first `UPDATE boards … seq = seq + 1` until `COMMIT` returns, so the lock hold is the statement round trips plus the commit. With one op at a time, a lock hold of about 10 ms means about 100 ops/s per board. Calling `run_op` directly from 8 concurrent tasks, with no WebSockets or fan-out, measured **84 ops/s** on one board.

## Ramp: one board

Medians of 3 runs. "Not served" counts ops the client shed (over 400 in flight on one socket) or that had no reply 5 s after the step.

**1 worker, durable commit**

| offered ops/s | p50 ms | p95 ms | p99 ms (min–max of 3) | lock waiters (avg) | not served |
|---|---|---|---|---|---|
| 10 | 40 | 60 | 76 (70–92) | 0.0 | 0 |
| 20 | 41 | 102 | 121 (112–137) | 0.2 | 0 |
| 30 | 52 | 122 | 175 (127–570) | 0.6 | 0 |
| 40 | 665 | 2,667 | 3,030 (1,116–3,654) | 5.8 | 0 |

**2 workers, durable commit**

| offered ops/s | p50 ms | p95 ms | p99 ms (min–max of 3) | lock waiters (avg) | not served |
|---|---|---|---|---|---|
| 10 | 40 | 74 | 91 (68–182) | 0.1 | 0 |
| 20 | 59 | 113 | 144 (143–161) | 0.4 | 0 |
| 30 | 76 | 157 | 200 (188–243) | 1.2 | 0 |
| 40 | 1,892 | 3,803 | 4,065 (1,094–5,235) | 6.0 | 0 |

**1 worker, async commit** (`synchronous_commit = off`)

| offered ops/s | p50 ms | p95 ms | p99 ms (min–max of 3) | lock waiters (avg) | not served |
|---|---|---|---|---|---|
| 10 | 32 | 51 | 58 (42–65) | 0.0 | 0 |
| 20 | 30 | 52 | 68 (52–109) | 0.1 | 0 |
| 30 | 32 | 65 | 94 (76–121) | 0.3 | 0 |
| 40 | 33 | 73 | 107 (97–115) | 0.7 | 0 |
| 50 | 38 | 102 | 249 (128–334) | 1.2 | 0 |
| 65 | 36 | 104 | 215 (163–240) | 1.5 | 0 |
| 80 | 32 | 155 | 307 (154–312) | 1.9 | 0 |
| 100 | 39 | 211 | 326 (239–1,515) | 3.1 | 0 |
| 125 | 105 | 398 | 731 (489–1,070) | 5.2 | 0 |
| 150 | 2,465 | 5,170 | 5,762 (3,179–7,037) | 6.3 | 312 |

## Many boards

Is 35 ops/s a limit per board, or for the whole server? Every board here runs at 20 ops/s with 8 sockets, on 2 workers with durable commits. Each count of boards is one 15 s run, so treat the step-to-step differences as noise of about ±50%.

![p99 by number of boards running at once, each at 20 ops/s](loadtest/boards.svg)

| boards | total ops/s served | p50 ms | p95 ms | p99 ms | lock waiters (avg, all boards) | not served |
|---|---|---|---|---|---|---|
| 1 | 19.9 | 58 | 132 | 166 | 0.4 | 0 |
| 2 | 40.1 | 108 | 246 | 345 | 2.4 | 0 |
| 4 | 80.1 | 127 | 367 | 565 | 7.3 | 0 |
| 8 | 159.7 | 103 | 283 | 406 | 10.5 | 0 |

Eight boards together served **160 ops/s**, about 4.5× what one board can take, and nothing went unserved. So the hard ceiling is per board: each board has its own row lock and its own queue. The boards aren't free of each other, though. p99 roughly doubles to triples from 1 board to many, because they share the two workers' event loops, the connection pools and the WAL flush (commits from every board queue on the same fsync).

## Reading the results

**The board row lock is the ceiling, as designed.** These three observations show it:
- At the knee, an average of about 6 backends are waiting on a lock.
- Sampling at 25 ops/s on 2 workers, the waits are on the boards row: `transactionid` and `tuple` waits on the seq-bump `UPDATE`. Nothing else in the op contends.
- A second worker doesn't raise the knee (30 → 40 ops/s breaks both configurations), because every op on a board takes the same row lock whichever process sent it.

**Under load, each op holds the lock much longer than its 10 ms uncontended cost.** One op at a time takes 10 ms, but the knee sits near 35 ops/s, which implies about 28 ms of lock hold per op. The same sampling showed where the holder's time goes:

| Holder state | Share of time |
|---|---|
| Idle in its transaction, waiting for its worker to send the next statement | about 48% |
| In `WALSync`, at commit | about 30% |
| Executing | about 20% |

Two effects stack:
- **Commits queue on the WAL flush.** A durable commit waits for fsync, and while the holder waits, nobody else can take the board. Docker Desktop's virtual disk makes that flush slow and spiky (p90 11 ms against a 2.2 ms median). Async commit removes that wait and moves the knee from about 35 to about 125 ops/s.
- **Every statement waits for its worker's event loop.** The lock holder's 12 statements each need the worker's event loop to come back around. That loop is also reading frames from 8 sockets, fetching the op log after each NOTIFY, and rendering and sending 8 frames per op. The direct `run_op` test, without any of that, reached 84 ops/s.

**What would raise the ceiling**, roughly in order of payoff for effort:

1. **Fewer round trips under the lock.** The op does 12 statements while holding the board row; most could become one: a CTE, or a SQL function per op that bumps the seq, writes the rows, appends to the log and notifies. The lock hold would then be about one round trip plus the commit, and the event-loop wait would hit once instead of 12 times. That's a real change, though: every invariant in `ops.py` would move into SQL, which is harder to read and test, and transparency is the point of this codebase.
2. **Undo bookkeeping outside the critical section.** Three of the 12 statements maintain `undo_steps` (trim, insert, clear redo). They need the op's transaction for atomicity, but they could be one statement instead of three.
3. **Faster durable commits.** On Linux with a local NVMe disk, an fsync is typically well under a millisecond, so the WAL share of the lock hold mostly disappears without giving up durability. `synchronous_commit = off` is the cheap version, but a crash can then lose the last few hundred milliseconds of acknowledged ops, which an acknowledged op should never do (EDGE F6 is the clean-restart version of that promise). I wouldn't turn it on.
4. **Batching:** one transaction, one seq bump and one fsync for several queued ops on the same board. This raises throughput a lot, but it complicates per-op errors and idempotency, and it isn't needed at 10× headroom.
5. **Finer-grained ordering (a seq per column, or per note).** This would let unrelated edits run in parallel, but it gives up the single total order per board that makes the client's sync simple (gap detection, the snapshot seq, undo preconditions). It isn't worth it for a retro board.

**What this doesn't measure:**
- Linux hosts.
- uvloop (not available on Windows).
- Network latency between client and server (everything is on localhost).
- Many clients per board beyond 8: fan-out cost grows with sockets per board.
- Deployment on Fly, where the database is a network hop away and every round trip under the lock gets more expensive. That makes item 1 the one to do first in production.
