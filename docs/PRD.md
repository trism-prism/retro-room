# retro-room: PRD

A real-time retrospective board for a small team on a call. Everyone writes notes privately, the facilitator reveals them, the team groups and dot-votes, then discusses the top items and records action items.

This is the single source of truth for product and technical design. Task specs in `docs/tasks/` define per-phase acceptance criteria. `docs/EDGE_CASES.md` is the concurrency and failure contract that the code and tests reference by ID (C1, W3, …).

## 1. Why this project exists

It is a practice build in the style of a real-time, full-stack take-home (3-hour build, then a 1-hour code review where an engineer questions you on races, locks and tradeoffs), and it doubles as a portfolio piece. The constraints below copy that format on purpose:

- **Fixed stack.** React 19 + TypeScript + Vite / FastAPI + Python 3.12 + uvicorn / PostgreSQL 16 via asyncpg / FastAPI's built-in (Starlette) WebSockets / docker-compose. Don't swap the framework or the database.
- **No libraries that solve the core problem.** No Yjs, Automerge, Liveblocks, Socket.IO rooms, react-beautiful-dnd-style sync helpers, or ORMs that hide the transaction boundaries. Small, focused libraries are fine: argon2-cffi, react-router-dom, pydantic.
- **Correctness and robustness under the deployment context matter more than extra features.**
- **Every design decision must be defensible line by line.** If a lock, a transaction boundary or an ordering rule can't be explained, it doesn't belong in the code.

The interesting problems here go beyond last-writer-wins: **invariants that must hold under concurrency** (vote budgets, phase gates), **per-recipient visibility** (private notes), **structural merges** (grouping), and **one server-controlled clock** (the timer).

## 2. Deployment context

- A team of **2–8 people on a video call**, each on their own laptop, all on the same board.
- A session runs **30–60 minutes**. Activity is bursty: everyone writes at once, then everyone drags at once, then everyone votes in the same 30 seconds after the facilitator says "you have one minute."
- **Phase boundaries are the hot spot.** People keep clicking while the facilitator advances.
- Network is ordinary home Wi-Fi: brief drops, laptops sleeping, one person on a slow connection.
- Teams **reopen old retros** weeks later to check what they decided and whether action items got done.

## 3. Users and roles

- **Member:** any user invited to a retro. Can write, group, vote, add action items within the rules of the current phase.
- **Facilitator:** exactly one member per retro (initially the creator). A member in every way, plus: advances or rewinds phases, controls the timer, sets the vote budget before voting starts, and can hand the facilitator role to another member.

No other roles. No share-by-link. No anonymous access. (The phase 3 demo sandbox gives each visitor a real, throwaway account with its own session, so every request is still authenticated.)

## 4. Features

### 4.1 Phase 1: core (the "3-hour prompt" scope)

