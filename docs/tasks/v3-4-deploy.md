# Task: v3-4 production build, Fly.io config, demo seed

**Branch:** `feat/v3-deploy` (base `feat/v3-templates`) · **Spec:** PRD §4.3. The owner runs every deploy; the implementer never does.

## Deliverables
1. Root multi-stage `Dockerfile`: builds the client, serves `/api`, `/ws` and the SPA from one FastAPI process group (same origin).
2. `fly.toml` (2 machines, health check, release command for the schema) and `docs/DEPLOY.md` with exact commands.
3. `scripts/seed_demo.py`: idempotent demo accounts and one board per phase.
4. Public-exposure hardening: login/signup rate limit, secure cookie, Origin allow-list from env.

## Acceptance criteria
- [ ] `check.ps1 -Tier full` green. CI builds the prod image and smoke-tests `/api/health` and `/`.
- [ ] The seed script runs twice cleanly. PR opened, not merged.

## Waiting on you
_(The deploy commands land here when the PR is ready.)_
