# Task: v3-1 op log + multi-worker fan-out

**Branch:** `feat/v3-oplog-fanout` (base `main`) · **Spec:** PRD §4.3 · **Contract:** EDGE M1–M6 plus everything before

## Goal
Remove the single-process limit. Any number of uvicorn workers serve the same board, and every client still sees one gap-free, seq-ordered, per-recipient stream.

## Deliverables
1. `board_ops(board_id, seq, kind, user_id, op_id, payload jsonb)`, written in the same transaction as every seq bump (WS ops and REST invites), followed by `pg_notify('board_ops', '<board>:<seq>')`.
2. Per-worker listener (`realtime/fanout.py`) on a dedicated connection. Rooms deliver from the log (`seq > last ORDER BY seq`), never from the in-process result. A safety poll and catch-up on listener reconnect (M3).
3. Origin acks: frames for the sender's own op carry `op_id` on the origin socket only, across workers.
4. Phase changes still broadcast a per-recipient snapshot at their seq (P2, M6).
5. Presence in a `presence` table with heartbeats and expiry (M4). Logout fans out via `pg_notify('session_closed')` (M5).
6. docker-compose runs the server with 2 workers. Test fixture with two servers on one DB. `simulate.py --workers 2`.

## Acceptance criteria
- [ ] `scripts/check.ps1 -Tier full` exits 0 locally and in CI.
- [ ] `test_multiworker.py` covers M1–M6. All earlier tests still pass.
- [ ] `simulate.py --users 8 --seconds 60 --restart --workers 2` passes 3 consecutive runs (output in the PR).
- [ ] Mutation check: removing the notify (with the safety poll disabled) makes M2 fail.
- [ ] README architecture, sync model and Known limitations updated.
- [ ] PR opened. Do not merge.

## Waiting on you
- Nothing blocking. PR is ready for review (base `main`).
