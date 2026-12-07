# retro-room

A real-time retrospective board for small teams on a call: write notes privately, reveal, group, dot-vote, discuss and record action items, all live across every participant.

Built in React 19 + TypeScript + Vite, FastAPI, PostgreSQL 16 (asyncpg, raw SQL) and plain WebSockets, with no sync or CRDT libraries. The concurrency model (per-board serialized ops, commit-ordered broadcasts, DB-enforced vote budgets, per-recipient visibility) is the point of the project.

Spec: [`docs/PRD.md`](docs/PRD.md) · concurrency contract: [`docs/EDGE_CASES.md`](docs/EDGE_CASES.md)

## Run it

Requirements: Docker (with compose v2).

```sh
docker compose up --build
```

Open http://localhost:5173, sign up and create a retro. The stack is `db` (Postgres 16, published on host port **5433**), `server` (FastAPI on 8000) and `client` (Vite dev server on 5173, which proxies `/api` and `/ws` to the server, so cookies are same-origin and no CORS is needed).

### Two users on one machine

Sessions are cookies, so one browser profile is one user. Use **http://localhost:5173** for user A and **http://127.0.0.1:5173** for user B: they're different origins, so the browser keeps a separate cookie jar for each. Both origins are on the server's WebSocket Origin allow-list.

### Develop and test without Docker for the app

```sh
pwsh -NoProfile -File scripts/setup.ps1        # server/.venv + client/node_modules (idempotent)
docker compose up -d db                        # Postgres on 127.0.0.1:5433
server/.venv/Scripts/python -m uvicorn app.main:app --app-dir server --reload   # (bin/python on macOS/Linux)
npm run dev --prefix client
pwsh -NoProfile -File scripts/check.ps1 -Tier full   # ruff, pytest, tsc, vite build
```

Tests run against a separate `retro_test` database (created on first run, truncated before every test) and a real uvicorn server started by a fixture, so concurrent clients actually race on the database.

## How sync works (short version)

1. **One transaction per op, serialized per board.** Every mutating WebSocket op starts with `UPDATE boards SET seq = seq + 1 … RETURNING …`, with the membership check in the same statement. That row lock serializes all writes to one board and makes `seq` a gap-free, commit-ordered counter. Further locks are always taken in the order board → groups (id) → notes (id) → member rows.
2. **Rules are checked under that lock.** Phase gates, the facilitator check and the vote budget are read from the locked row, so a vote 5 ms after `vote → discuss` is rejected whole. The budget is a conditional `UPDATE … WHERE votes_used < budget`, so double-clicks and multiple tabs can't overspend.
3. **Persist, then broadcast, in seq order.** Broadcasts happen only after commit. Each board room has one sender task that delivers results strictly by `seq`, even when handlers finish out of order. Each socket has a bounded queue with a send timeout, so a slow client gets dropped (and resyncs) instead of stalling the room.
4. **Clients apply frames in seq order.** A gap is buffered for 500 ms, then the client asks for a fresh snapshot. Every (re)connect starts from a snapshot.
5. **Optimistic UI, server truth.** The client keeps server-confirmed state plus a list of pending ops, and renders the pending ops on top. A confirmation or rejection (matched by `op_id`) just removes the op from the list, which is the whole rollback.
6. **Per-recipient visibility.** One function, `present_note`, decides whether a viewer sees a note's text. Snapshots, broadcasts and error payloads all go through it. During `write` other people's notes are placeholders with no text or length, and `write → group` reveals everything in one seq.
7. **Conflict policy.** Note text uses compare-and-set on a version (a lost edit is shown, never merged silently). Moves and grouping are last-writer-wins under the board lock, with the target re-resolved inside the transaction. Creates use client UUIDs and votes record their `op_id`, so retries apply once.
8. **Timer.** `timer_ends_at` is set from database time. Clients show `ends_at − (now + offset)`, with the offset measured from the server clock at snapshot and on each heartbeat.

## Known limitations

- **Single server process.** Rooms live in memory in one uvicorn process. Horizontal scale (Postgres `LISTEN/NOTIFY` fan-out) is phase 3 and not started.
- **The board row lock is the throughput ceiling per board.** It's fine at 2–8 people; it would not be for hundreds of writers on one board.
- **Stepping back from `group` to `write` re-hides text** (visibility always follows the current phase), including group titles.
- **Votes are refunded when their target stops being a top-level item** (a voted note gets grouped, a voted group dissolves). This can only happen after stepping back from `vote` to `group`.
- **Logout closes the sockets of that session only**, not other browsers the same user is logged in on.
- **The server clock and the database clock are assumed to agree** (they share a host in docker-compose). Snapshots report database time; heartbeat pongs report server time.
- No mobile/touch drag and drop, no export, no share links (out of scope per the PRD).

## Dependencies beyond the fixed stack

- **websockets** (test client only). It's already installed as part of `uvicorn[standard]`, and the race tests need real sockets against a real server.
- **anyio's pytest plugin** for async tests. anyio ships with Starlette, so this adds no package.