1. **Accounts.** Signup (username + email + password), login, logout. Server-side sessions in an httpOnly, SameSite=Lax cookie. Only a hash of the session token is stored. Passwords use argon2, hashed off the event loop.
2. **Retros.** Create a retro (title). List retros I'm a member of, newest activity first, with phase badges. Open one.
3. **Invites.** Invite an existing user by username or email (case-insensitive). Idempotent: inviting an existing member or yourself is a no-op 200, and an unknown user is a readable 404.
4. **Columns.** Fixed three: *Went well*, *To improve*, *Ideas*. Columns are not editable in phase 1.
5. **Notes.** Add, edit (own notes only) and delete (own notes only; the facilitator can delete any note) in the `write` phase. A note is plain text, 1–280 chars.
6. **Phases.** `write → group → vote → discuss → closed`. Only the facilitator advances. The facilitator may also step back one phase, except out of `closed`, which is final. Phase changes are broadcast and shown to everyone at once.
7. **Private writing.** During `write`, each user sees full text only for their own notes. Other people's notes show as placeholders: column, author color/initial, no text and no length. On entering `group`, all text is revealed.
8. **Grouping (in `group` phase).** Drag a note onto another note to create a group, or onto a group to join it. Drag a note out of a group to ungroup it. A group with one note left dissolves automatically. Groups have an editable title (default: the first note's text, truncated). Groups live inside one column. Dropping onto a note in another column moves the dragged note to that column first.
9. **Dot voting (in `vote` phase).** Each member has a budget (default 3, facilitator-settable 1–10 before `vote` starts). A vote targets a *top-level item*: an ungrouped note or a group. Votes can be stacked on one item and taken back. The UI shows my remaining votes and my votes per item. Other people's votes are hidden until `discuss`.
10. **Timer.** The facilitator can start a countdown (1–30 min), add one minute, or cancel. All clients show the same remaining time to within ±1 s, regardless of local clock skew. When it reaches zero it shows "Time's up" but does **not** change the phase.
11. **Discuss.** Top-level items sorted by total votes (ties broken by creation order) and shown with vote totals. Anyone can add **action items** (text, optional owner from the members, done checkbox), and anyone can toggle done or edit them.
12. **Presence.** A list of members currently connected to this board (deduped by user, with a count of their tabs). It updates within ~2 s of a join or leave.
13. **Persistence.** Everything above survives a server restart and is shown on reopen. A `closed` retro is read-only, except that action-item done toggles stay editable so teams can tick items off later.

### 4.2 Phase 2: polish (portfolio quality)

- Race tests for every C-series edge case that is race-dependent (see `docs/EDGE_CASES.md`).
- `scripts/simulate.py`: N scripted WebSocket clients hammer one board through every phase, then assert every client's state equals a fresh snapshot equals the DB.
- README: what it is, a GIF, how to run, architecture diagram, WS protocol tables, the sync model, key decisions, known limitations, a code tour.
- GitHub Actions CI running `scripts/check.ps1 -Tier full` against a Postgres service container.
- UX polish: keyboard shortcuts for adding notes, an empty state per column, a connection status pill, optimistic-update rollback animations, a dark theme.

### 4.3 Phase 3: full portfolio build (approved by the owner 2026-12-07; task specs `docs/tasks/v3-*.md`)

- Horizontal scale: several uvicorn workers. Fan-out via Postgres `LISTEN/NOTIFY` on a per-board channel carrying `(board_id, seq)`. Each worker re-reads and filters per recipient locally.
- Per-user undo/redo with server-side op logs (inverse ops through the normal path).
- Retro templates (custom columns), carrying over unfinished action items from the previous retro.
- Deployed demo (Fly.io or Railway, deployed by the owner only) with seeded demo accounts. Hosting changed 2026-12-08 to Koyeb's free instance + Neon's free plan (`docs/DEPLOY.md`); the Fly config stays as the paid alternative. Extended 2026-12-08: "Try the demo" gives each visitor a private sandbox with simulated teammates (`docs/tasks/v3-7-demo-sandbox.md`).
- A load-test write-up: ops/s per board before p99 latency degrades, and where the board row lock becomes the ceiling.

### 4.4 Out of scope (all phases unless phase 3 says otherwise)

Rich text, co-editing text inside one note, images or attachments, roles beyond facilitator/member, share links, export, mobile/touch, zoom or pan, notifications/email, anonymity beyond the `write`-phase hiding.

## 5. Technical design

### 5.1 Topology

```
Browser (React) ──REST /api──▶ FastAPI ──▶ Postgres
      │                           │
      └────WS /ws?board=<id>──────┘  (one socket per open board; all board ops + presence)
```

The browser talks only to the Vite dev server, which proxies `/api` and `/ws` to FastAPI. So cookies are same-origin and CORS isn't needed. For a second user on one machine, use `127.0.0.1:5173` alongside `localhost:5173` (different origin, separate cookie jar).

Phase 1–2: a **single uvicorn process**, with board rooms held in an in-memory `dict[board_id, Room]`. This limitation is documented, and phase 3 removes it.

Phase 3 (implemented in `feat/v3-oplog-fanout`): any number of uvicorn workers. Every op writes a `board_ops` row and a `NOTIFY` in its own transaction; each worker listens, reads the log in seq order and renders per recipient. Presence lives in a table with heartbeats. See README "Sync model" and EDGE M1–M6.

### 5.2 Data model (sketch; the implementer finalizes it, keeping the invariants)

- `users(id uuid pk, username citext unique, email citext unique, password_hash, created_at)`
- `sessions(token_hash pk, user_id fk, expires_at)`
- `boards(id uuid pk, title, phase text check in (...), seq bigint not null default 0, facilitator_id fk users, vote_budget int check 1..10, timer_ends_at timestamptz null, created_at, updated_at)`
- `board_members(board_id, user_id, votes_used int not null default 0, joined_at, pk(board_id,user_id), check (votes_used >= 0))`. The `votes_used <= vote_budget` check is enforced in the same transaction against the locked board row (it's a cross-table invariant, so a CHECK can't express it directly; see 5.4).
- `notes(id uuid pk /*client-generated*/, board_id fk, column_key check in (...), author_id fk, text check length 1..280, group_id uuid null fk, version int not null default 1, deleted bool default false, created_at)`
- `groups(id uuid pk, board_id fk, column_key, title check length 1..120, deleted bool default false, created_at)`
- `votes(board_id, user_id, target_id uuid, count int check count > 0, pk(board_id,user_id,target_id))`. Here `target_id` is a note id or a group id.
- `applied_ops(board_id, op_id uuid, pk(board_id, op_id))` for idempotent non-create ops (votes)
- `action_items(id uuid pk, board_id fk, text check 1..280, owner_id fk null, done bool, created_by, created_at)`

All IDs from the client are validated as UUIDs and **always scoped by `board_id`** in queries. An id from another board is "not found."

### 5.3 The sync model (the core of the interview defense)

1. **One transaction per op, serialized per board.** Every mutating WS op starts with
   `UPDATE boards SET seq = seq + 1, updated_at = now() WHERE id = $1 RETURNING seq, phase, facilitator_id, vote_budget`
   after checking membership in the same statement or transaction. This takes the board row lock, so all writes to one board are serialized, and `seq` is a commit-ordered, gap-free counter per board. Other row locks are always taken *after* the board row, in a fixed order: groups by id, then notes by id. No deadlocks.
2. **Phase gates are checked under the lock.** The phase read by `RETURNING` is the phase at the moment this op commits. A vote that arrives 5 ms after the facilitator advanced to `discuss` is rejected deterministically, not half-applied.
3. **Persist, then broadcast.** Broadcast happens only after commit. A client never sees state that isn't in the DB.
4. **Ordered delivery with gap detection.** Every broadcast carries the board `seq`. Each client tracks `lastSeq`. A frame with `seq == lastSeq + 1` is applied. A higher seq is buffered briefly (≤500 ms), then the client sends `resync` if the gap hasn't filled. A frame with `seq <= lastSeq` is dropped. On the server, broadcasts for one board are queued and sent in `seq` order by one sender task per room (so two handlers committing 7 then 8 can't deliver 8 before 7). **Tradeoff to defend:** the whiteboard-style alternative is a per-entity version filter (LWW per object). Here, global ordering is needed because ops touch several entities at once: a merge changes notes and groups, a vote changes the votes and the voter's budget.
5. **Optimistic UI, server truth.** The client applies its own op immediately and tags it with `op_id`. The server's broadcast (which includes `op_id` for the sender) confirms it. On a rejection, the server replies `error {op_id, code, detail}` plus the authoritative state of the touched entities, and the client rolls back that op. If rollback is ambiguous, the client resyncs from a snapshot.
6. **Snapshot on every (re)connect.** The first frame is `snapshot {seq, server_now, me, board, members, notes, groups, my_votes, vote_totals?, action_items, presence}`, filtered for the recipient (5.5). Every reconnect starts from a snapshot, never from a replay.
7. **While disconnected, editing is disabled** ("Reconnecting…" banner, with exponential backoff and jitter, capped at 10 s). Nothing is shown as saved unless it was saved.

