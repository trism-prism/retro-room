# Task: v3-4 production build, Fly.io config, demo seed

> **Superseded hosting (2026-12-08):** the demo is hosted free on Render + Neon instead of Fly (trial ended). Current steps: `docs/DEPLOY.md`. The Fly steps below still work for a paid setup.

**Branch:** `feat/v3-deploy` (base `feat/v3-templates`) · **Spec:** PRD §4.3. The owner runs every deploy; the implementer never does.

## Deliverables
1. Root multi-stage `Dockerfile`: builds the client, serves `/api`, `/ws` and the SPA from one FastAPI process group (same origin).
2. `fly.toml` (2 machines, health check, release command for the schema) and `docs/DEPLOY.md` with exact commands.
3. `scripts/seed_demo.py`: idempotent demo accounts and one board per phase.
4. Public-exposure hardening: login/signup rate limit, secure cookie, Origin allow-list from env.

## Acceptance criteria
- [x] `check.ps1 -Tier full` green. CI builds the prod image and smoke-tests `/api/health` and `/`.
- [x] The seed script runs twice cleanly. PR opened, not merged.

## Waiting on you
Nothing blocks the PR. To put the demo live (full detail in `docs/DEPLOY.md`):
1. `fly auth login`, then `fly launch --no-deploy --copy-config --name <app-name>`. If the name isn't `retro-room`, update `app` and `ALLOWED_ORIGINS` in `fly.toml`.
2. Create Postgres 16 (Fly Managed Postgres or Neon) and copy the **direct** (unpooled) URL.
3. `fly secrets set DATABASE_URL='postgresql://...?sslmode=require'`
4. `fly deploy`, then `fly scale count 2`.
5. `DEMO_PASSWORD='<choose one>' server/.venv/Scripts/python scripts/seed_demo.py https://<app-name>.fly.dev`
6. Replace "coming soon" in the README's **Live demo** line with the URL.
