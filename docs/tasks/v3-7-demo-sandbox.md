# Task: v3-7 demo sandboxes

**Branch:** `feat/demo-sandbox` (base `feat/v3-design`) · Requested by the owner 2026-12-08, so the deployed demo can be linked from a portfolio and work for a visitor who arrives alone.

## Why
The PRD §4.3 demo used shared seeded accounts. On a public link that breaks two ways: every visitor logs in as the same `demo_alex`, so the first one to close or empty a retro wrecks it for everyone after (and there's no reset), and a visitor on their own sees no real-time behavior at all.

## Deliverables
1. `POST /api/demo`: a fresh sandbox per call, already logged in. A throwaway guest account, two simulated teammates, a closed retro to look around, and a live one (with last sprint's unfinished action items carried over). All written through `run_op`, so seq, op log, fan-out and undo hold.
2. Simulated teammates: while the visitor has the live retro open, they write (shown as placeholders), group two notes, spend their votes and add an action item, one step every few seconds. Every step is idempotent and one-off steps are claimed atomically, so drivers on two workers or after a reload double nothing.
3. Sandboxes are closed (no invites in or out), can't be logged into with a password, are rate limited per IP and capped globally, and are deleted after 24 h by a periodic cleanup.
4. Client: "Try the demo" on the login and signup pages, a banner for guests, no invite or facilitator handoff for guests.
5. EDGE D1–D6 with tests; README, DEPLOY and PRD updated.

## Acceptance criteria
- [x] D1–D6 tested (`server/tests/test_demo.py`), with mutation checks on the guards.
- [x] Walked through in a browser: login → Try the demo → write, group, vote, discuss with the teammates acting.
- [x] `check.ps1 -Tier full` green. PR opened, not merged.

## Waiting on you
- **Deploy** (unchanged from v3-4, `docs/DEPLOY.md`). After it's up, "Try the demo" needs no seeding; `seed_demo.py` is now optional.
- **Merge order:** this PR is stacked on #8 (design). Merge #8 first, then retarget this one to `main`.
