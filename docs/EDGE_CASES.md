# Edge-case contract

Format: **ID. Scenario → required behavior.** Code comments and tests reference these IDs (`# EDGE C4`). Design reference: `docs/PRD.md` §5.

## C: Concurrency
C1. Two members create notes at the same instant → both persist and both appear for everyone, in `seq` order. A retried create (same UUID) → no duplicate row.
C2. Two members edit the same note's text at once (only possible for the author in two tabs, or the facilitator flows) → exactly one wins via `expected_version`. The other gets `conflict` with the winning text. Nothing is merged silently.
C3. Member A drags note X into group G while member B drags the last other note out of G (G dissolves) → ops serialize on the board lock. Whichever commits second sees the current state: A's merge into a dissolved G is rejected `target_gone` and A's client snaps back. No orphan group, no note pointing at a deleted group.
C4. A member double-clicks vote with 1 vote left → exactly one vote applied. `votes_used` never exceeds `vote_budget`. Test: fire N concurrent `vote.add` from one user with budget B, and assert `votes_used == B` and the sum of `votes.count == B`.
C5. A retried vote frame (same `op_id`) after a dropped ack → applied once (`applied_ops`).
C6. A vote arrives just after the facilitator advanced `vote → discuss` → rejected `phase_closed`, nothing persisted. Test: race `phase.set` against a burst of votes, and assert every persisted vote has a `seq` lower than the phase change.
C7. Two facilitator ops race (advance phase, plus handoff to another member) → serialized. The op that commits second is re-checked against the then-current facilitator and rejected if it no longer applies.
C8. Two handlers commit seq 7 and seq 8, and their broadcasts are scheduled in reverse order → the per-room sender still delivers 7 then 8. Even if a client saw 8 first, it buffers it and applies 7, 8 in order or resyncs.
C9. Lock order: board row → groups (id asc) → notes (id asc) → member row. No code path takes them in another order. No deadlocks under the simulate script.
C10. The same user is invited twice concurrently → one `board_members` row. The second request gets an idempotent 200.
C11. Two signups with the same username/email (case-insensitive) → one succeeds, the other gets 409.

## P: Phases and visibility
P1. During `write`, no frame of any kind (snapshot, op, error.current) carries another user's note text. Test: author A writes, and assert B's received frames never include the text.
P2. `write → group` reveals all text to everyone, atomically with the phase change (one `seq`).
P3. During `vote`, other members' votes are not visible. Totals appear in `discuss`.
P4. Stepping back `vote → group`, then dissolving a group that had votes → those votes are refunded to each voter's `votes_used` in the same transaction.
P5. Non-facilitator sends `phase.set`/`timer.*`/`budget.set` → `forbidden`, nothing persisted.
P6. Ops not allowed in the current phase (create note in `vote`, group in `write`, anything but action-item `done` in `closed`) → `phase_closed`.
P7. `closed` is terminal. `phase.set` away from `closed` → rejected.

## T: Timer
T1. The client clock is 5 minutes fast → the displayed remaining time is still correct to within ±1 s (offset from `server_now`).
T2. Server restarts mid-countdown → after reconnect, the timer shows the correct remaining time (from the DB `timer_ends_at`).
T3. The timer hits zero → shows "Time's up", the phase is unchanged, and no server op fires.

## W: WebSocket / realtime
W1. Handshake with no or invalid session, a foreign Origin, or for a board the user isn't a member of → closed with 1008 before joining the room. No data sent.
W2. Malformed frame (non-JSON, unknown type, wrong types, NaN/Infinity, oversized, extra server-owned fields) → `error` to the sender only. The socket and room stay up. Nothing persisted.
W3. An exception or DB error during one op → rollback, `error` reply, receive loop continues, nothing broadcast.
W4. Persist before broadcast: no client ever sees state not in the DB.
W5. Disconnect (tab close, network drop, mid-drag) → removed from the room. Presence updates within ~2 s. The drag is not committed unless the drop op was sent.
W6. Server restart or network blip → client shows "Reconnecting…", backs off, re-snapshots and resumes. Editing is disabled while offline.
W7. A slow consumer (outbound queue full or send timeout) is dropped without delaying others.
W8. Same user in two tabs → two connections, both receive everything. Presence dedupes by user with a tab count.
W9. The sender's own op → applied once (the optimistic op is reconciled by `op_id`, with no flicker back).
W10. Logout → that user's open sockets are closed (code 4001) and further ops are rejected.
W11. Seq gap that isn't filled within 500 ms → client sends `resync` and replaces its state with the snapshot.

## I: Idempotency
I1. A double-submit on any form (signup, login, create retro, invite) → the button is disabled in flight. A duplicate that reaches the server is absorbed by UNIQUE constraints or idempotency.
I2. A create retried after a timeout → same UUID → no duplicate. The client reconciles from the server reply or snapshot.
I3. Action item `done` is set to an explicit value, not toggled → a retried frame converges.

## F: Failure
F1. Exception mid-write → nothing persisted (one transaction per op).
F2. Constraint violations → 4xx with readable detail (REST) or `error` frame (WS), never a raw 500.
F3. Backend down or slow → every screen has loading and error states with retry. The board shows a connection status pill.
F4. A non-JSON error body (a proxy 502 HTML page) → the API client still raises a readable error.
F5. Cold start on an empty volume → the server waits for the DB and applies the schema idempotently, without crashing.
F6. `docker compose restart` → every note, group, vote, action item, phase and the timer are identical after reopening.

## V: Validation
V1. REST bodies → Pydantic with explicit limits. 422 errors are rendered as field messages in the UI.
V2. Note text 1–280, group title 1–120, retro title 1–120, action text 1–280, username 3–32 `[a-z0-9_]`, password 8–128. Exactly at the limit is accepted, one past is rejected (tested).
V3. Strings are trimmed, and empty-after-trim is rejected.
V4. Unknown or foreign ids (a note from another board, a non-member owner for an action item) → `not_found`, never a 500.
V5. Budget 1–10, timer 1–30 minutes. Out of range → rejected.