### 5.4 Per-feature concurrency rules

| Concern | Rule |
|---|---|
| Note create | Client UUID, `INSERT … ON CONFLICT (id) DO NOTHING`. A retry is a no-op that still returns the canonical row. |
| Note text edit | **Compare-and-set.** The op carries `expected_version`. `UPDATE … WHERE id=$ AND version=$expected AND NOT deleted RETURNING version`. On 0 rows, reply `conflict` with the current note, and the client shows "Note changed by someone else" with the current text. Text edits aren't merged silently, because losing someone's sentence is worse than a prompt. |
| Note move / group / ungroup | **Last writer wins** under the board lock. The target (group or note) is re-resolved *inside* the transaction: if the target group was just dissolved or deleted, the op is rejected with `target_gone` and the client snaps back. |
| Group auto-dissolve | In the same transaction as the op that leaves a group with ≤1 note: mark the group deleted and ungroup the remaining note. Votes can't exist on groups at this point (grouping is only allowed in `group`, votes only in `vote`). |
| Vote / unvote | Phase must be `vote` (checked under the lock). Lock the member row (`SELECT … FOR UPDATE` on `board_members`). Check `votes_used + 1 <= vote_budget` from the locked board row. Upsert into `votes`, increment `votes_used`. Ops carry `op_id`, recorded in `applied_ops` in the same transaction, so a retried vote is applied once. Unvote never takes `count` below 0 or `votes_used` below 0. |
| Vote budget change | Allowed only before `vote`. Rejected otherwise. |
| Phase change | Facilitator only, checked under the board lock. **`write → group` is the reveal:** the broadcast for it is a full per-recipient snapshot (`phase_changed` + the revealed notes). Stepping back from `vote` to `group` keeps the votes; votes on a group that's later dissolved get refunded in the same transaction. |
| Facilitator handoff | Only the current facilitator, to a current member, under the board lock. |
| Timer | Start/extend/cancel are facilitator ops that set `timer_ends_at` from **DB time** (`now() + interval`). Clients compute `remaining = ends_at − (Date.now() + offset)`, where `offset = server_now − client_now` measured at the snapshot (and refreshed by a ~30 s heartbeat). The value lives in the DB, so it survives restart. |
| Action items | Create is idempotent by client UUID. Text edits are LWW (low contention, documented). Done toggles set an explicit value (`done: true/false`), not a toggle, so a retried frame is idempotent. |
| Delete note | Tombstone (`deleted = true`). A late edit or move on a deleted note gets `gone`, never a resurrection. Deleting is allowed only in `write`. |

