# Task: v3-2 per-user undo/redo

**Branch:** `feat/v3-undo` (base `feat/v3-oplog-fanout`) · **Spec:** PRD §4.3 · **Contract:** EDGE U1–U7

## Goal
Each user can undo and redo their own content changes. Undo is compare-and-set: it's refused when someone else changed the thing since (owner decision 2026-12-07).

## Deliverables
1. Undoable handlers record an inverse op and precondition in the op log. Facilitator controls are not undoable.
2. `undo` / `redo` frames. The inverse runs through `run_op` as a normal op (own seq, phase gates, lock order, budget).
3. Per-member undo cursor (row-locked) so concurrent undos from two tabs apply once. A new op clears redo.
4. Client: Ctrl/Cmd+Z, Shift+Ctrl/Cmd+Z, header buttons enabled from server-reported depth, a toast on refusal.

## Acceptance criteria
- [ ] `check.ps1 -Tier full` green locally and in CI. `test_undo.py` covers U1–U7. Store test for the client path.
- [ ] Mutation check: removing the precondition makes U1 fail.
- [ ] simulate includes undo/redo traffic and passes 3 consecutive runs.
- [ ] README protocol table and coverage table updated. PR opened, not merged.

## Waiting on you
- Nothing blocking. PR is stacked on v3-1 (base `feat/v3-oplog-fanout`).
