# Task: v1-core (phase 1, the take-home-scope build)

**Branch:** `feat/v1-core` · **Spec:** `docs/PRD.md` §4.1 + §5 · **Contract:** `docs/EDGE_CASES.md`

## Goal
Build the full phase-1 feature set of retro-room in the fixed stack, correct and robust for 2–8 concurrent users. It's scoped like a 3-hour take-home but held to production-grade concurrency correctness.

## Constraints
- Stack: React 19 + TS (strict) + Vite, FastAPI + Python 3.12 + uvicorn, Postgres 16 via **asyncpg (raw SQL, no ORM)**, FastAPI/Starlette WebSockets, docker-compose (db, server, client).
- No sync, CRDT or realtime libraries (Yjs, Automerge, Socket.IO, Liveblocks, …) and no drag-and-drop libraries: use native pointer events. Allowed additions: argon2-cffi, react-router-dom, pydantic (bundled), pytest, httpx, ruff. Anything else must be justified in the README.
- Idempotent `server/schema.sql` applied on startup under an advisory lock.
- One canonical file per thing. No `_v2` copies.

## Deliverables
1. Repo scaffold: `docker-compose.yml`, `server/` (FastAPI app, `schema.sql`, `pyproject.toml` with ruff and pytest config), `client/` (Vite React TS app, proxy for `/api` and `/ws`), root `package.json` if a workspace lockfile is used.
2. All phase-1 features from PRD §4.1, items 1–13.
3. The sync model in PRD §5.3–5.5, with comments citing edge-case IDs where a line exists *because of* one (`# EDGE C4`).
4. Pytest coverage of at least: W1 (handshake rejection), C4 (vote budget under concurrent votes), C6 (vote vs. phase change), P1 (no text leak during write), C3 (merge into a dissolved group).
5. `scripts/check.ps1` updated to run: `ruff check`, `pytest -q` (needs the compose db up; the script starts `docker compose up -d db` if it isn't running), `npx tsc -b` (client), and on `-Tier full` also `npm run build` (client).
6. `README.md`: how to run, the two-origin trick for testing two users, a short sync-model summary, known limitations. (Phase 2 expands it.)
7. Update `AGENTS.md` Commands/Map/Non-obvious facts so they match reality (≤60 lines).

## Acceptance criteria
- [ ] `docker compose up --build` from an empty volume comes up cleanly. The app is usable at http://localhost:5173.
- [ ] `pwsh -NoProfile -File scripts/check.ps1 -Tier full` exits 0, and its output is pasted into the PR.
- [ ] Manual two-browser run (localhost + 127.0.0.1, two users) shows each item in PRD §4.1 working, recorded as a checklist in the PR body:
  - [ ] signup/login/logout; create retro; invite by username and by email
  - [ ] in `write`, B sees only placeholders for A's notes; text appears for B the moment the facilitator moves to `group`
  - [ ] grouping by drag, rename a group, drag out, auto-dissolve
  - [ ] voting with budget 3: a 4th vote is refused; unvote works; others' votes hidden until `discuss`
  - [ ] timer start/extend/cancel shows the same time in both browsers; it survives `docker compose restart server`
  - [ ] discuss: sorted by votes; action items with owner and done
  - [ ] presence list updates on tab open/close
  - [ ] kill the server mid-session → "Reconnecting…" → restart → state intact, editing resumes
  - [ ] closed retro is read-only except action-item done
- [ ] The five required tests exist and pass, and each fails if its guarding line is removed (state in the PR which line you removed to check).
- [ ] PR opened from `feat/v1-core` to `main` with a summary, the check output and the manual checklist. **Do not merge.**

## Waiting on you
_(The implementer logs anything that needs owner action here, with the exact command.)_

- Nothing blocking. Review and merge the PR when ready (never merged by the agent).
- `AGENTS.md` is git-excluded, so the updated copy lives only in this worktree. To keep it, copy it to the main checkout: `Copy-Item C:/Users/trist/orca/workspaces/retro-room/v1-core/AGENTS.md C:/Studio/code/web/retro-room/AGENTS.md`
