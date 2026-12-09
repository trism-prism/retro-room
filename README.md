# retro-room

**A real-time retrospective board where every concurrency rule is enforced by the database and proven by race tests.** Write privately, reveal, group, dot-vote, discuss, record action items, all live for a team on a call.

![Two real browsers side by side, the facilitator in the dark theme and a teammate in the light one: private writing, reveal, drag to group, vote, discuss, an action item appearing on both](docs/media/demo.gif)

React 19 + TypeScript + Vite · FastAPI + Python 3.12 · PostgreSQL 16 through asyncpg with raw SQL · plain WebSockets. There are no sync, CRDT, realtime or drag-and-drop libraries: the sync model is the point of the project.

Spec: [`docs/PRD.md`](docs/PRD.md) · concurrency contract: [`docs/EDGE_CASES.md`](docs/EDGE_CASES.md) · deploy: [`docs/DEPLOY.md`](docs/DEPLOY.md) · load test: [`docs/LOADTEST.md`](docs/LOADTEST.md)

**Live demo:** [retro-room.onrender.com](https://retro-room.onrender.com) (free tier on Render; the first visit after a quiet spell takes up to a minute to wake). Click **Try the demo**: no signup, a private retro with two simulated teammates who write, group and vote alongside you.

---

## Run

Requirements: Docker with compose v2.

```sh
git clone https://github.com/trism-prism/retro-room.git
cd retro-room
docker compose up --build
```

Open **http://localhost:5173**, sign up and create a retro. To be a second person at the same time, open **http://127.0.0.1:5173** in the same browser. It's a different origin, so it has its own cookie jar and therefore its own login. Invite the second user by username or email from the board header.

Services: `db` (Postgres 16, published on host port **5433** so it doesn't clash with a local Postgres), `server` (uvicorn on 8000, two worker processes), `client` (Vite dev server on 5173, which proxies `/api` and `/ws` to the server, so cookies are same-origin and no CORS is needed).

### Develop and test

```sh
pwsh -NoProfile -File scripts/setup.ps1              # server/.venv + client/node_modules (idempotent)
pwsh -NoProfile -File scripts/check.ps1 -Tier full   # ruff, pytest, client tests, tsc, vite build
server/.venv/Scripts/python scripts/simulate.py --users 8 --seconds 60 --restart --workers 2   # bin/python on macOS/Linux
```

`check.ps1` starts `docker compose up -d db` itself if needed. CI runs the same script against a `postgres:16` service container (`.github/workflows/check.yml`).

### Load test

```sh
server/.venv/Scripts/python scripts/loadtest.py ramp --workers 1 --rates 10,20,30,40 --out docs/loadtest/ramp-w1.csv
server/.venv/Scripts/python scripts/loadtest.py profile --out docs/loadtest/profile-durable.csv
```

An open-loop load generator: it starts its own workers, puts one board in `group`, and sends `note.move` from 8 sockets at fixed rates, recording round-trip percentiles and lock waiters. The full set of experiments and the reasoning about the ceiling are in [`docs/LOADTEST.md`](docs/LOADTEST.md). It isn't part of `check.ps1`: it takes minutes, and its numbers depend on the machine.

### Production image

```sh
docker build -t retro-room:prod .                          # client build + server, one origin
docker run --rm -e DATABASE_URL=... retro-room:prod python -m app.migrate
docker run -p 8080:8080 -e DATABASE_URL=... -e ALLOWED_ORIGINS=http://127.0.0.1:8080 -e COOKIE_SECURE=0 retro-room:prod
DEMO_PASSWORD=... server/.venv/Scripts/python scripts/seed_demo.py http://127.0.0.1:8080
```

The root `Dockerfile` serves the built SPA, `/api` and `/ws` from one uvicorn process group, so production has the same single origin as development. CI builds it, runs it against Postgres and seeds the demo through it twice (`scripts/smoke_image.sh`). It's hosted free on Render with a Neon database: setup, free-tier limits and why there's no keep-alive pinger are in [`docs/DEPLOY.md`](docs/DEPLOY.md).

---

## Architecture

```mermaid
flowchart LR
  subgraph Browser
    UI["React UI"] --> Store["BoardStore: confirmed state + pending ops, seq ordering, gap buffer"]
  end
  Store <-->|"WS /ws?board=id: ops, snapshots, presence"| Vite["Vite dev server (proxy)"]
  UI -->|"REST /api: auth, retros, invites"| Vite
  Vite --> W1
  Vite --> W2
  subgraph W1["uvicorn worker 1"]
    Ops1["run_op: one transaction per op"] --> Room1["Room per board: seq-ordered sender"]
    Room1 -->|"render per recipient (present_note)"| Q1["socket queues"]
  end
  subgraph W2["uvicorn worker 2"]
    Ops2["run_op"] --> Room2["Room per board"]
    Room2 --> Q2["socket queues"]
  end
  Ops1 -->|"bump seq, write rows + board_ops row + NOTIFY, one transaction"| PG[("Postgres 16")]
  Ops2 --> PG
  PG -->|"LISTEN board_ops: doorbell"| Room1
  PG -->|"LISTEN board_ops"| Room2
  Room1 -->|"read board_ops WHERE seq > last"| PG
  Room2 -->|"read board_ops WHERE seq > last"| PG
```

Any number of uvicorn workers serve the same board (`WEB_CONCURRENCY`, 2 under docker-compose). Each worker holds a `dict[board_id, Room]` for the boards it has sockets on. Each room has one sender task, and each socket has a bounded outbound queue with its own writer task. No worker delivers from its own in-memory result: every op is committed together with a row in the `board_ops` log and a `NOTIFY`, and every worker, including the one that ran the op, delivers by reading the log in seq order.

## Sync model

1. **One transaction per op, serialized per board.** Every mutating op starts with `UPDATE boards SET seq = seq + 1, updated_at = now() WHERE id = $1 AND <caller is a member> RETURNING …`. The board row lock serializes all writes to that board, so `seq` is a gap-free, commit-ordered counter (a rolled-back op rolls its increment back too). Any further locks follow one order: **board → groups (id asc) → notes (id asc) → member rows**.
2. **Rules are checked under that lock.** Phase gates, the facilitator check and the budget are read from the row `RETURNING` gave back, which is the state at the moment this op commits. A vote that arrives 5 ms after `vote → discuss` is rejected whole.
3. **Persist, then broadcast, in seq order, from the op log.** Each op writes its changed rows to `board_ops` and queues `NOTIFY board_ops` in its own transaction. Postgres delivers notifications only on commit, and because the board row lock is held until commit, log rows become visible in seq order with no gaps. On every worker, the room's sender treats the notification as a doorbell, then reads `board_ops WHERE seq > last ORDER BY seq` and renders each row per recipient. A lost notification (the listener reconnecting) costs latency, never data: on reconnect every room re-reads the log, and a slow poll is the last resort. A seq that never appears is waited for, then skipped after 1 s so clients resync.
4. **Per-recipient rendering.** A result holds raw rows, and the sender renders them once per recipient. `present_note(note, viewer, phase)` is the only code that serializes a note. Phase changes broadcast a full per-recipient **snapshot** at their seq, so `write → group` reveals every note in one step.
5. **Clients apply frames in seq order.** `seq == last + 1` is applied, anything older is dropped, and anything newer is buffered for up to 500 ms before the client sends `resync`. Snapshots are complete state, so they replace rather than queue. Every (re)connect starts from a snapshot, never a replay.
6. **Optimistic UI, server truth.** The client keeps confirmed state plus a list of pending ops and renders the pending ops on top. A confirmation or rejection (matched by `op_id`) removes the op from the list, which is the whole rollback, with no flicker. After a reconnect, idempotent ops are resent and the rest are dropped.
7. **Offline means read-only.** "Reconnecting…" banner and status pill, exponential backoff with jitter capped at 10 s, and all editing disabled until the next snapshot.

## Templates and carry-over

A retro's columns are data, chosen when it's created: a built-in template (Went well / To improve / Ideas, Start / Stop / Continue, Mad / Sad / Glad, 4 Ls), one of your own (`GET/POST/DELETE /api/templates`), or columns given inline (1–6 columns, keys `[a-z0-9_]{1,24}`, colors from a fixed palette so contrast holds in both themes). Ops check every `column_key` against the board's columns under the board lock. `POST /api/retros` also takes `carry_from`: the earlier retro's unfinished action items are copied in the same transaction that creates the new one, along with its members (so every owner stays valid), and show a "from <retro>" badge.

## Try the demo: a sandbox per visitor

A public link with shared demo accounts falls apart: the first visitor to close a retro ruins it for the next, and someone arriving alone sees nothing happen in real time. So `POST /api/demo` (the **Try the demo** button) builds a private sandbox for each visitor: a throwaway guest account, two simulated teammates, a closed retro to look around, and a live one with last sprint's unfinished action items carried over. It takes well under a second.

- **Everything goes through the op path.** The sandbox is built with `run_op`, `insert_board` and `add_member`, the same code a browser's ops and REST calls reach, so the seq, op log and undo bookkeeping are real and there's no second way to write a board.
- **The teammates are server-side drivers.** While the visitor has the live retro open, a task on that worker takes one step every few seconds based on the board's state: write a note (which the visitor sees as "Someone is writing…" until Group), group two notes, spend votes, add an action item. They show as online through the same presence table as real tabs.
- **Two drivers can't double anything.** Notes and the action item have fixed ids, each vote has a fixed `op_id`, and one-off steps (the group, its title, the action item) are claimed with a single conditional `UPDATE … RETURNING`. So a second tab on another worker, or a reload, starts a second driver that changes nothing.
- **Sandboxes are closed and temporary.** Guests can't invite anyone and can't be invited; they can't log in with a password; their session ends with the sandbox. A cleanup deletes expired sandboxes (24 h) under an advisory lock. Starting one is rate limited per IP and capped globally.

## Design and accessibility

The look is paper notes on a desk: a warm charcoal desk in the dark theme (the default) or warm paper in the light one. Notes are cards with a strip of their column's color, and one accent, marker yellow, marks the next action and keyboard focus. The type is Atkinson Hyperlegible Next for reading and Bricolage Grotesque for the wordmark and headings, both self-hosted (bundled from `@fontsource-variable`, no font CDN). Spacing, radius, motion and type are CSS variables in `client/src/styles.css`, with no UI kit. Screenshots of every phase in both themes, plus narrow widths, are in [`docs/media/design/`](docs/media/design/).

- **Contrast is computed, not eyeballed.** Every text and background pair meets WCAG AA in both themes, and column colors are at least 3:1 against the surfaces they sit on. That's why templates choose a palette color by name, never a hex value. axe-core reports no violations on any page in either theme, and Lighthouse accessibility scores 100 on the board page in write, vote and discuss.
- **Everything you can drag, you can do from the keyboard.** In Group, each note has a Move menu with the same three drops: to a column, into a group, or onto another note. Arrow keys move through the menu and Escape closes it. It's also the way to group on a touch screen.
- **Remote changes are announced.** A visually hidden `aria-live` region says what other people did: phase changes, new notes, new action items, people joining or leaving, timer starts, facilitator handovers. It's derived by diffing successive states, so the protocol didn't change.
- **Irreversible means a dialog.** Closing a retro asks first, in a native `<dialog>` (focus trap and Escape built in). Everything else is undoable or a step back away, so it doesn't ask.
- **Focus for the discussion.** In Discuss, Focus shows one item at a time in large type for screen sharing, stepping with ← and →.
- **Small things:** the timer is outlined and pulses in its last 30 s (it holds steady under `prefers-reduced-motion`), and says "Time's up" at zero. Votes left are shown as dots. New users see how a retro works instead of an empty list. Columns snap one at a time on narrow screens.

## WebSocket protocol

Handshake: `GET /ws?board=<uuid>` with the session cookie. The Origin allow-list, the session and membership are all checked before anything is sent. Failure is **accept, then close with 1008**, so the browser can tell "no access" apart from a network error and stop retrying. Frames are JSON, at most 16 KB, validated as a Pydantic discriminated union on `type` (strict types, no extra fields, no NaN/Infinity). Every mutating op carries a client `op_id` (UUID).

**Client → server**

| type | fields | phase | who |
|---|---|---|---|
| `note.create` | `note_id`, `column_key` (one of the board's columns), `text` (1–280) | write | anyone |
| `note.edit` | `note_id`, `text`, `expected_version` | write | author |
| `note.delete` | `note_id` | write | author or facilitator |
| `note.move` | `note_id`, `column_key`, `group_id?`, `onto_note_id?`, `new_group_id?` | group | anyone |
| `group.rename` | `group_id`, `title` (1–120) | group | anyone |
| `vote.add` / `vote.remove` | `target_id` (a top-level note or a group) | vote | anyone |
| `phase.set` | `to` (next or previous; never out of `closed`) | any but closed | facilitator |
| `budget.set` | `budget` (1–10) | write, group | facilitator |
| `timer.start` | `minutes` (1–30) | any but closed | facilitator |
| `timer.extend` / `timer.cancel` | (none) | any but closed | facilitator |
| `facilitator.set` | `user_id` (a member) | any | facilitator |
| `action.create` | `action_id`, `text` (1–280), `owner_id?` | discuss | anyone |
| `action.update` | `action_id`, `text?`, `owner_id?` (null clears it), `done?` | discuss; closed: `done` only | anyone |
| `undo` / `redo` | (none) | the phase of the op being undone | anyone (own changes only) |
| `resync` | (none) | any | anyone |
| `ping` | (none) | any | anyone |

**Server → client**

| type | fields | when |
|---|---|---|
| `snapshot` | `seq`, `server_now`, `me`, `board`, `members`, `notes`, `groups`, `my_votes`, `vote_totals` (null before discuss), `action_items`, `presence`, `op_id?` | first frame, after `resync`, and as the broadcast for every phase change |
| `op` | `seq`, `kind`, `changes: {notes?, groups?, board?, members?, action_items?, my_votes?}`, `op_id?` (sender's socket only) | each committed op, filtered per recipient |
| `error` | `op_id?`, `code`, `detail`, `current?` (filtered like everything else) | to the sender only. Codes: `bad_frame`, `too_large`, `invalid`, `not_found`, `forbidden`, `phase_closed`, `conflict`, `gone`, `target_gone`, `budget_exhausted`, `no_vote`, `limit`, `empty` (nothing to undo/redo), `internal` |
| `ack` | `op_id`, `current?` | a retry of something already applied (same note id, same vote `op_id`); nothing changes and no seq is used |
| `presence` | `users: [{user_id, tabs}]` | on every join and leave |
| `pong` | `server_now` | reply to `ping` (the client measures clock offset with it) |
| `undo_state` | `undo`, `redo` (step counts) | after join and after each of your own undoable ops; private, so outside the seq stream |

Close codes: `1008` no access · `4001` logged out (that session's sockets close) · `1013` too slow (queue full or send timeout) · `1012` server restarting.

## Key decisions and tradeoffs

- **Board-lock `seq` instead of per-entity versions.** A whiteboard can get away with last-writer-wins per object. Here one op touches several entities (a merge changes notes and a group; a vote changes the vote row and the voter's budget), and clients must apply those as a unit, in the same order everyone else did. A per-board counter allocated under the board row lock gives a single commit order for free. The cost is that writes to one board are serial, which is fine for 2–8 people and is the documented ceiling.
- **Compare-and-set for text, last-writer-wins for moves.** Losing someone's sentence is worse than showing a "changed by someone else" message, so `note.edit` carries `expected_version`. Moves are cheap to redo and are what everyone does at once, so they're last-writer-wins under the lock, with the target group re-resolved inside the transaction (`target_gone` if it just dissolved).
- **Vote budget in one conditional UPDATE.** `UPDATE board_members SET votes_used = votes_used + 1 WHERE … AND votes_used < $budget RETURNING …` runs under the board lock with the budget read from the locked row. A CHECK can't express a cross-table rule, and a read-then-write in Python would need the lock anyway. `applied_ops(board_id, op_id)` in the same transaction makes a retried vote apply once.
- **Database time for the timer.** `timer_ends_at = now() + interval`, stored. Clients compute `ends_at − (Date.now() + offset)`, where the offset comes from `server_now` (snapshot, then a pong every 25 s). A laptop clock that's 5 minutes fast still shows the right time, and a restart changes nothing.
- **Tombstones.** Deleted notes and dissolved groups stay as rows with `deleted = true`, so a late edit or move gets `gone` and never resurrects anything.
- **Per-recipient filtering at the edge.** Results hold raw rows, and rendering happens per socket in one place. There is no "public" serialization of a note that could leak during `write`, including group titles (which default to a note's text) and error payloads.
- **Accept-then-close on auth failure** (see the protocol section), and **logout closes that session's sockets**, so a logged-out tab can't keep receiving the board.
- **Fan-out through an op log, not through NOTIFY payloads.** A NOTIFY payload is capped at 8 KB and is lost if a listener is disconnected when it fires. Keeping the notification as a bare `board:seq` doorbell and the data in a table makes catch-up after any blip a plain `seq > last` read, and gives every worker exactly the same input to render from. The cost is one extra insert per op and a table that grows with the board's history. The same log is what per-user undo builds on.
- **Undo is compare-and-set, and runs as a normal op.** Each undoable op records an `undo` and a `redo` spec: the inverse op plus a precondition on what the entity must still look like (the note's text, its place, the group's title, the action item's fields). Preconditions compare values, not version numbers, because undo and redo bump versions themselves. If anyone else changed the entity since, the undo is refused and that step is dropped, so it can never overwrite a teammate's later change. When it does apply, it goes through the same handlers, so phase gates, the vote budget and tombstones still hold. Facilitator controls aren't undoable: going back a phase is already its own op.
- **Production is one origin.** FastAPI serves the built SPA after every API route, with an `index.html` fallback for client routes and immutable caching for Vite's fingerprinted assets. Cookies stay `SameSite=Lax` and same-origin, the Origin allow-list keeps guarding WebSocket handshakes, and there's no CORS layer to get wrong.
- **A sandbox per visitor instead of shared demo accounts.** Shared accounts can be wrecked by any one visitor and show nothing live to someone alone. A sandbox costs about 40 small transactions and three user rows, is invisible to everyone else, and deletes itself. The simulated teammates are scripted rather than clever on purpose: their job is to show the sync model (private writing, a group appearing, votes landing), not to be convincing people.
- **The demo is seeded through the API, not SQL.** `seed_demo.py` is a client like the browser: every note, vote and phase change goes through the op path, seq and fan-out. It reads each retro's phase and only does what's left, so a second run changes nothing, and a run that died halfway resumes.
- **Columns as data, validated in the op, not in a CHECK.** Which keys are valid depends on the board, so the database only enforces the key format and the op checks membership against the locked board row. Columns are fixed at creation: renaming or removing a column under existing notes would need its own concurrency rules, and nobody asked for it.
- **Carry-over reads the old retro under `FOR SHARE`.** Every op on that retro holds its board row `FOR UPDATE` until commit, so the copy waits for in-flight ops and sees one consistent seq. Without it, a "done" tick committing mid-copy could be half-seen.
- **Presence in a table with heartbeats.** Sockets of one user can sit on different workers, so tab counts are aggregated in SQL. A worker that dies without cleaning up stops heartbeating, and its rows stop counting after 30 s.
- **The sender yields between frames.** Delivering a burst synchronously would fill even a fast client's queue. Yielding lets each writer drain, so only consumers that are actually slow overflow (a test caught this).

## How it was verified

- **Server: 81 pytest cases over real sockets** against real uvicorn instances and a separate database, so concurrent clients genuinely race on the row locks. The multi-worker tests run a second server whose safety poll is 30 s, so anything it delivers within a test came through LISTEN/NOTIFY or the reconnect catch-up. A few unit tests drive the room sender directly with fake sockets (ordering, gap skip, slow consumers).
- **Client: 13 `node --test` cases** for the sync store (seq ordering, gap → resync, optimistic confirm and rollback, reconnect), the timer math and the API client. They use Node's built-in runner and type stripping, so no test framework is added.
- **Mutation checks:** each of the five phase-1 guard tests (W1, C4, C6, P1, C3) fails when its guarding line is removed, and the simulator's leak check fails when the placeholder branch in `present_note` is disabled. Removing the NOTIFY makes M2 and M6 fail; removing the reconnect catch-up makes M3 fail; removing the undo precondition makes U1 fail; removing the column check makes X1 fail. For sandboxes, letting guests invite or be invited makes D3 fail, dropping the expiry check on sessions makes D2 fail, making the step claim non-atomic makes D4 fail, and dropping the restart of a driver that stopped mid-reload makes the D4 rejoin test fail.
- **`scripts/simulate.py --users 8 --seconds 60 --restart --workers 2`**: 8 clients spread over two worker processes, one of which is killed and restarted mid-run, with undo and redo mixed into every phase and a random template. Three consecutive passes; one of them:

```
  .. forcing a restart of worker 2 of 2 during `group`

client                sent    ok  acks  errors  frames  reconn  resync  result
sim135894_0            398   208     0     190    2207       0       0  PASS
sim135894_1            381   201     0     173    2108       3       0  PASS
sim135894_2            398   212     0     177    2173       3       0  PASS
sim135894_3            395   177     0     180    2095       5       0  PASS
sim135894_4            363   203     0     150    2113       2       0  PASS
sim135894_5            388   170     0     183    2076       4       0  PASS
sim135894_6            400   201     0     198    2216       1       0  PASS
sim135894_7            352   185     0     138    2010       6       0  PASS

board seq 1577 · notes 238 · groups 41 · votes 24 · action items 140 · template mad-sad-glad · workers 2 · restart yes · reveal seq 445
rejections by code: budget_exhausted=1202, no_vote=57, empty=39, conflict=29, target_gone=23, gone=22, invalid=13, phase_closed=4

  [PASS] client state == fresh snapshot (every client)
  [PASS] fresh snapshot == DB (every client)
  [PASS] votes_used == sum(votes) <= budget
  [PASS] no orphan or thin groups
  [PASS] no text leaked during write

SIMULATION PASSED
```

`sent − ok − errors` is the set of ops lost in flight when a socket dropped or the server was killed. They were never applied, and no client shows them.

### Edge-case coverage

Every ID in [`docs/EDGE_CASES.md`](docs/EDGE_CASES.md), with the test that covers it. Server tests live in `server/tests/`, client tests in `client/test/`.

| ID | Covered by |
|---|---|
| C1 | `test_concurrency.py::test_c1_simultaneous_creates_all_persist_in_seq_order`, `::test_c1_i2_retried_create_is_not_duplicated` |
| C2 | `test_concurrency.py::test_c2_concurrent_edits_one_wins_other_gets_conflict`; `store.test.ts` "a rejected op rolls back…" (the winning text is shown) |
| C3 | `test_grouping.py::test_merge_into_dissolved_group_is_rejected`, `::test_concurrent_merge_and_dissolve_leave_no_orphans`; simulate check 4 |
| C4 | `test_votes.py::test_concurrent_votes_never_exceed_budget`; simulate check 3 |
| C5 | `test_concurrency.py::test_c5_retried_vote_frame_applies_once` |
| C6 | `test_phase_race.py::test_vote_after_discuss_is_rejected_and_nothing_persists` |
| C7 | `test_concurrency.py::test_c7_facilitator_ops_race_and_the_second_is_rechecked` |
| C8 | `test_ws_robustness.py::test_c8_out_of_order_commits_are_delivered_in_seq_order`; `store.test.ts` "C8: an early frame is buffered…" |
| C9 | Structural (the lock order in `realtime/ops.py`, `_lock_rows`); no deadlock (which would surface as `internal`) in any simulate run or in the concurrent grouping test |
| C10 | `test_concurrency.py::test_c10_concurrent_invites_make_one_membership` |
| C11 | `test_concurrency.py::test_c11_concurrent_signups_one_wins`, `test_rest.py::test_duplicate_signup_is_409_case_insensitive` |
| P1 | `test_visibility.py::test_no_text_leaks_during_write_then_reveal`; simulate check 5 |
| P2 | `test_phases.py::test_p2_reveal_is_one_seq_snapshot_for_everyone`; `store.test.ts` "P2: a phase-change snapshot…" |
| P3 | `test_phases.py::test_p3_votes_hidden_until_discuss` |
| P4 | `test_phases.py::test_p4_votes_on_a_dissolved_group_are_refunded` |
| P5 | `test_phases.py::test_p5_non_facilitator_is_forbidden_and_nothing_persists` |
| P6 | `test_phases.py::test_p6_ops_outside_their_phase_are_phase_closed` |
| P7 | `test_phases.py::test_p7_closed_is_terminal` |
| T1 | `time-api.test.ts` "T1: a client clock 5 minutes fast…" |
| T2 | `test_restart.py::test_t2_f6_everything_survives_a_server_restart` |
| T3 | `time-api.test.ts` "T3: zero shows Time's up". The server has no timer task at all, so no op can fire. |
| W1 | `test_ws_handshake.py` (7 cases); `store.test.ts` "W1/W10: policy and logout closes stop reconnecting" |
| W2 | `test_ws_robustness.py::test_w2_malformed_frames_get_an_error_and_the_socket_stays_up` |
| W3 | `test_ws_robustness.py::test_w3_f1_an_exception_mid_op_rolls_back_and_the_loop_survives` |
| W4 | `test_ws_robustness.py::test_w4_every_broadcast_is_already_in_the_db` |
| W5 | `test_ws_robustness.py::test_w5_w8_presence_dedupes_tabs_and_updates_on_disconnect`; abandoned drags send nothing (`useNoteDrag.ts`, manual) |
| W6 | `store.test.ts` "W6: a dropped socket shows reconnecting…"; simulate `--restart`; manual kill-the-server check in PR #1 |
| W7 | `test_ws_robustness.py::test_w7_slow_consumer_is_dropped_without_delaying_others` |
| W8 | `test_ws_robustness.py::test_w5_w8_presence_dedupes_tabs_and_updates_on_disconnect` |
| W9 | `store.test.ts` "W9: my own op is shown at once and confirmed by op_id without flicker" |
| W10 | `test_ws_robustness.py::test_w10_logout_closes_that_sessions_sockets` |
| W11 | `test_ws_robustness.py::test_w11_*` (skip after the gap timeout, resync returns a fresh snapshot); `store.test.ts` "W11: a gap not filled within 500 ms…" |
| I1 | Server side: duplicates are absorbed (C10, C11, I2 tests). UI side (buttons disabled in flight): see Known limitations. |
| I2 | `test_concurrency.py::test_c1_i2_retried_create_is_not_duplicated`, `test_rest.py::test_retro_title_trimmed_and_limited` |
| I3 | `test_phases.py::test_i3_done_is_an_explicit_value_so_retries_converge` |
| F1 | `test_ws_robustness.py::test_w3_f1_…` (a handler writes, then raises: nothing persists, seq unchanged) |
| F2 | `test_rest.py` (409/422 bodies), `test_ws_robustness.py::test_w2_…` (error frames, never a closed socket) |
| F3 | See Known limitations (UI loading/error states and the status pill were checked by hand) |
| F4 | `time-api.test.ts` "F4: a non-JSON error body (proxy 502 page)…" |
| F5 | `test_restart.py::test_f5_schema_apply_is_idempotent_and_serialized`; `docker compose up --build` on an empty volume |
| F6 | `test_restart.py::test_t2_f6_everything_survives_a_server_restart` |
| V1 | `test_rest.py` (422s); `time-api.test.ts` "V1: a 422 becomes per-field messages" |
| V2 | `test_phases.py::test_v2_limits_exact`, `test_rest.py::test_signup_limits_are_exact`, `::test_retro_title_trimmed_and_limited` |
| V3 | `test_phases.py::test_v3_strings_are_trimmed_and_blank_is_rejected`, `test_rest.py::test_retro_title_trimmed_and_limited` |
| V4 | `test_phases.py::test_v4_foreign_and_unknown_ids_are_not_found` |
| V5 | `test_phases.py::test_v5_budget_and_timer_ranges` |
| M1 | `test_multiworker.py::test_m1_same_viewer_on_two_workers_gets_identical_frames`; simulate `--workers 2` |
| M2 | `test_multiworker.py::test_m2_ops_committed_on_a_reach_b_in_order_without_gaps` |
| M3 | `test_multiworker.py::test_m3_listener_reconnect_catches_up_without_losing_or_reordering` |
| M4 | `test_multiworker.py::test_m4_presence_spans_workers_and_ignores_dead_workers` |
| M5 | `test_multiworker.py::test_m5_logout_on_a_closes_that_sessions_sockets_on_b` |
| M6 | `test_multiworker.py::test_m6_phase_snapshot_on_b_matches_a_and_never_leaks_write_text` |
| U1 | `test_undo.py::test_u1_undo_is_refused_when_someone_else_changed_it_and_the_step_is_consumed` |
| U2 | `test_undo.py::test_u2_undo_and_redo_round_trip_and_reach_other_workers`, `::test_action_items_undo_and_redo`; `store.test.ts` "U2/U7: undo has no optimistic effect…" |
| U3 | `test_undo.py::test_u3_undo_after_the_phase_moved_on_is_phase_closed` |
| U4 | `test_undo.py::test_u4_concurrent_undos_from_two_tabs_never_undo_a_step_twice` |
| U5 | `test_undo.py::test_u5_undo_of_a_move_whose_group_dissolved_is_target_gone` |
| U6 | `test_undo.py::test_u6_vote_undo_and_redo_go_through_the_budget`; simulate check 3 with undo traffic |
| U7 | `test_undo.py::test_u7_a_new_op_clears_redo_and_facilitator_controls_are_not_undoable` |
| X1 | `test_templates.py::test_x1_ops_only_accept_the_boards_own_columns`; simulate sends a bad column now and then |
| X2 | `test_templates.py::test_x2_carry_over_copies_unfinished_items_and_members_atomically` |
| X3 | `test_templates.py::test_x3_carry_from_a_retro_you_are_not_in_is_404_and_creates_nothing` |
| X4 | `test_templates.py::test_x4_template_validation` |
| X5 | `test_templates.py::test_x5_boards_from_before_templates_get_the_default_columns` |
| D1 | `test_demo.py::test_d1_each_visit_gets_its_own_seeded_sandbox` |
| D2 | `test_demo.py::test_d2_sandbox_accounts_cant_log_in_and_sessions_end_with_the_sandbox` |
| D3 | `test_demo.py::test_d3_a_sandbox_is_closed_both_ways` |
| D4 | `test_demo.py::test_d4_teammates_act_through_the_op_path_in_every_phase`, `test_d4_a_teammate_driver_on_each_worker_doubles_nothing` (two workers, plus ten concurrent claims of one step), `test_d4_rejoining_while_the_teammates_stop_restarts_them` |
| D5 | `test_demo.py::test_d5_rate_limited_and_capped` |
| D6 | `test_demo.py::test_d6_cleanup_deletes_expired_sandboxes_and_nothing_else` |

## Known limitations

- **The hosted demo runs on free tiers.** It sleeps after an idle hour and takes a few seconds to wake, and the database has a monthly compute budget (about 400 awake hours). If a month's budget runs out, the demo is down until the next month. Details in `docs/DEPLOY.md`.
- **Simulated teammates only act while you have the live demo retro open**, and only up to 20 minutes per visit. They're scripted: they write the same notes in every sandbox and don't react to what you write.
- **A demo guest can't become a real account.** Signing up starts fresh; the sandbox is deleted on schedule.

- **The signup/login rate limit is per worker, in memory.** With N workers on M machines a client gets up to N×M times the budget. Argon2 already makes each guess expensive; a shared limit would need Redis or a table, and isn't worth it for a demo.
- **The op log grows with each board's history** (one row per op; a phase change row carries the board's full state). That's fine at ≤500 notes per board, but there's no pruning yet.
- **Columns are fixed once a retro exists.** There's no adding, renaming or removing columns on a live board.
- **Carry-over brings every member of the earlier retro along**, since action-item owners must be members. Remove people by not carrying over, for now: there's no "remove member".
- **Undo availability is per worker.** The undo/redo counts are pushed to your tabs on the same worker; a tab on another worker catches up on its next op or reconnect. The undo itself works from any tab.
- **A crashed worker's presence lingers for up to 30 s** (until its heartbeat expires). A clean shutdown removes it immediately.
- **The board row lock is the per-board throughput ceiling:** about 30 ops/s per board at p99 ≈ 200 ms on the author's laptop, against a few ops/s from a real team ([`docs/LOADTEST.md`](docs/LOADTEST.md) has the method, numbers and what would raise it). It's right for 2–8 people; it isn't for hundreds of writers on one board.
- **No browser-automation test suite.** The UI-only parts of I1 (buttons disabled while a request is in flight), F3 (loading/error states, the status pill) and W5's abandoned-drag rule were verified by hand in two browsers, not by an automated test.
- **C9 has no dedicated deadlock test.** The lock order is enforced by construction (every write first takes the board row lock), and the simulator exercises it under load.
- **Stepping back from `group` to `write` re-hides text**, group titles included, because visibility always follows the current phase.
- **Votes are refunded when their target stops being a top-level item** (a voted note gets grouped, a voted group dissolves). This only happens after stepping back from `vote` to `group`.
- **Logout closes the sockets of that session**, not other browsers where the same user is logged in.
- **Server and database clocks are assumed to agree** (they share a host under docker-compose). Snapshots report database time, pongs report server time.
- No touch drag and drop (on a touch screen, group with the Move menu), and no export or share links (out of scope for now).

## Code tour

Suggested reading order:

1. `server/app/schema.sql`: the tables and the invariants that live in the database.
2. `server/app/realtime/ops.py`: `bump_seq` and `run_op` (the only write entry), then `vote_add`, `note_move` and `phase_set`.
3. `server/app/realtime/presenter.py`: `present_note`, the single visibility decision.
4. `server/app/realtime/oplog.py` and `fanout.py`: how a committed op reaches every worker.
5. `server/app/realtime/undo.py`: undo specs, the compare-and-set preconditions, and why a refused step is consumed.
6. `server/app/realtime/rooms.py`: the seq-ordered sender reading the log, the per-socket queues, snapshots under the delivery lock, presence across workers.
7. `server/app/realtime/endpoint.py`: the handshake, frame validation and error mapping.
8. `client/src/board/store.ts`: the client half (ordering, gap buffer, pending ops, reconnect).
9. `client/src/board/actions.ts`: each op's optimistic effect.
10. `server/app/demo.py`: the sandbox, built through the op path, and the idempotent teammate drivers.
11. `server/tests/` and `scripts/simulate.py`: the evidence.
12. `Dockerfile`, `server/app/main.py` (`_serve_spa`) and `docs/DEPLOY.md`: production.

## Dependencies beyond the fixed stack

- **websockets**: the test and simulation client. It's already installed as part of `uvicorn[standard]`.
- **anyio's pytest plugin** for async tests. anyio ships with Starlette, so this adds no package.
- **@fontsource-variable/atkinson-hyperlegible-next** and **@fontsource-variable/bricolage-grotesque**: the two typefaces, as npm packages so Vite bundles the font files and the app never calls a font CDN (both SIL Open Font License).
- Client tests use Node's built-in `node --test` with native TypeScript type stripping (Node ≥ 23.6), so there's no test framework dependency.