### 5.5 Per-recipient visibility

During `write`, a note's `text` is sent only to its author. Everyone else gets `{id, column_key, author_id, placeholder: true}`. This applies to **every path that emits a note**: snapshots, broadcasts and error-reply "current state" payloads. The filter is one function (`present_note(note, viewer, phase)`) called at the serialization boundary, never ad hoc. Vote totals are hidden until `discuss` by the same mechanism (during `vote`, each viewer gets only their own votes).

### 5.6 WebSocket protocol (initial; the implementer finalizes it in README tables)

Handshake: `GET /ws?board=<uuid>`. The server checks the Origin allow-list, the session cookie and board membership *before* accepting. On failure it closes with 1008. Inbound frames are a Pydantic discriminated union on `type`, with strict limits (finite numbers, UUIDs, max lengths, no server-owned fields). A malformed frame gets an `error` reply to the sender only, and the socket stays open.

Client → server: `note.create`, `note.edit {expected_version}`, `note.move {column_key, group_id|null, onto_note_id|null}`, `note.delete`, `group.rename`, `vote.add`, `vote.remove`, `phase.set {to}`, `budget.set`, `timer.start {minutes}`, `timer.extend`, `timer.cancel`, `facilitator.set {user_id}`, `action.create`, `action.update`, `resync`, `ping`. Every mutating op carries `op_id`.

Server → client: `snapshot`, `op` (`{seq, op_id?, kind, changes: {notes?, groups?, board?, my_votes?, members?, action_items?}}`, already filtered for the recipient), `presence {users}`, `error {op_id?, code, detail, current?}`, `pong {server_now}`.

### 5.7 Robustness requirements

- A slow or dead socket must never block fan-out. Each connection has a bounded outbound queue and a send timeout; on overflow or timeout it's dropped, and the client reconnects and resyncs.
- An exception while handling one frame rolls back that transaction, replies `error` and keeps the receive loop alive.
- DB constraint errors map to readable 4xx responses (REST) or `error` frames (WS), never a 500 or a closed socket.
- Cold start: the server waits for Postgres health and applies an idempotent `schema.sql` under an advisory lock.
- A logged-out session's open sockets are closed (the reference's known gap, closed here).

## 6. Non-functional

- **Latency:** an op round trip is <100 ms locally at 8 users × ~5 ops/s burst.
- **Limits:** ≤8 members active per board (soft), ≤500 live notes per board, a WS frame ≤16 KB.
- **Security:** argon2, httpOnly cookie, Origin check on WS, every query scoped by board membership, no client-trusted ids or roles.
- **Testing:** pytest against a real Postgres (a separate test DB, truncated per test). In-process WS clients via httpx/Starlette TestClient or real `websockets` against uvicorn, for race tests that need true concurrency.

## 7. Success criteria

- Phase 1: `docs/tasks/v1-core.md` acceptance list passes.
- Phase 2: `docs/tasks/v2-polish.md` acceptance list passes.
- The owner can answer every question in `docs/REVIEW_DRILL.md` without looking at the code.
