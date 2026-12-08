# Task: v2-polish (phase 2, portfolio quality)

**Branch:** `feat/v2-polish` (stacked on `feat/v1-core` until that merges) · **Spec:** `docs/PRD.md` §4.2 · **Contract:** `docs/EDGE_CASES.md`

## Goal
Make retro-room something a reviewer can clone, run and trust in 5 minutes: proven by tests and a load simulation, explained by the README.

## Deliverables
1. **Race tests** for every race-dependent edge case not already covered: C1, C2, C5, C7, C8, C10, C11, P2, P4, P5, P6, T2, W2, W3, W7, W8, W10, W11, I2. Tests that need true parallelism use real sockets against a uvicorn instance started by a fixture, not a sequential test client.
2. **`scripts/simulate.py`**: `python scripts/simulate.py --users 8 --seconds 60`. Scripted clients sign up, join one board and drive it through all phases with randomized bursts (creates, edits, moves, votes at the budget edge, a phase change mid-burst, random disconnects and reconnects, one forced server restart if `--restart` is passed). At the end it asserts every client's state == a fresh snapshot == the DB, `votes_used` == the sum of votes per user, and no leaked text in any frame captured during `write`. Prints a pass/fail table and exits non-zero on failure.
3. **README rewrite**: a one-line pitch and GIF (two browsers side by side) · Run · Architecture diagram · Sync model (PRD §5.3 condensed) · WS protocol tables (client→server, server→client) · Key decisions and tradeoffs (board-lock seq vs. per-entity versions, CAS for text vs. LWW for moves, DB-time timer, tombstones, per-recipient filtering) · How it was verified (tests + simulate output) · Known limitations · Code tour (suggested reading order).
4. **CI**: `.github/workflows/check.yml` runs `scripts/check.ps1 -Tier full` on ubuntu with a `postgres:16` service container and `pwsh` (preinstalled on GitHub runners).
5. **UX polish**: a connection status pill; keyboard shortcut `N` to add a note in the focused column; empty states; rollback animation on a rejected optimistic op; dark theme by default with a light theme toggle (CSS variables only, no UI kit).

## Acceptance criteria
- [ ] `scripts/check.ps1 -Tier full` exits 0 locally and in CI (PR shows a green check).
- [ ] `python scripts/simulate.py --users 8 --seconds 60 --restart` passes 3 consecutive runs, with output pasted into the PR.
- [ ] Every edge-case ID in `docs/EDGE_CASES.md` is either covered by a named test or listed under README "Known limitations" with a reason.
- [ ] README renders on GitHub with the GIF and diagram. A fresh clone + `docker compose up --build` works by following it verbatim.
- [ ] PR opened. **Do not merge.**

## Out of scope
Everything in PRD §4.3 (phase 3) is held until the owner decides. Don't start it.

## Waiting on you
_(The implementer logs anything that needs owner action here, with the exact command.)_

- Nothing blocking. PR #2 (base `feat/v1-core`) is ready for review. Merge PR #1 first; GitHub then retargets #2 to `main`.
- Optional: `docs/media/demo.gif` was stitched from browser screenshots (7 captioned frames, stacked-column layout). If you'd prefer a real screen recording, record two windows side by side and replace that file.
