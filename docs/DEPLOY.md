# Deploying retro-room

The owner runs these steps; nothing in this repo deploys on its own. There are two ways: **Koyeb and Neon on their free plans** (the live demo, no card needed), or **Fly.io** (paid, with the checked-in `fly.toml`). Both run the same image.

## Free: Koyeb (app) and Neon (database)

Both are set up in their control panels; no CLI is needed.

### Neon

1. New project, Postgres 16 or later, region **AWS US East (N. Virginia)**.
2. Compute autoscaling: **0.25 CU minimum and maximum**. That stretches the free allowance of 100 CU-hours a month to about 400 awake hours.
3. Copy the **direct** connection string: connection pooling **off**, so the host has no `-pooler`. Each worker holds a `LISTEN` connection, and the pooler silently drops LISTEN/NOTIFY.
4. Remove `&channel_binding=require` from the string (asyncpg refuses it at startup). Keep `sslmode=require`.

### Koyeb

1. Secret `DATABASE_URL` = the Neon string.
2. Web Service from GitHub `trism-prism/retro-room`, branch `main`, builder **Dockerfile** (the repo root), instance **Free**, region **Washington, D.C.**
3. Port **8080** HTTP, public route `/` → 8080, health check HTTP `GET /api/health` on 8080.
4. Environment:
   - `DATABASE_URL` = `{{secret.DATABASE_URL}}`
   - `WEB_CONCURRENCY` = `1`
   - `ALLOWED_ORIGINS` = the service's public `https://` URL, no trailing slash. If it isn't known before the first deploy, deploy, copy the URL, set it and redeploy: WebSocket handshakes and logins are refused until it matches.
5. No migration step: the app applies its schema on startup (idempotent, EDGE F5). No seeding: **Try the demo** builds a sandbox per visitor.

Koyeb redeploys on every push to `main`. The client IP for rate limits comes from `X-Forwarded-For` (`--forwarded-allow-ips '*'`), which is safe because only Koyeb's proxy reaches the instance.

**Don't add a keep-alive pinger or an uptime monitor.** The free instance sleeps when idle and wakes on the next request in a few seconds; keeping it awake all month keeps Neon awake too and uses up its free hours in about 17 days. A page that links the demo can send one request to `/api/health` when it opens, so the demo is waking by the time someone clicks through.

### Check it

1. `<url>/api/health` returns `{"ok":true}`.
2. **Try the demo** lands in "Sprint 14 retro" with two teammates online, and their "Someone is writing…" notes appear within about 20 s.

## What gets deployed

- **One image** (`Dockerfile` at the repo root). Node builds `client/dist`; the Python stage serves the SPA, `/api` and `/ws` from the same origin, like the Vite proxy does in development. It runs as a non-root user, with uvicorn workers from `WEB_CONCURRENCY` (2).
- **Any number of machines and workers.** Fan-out goes through the `board_ops` log and Postgres LISTEN/NOTIFY, and presence and logout go through the database too, so a socket on any worker of any machine sees every op in seq order (EDGE M1–M6).
- **Migrations** run once per release through `release_command = "python -m app.migrate"`, before any new machine starts. The schema is idempotent and additive, so a rollback to the previous image still runs against it.

## Fly.io

Everything below runs from the repo root.

### One-time setup

1. **Install flyctl and log in**

   ```sh
   fly auth login
   ```

2. **Create the app without deploying.** This keeps the checked-in `fly.toml`.

   ```sh
   fly launch --no-deploy --copy-config --name <app-name>
   ```

   If `<app-name>` isn't `retro-room`, update two things in `fly.toml`: `app`, and `ALLOWED_ORIGINS` (set it to `https://<app-name>.fly.dev`). WebSocket handshakes and cookie-authenticated writes from any other origin are refused.

3. **Create a Postgres 16 database.** Either option works:
   - **Fly Managed Postgres:** dashboard → Postgres → Create (or `fly mpg create`), in the same region as the app.
   - **Neon:** create a project with Postgres 16.

   **Use the direct connection string, not a pooled one.** Each worker holds one `LISTEN` connection, and PgBouncer in transaction mode (Neon's `-pooler` host, or any `:6432` pooler URL) silently drops LISTEN/NOTIFY: ops would then reach other workers only through the 2 s safety poll. Add `sslmode=require` if the provider requires TLS.

4. **Set the database URL as a secret.** It never goes in `fly.toml` or git.

   ```sh
   fly secrets set DATABASE_URL='postgresql://USER:PASSWORD@HOST:5432/DB?sslmode=require'
   ```

### Deploy

```sh
fly deploy                 # builds the image, runs the migration, rolls machines one by one
fly scale count 2          # first deploy only: two machines, so a deploy or a crash never drops everyone
fly status                 # both machines "started", health check passing
```

### The demo

Nothing to do: the **Try the demo** button on the login page builds a private sandbox per visitor (README, "Try the demo"). Expired sandboxes are deleted every 10 minutes by whichever worker gets there first. Link the app's root URL from anywhere; a visitor lands on the login page and is one click from a live retro.

#### Optional: shared demo accounts

The seed creates `demo_alex`, `demo_sam` and `demo_kai`, and one retro in each phase. Sprint 14 carries over Sprint 13's unfinished action items. It runs against the public URL like any client: it doesn't need database access, and it's safe to run again.

```sh
DEMO_PASSWORD='<choose one>' server/.venv/Scripts/python scripts/seed_demo.py https://<app-name>.fly.dev
```

(`server/.venv/bin/python` on macOS/Linux. In PowerShell, set it first: `$env:DEMO_PASSWORD = '...'`.)

Signup is open, so visitors can also make their own accounts. To reset the demo, drop and recreate the database, then deploy (or restart) and seed again. There's no automated nightly reset.

### Check it on Fly

1. `https://<app-name>.fly.dev/api/health` returns `{"ok":true}`.
2. Click **Try the demo**. You land in "Sprint 14 retro" with two teammates online; within about 20 s three "Someone is writing…" notes appear per teammate. Start Group: their text shows, and one of them groups two notes into "Flaky CI".
3. `fly logs`: no `ERROR` lines. Each worker logs its listener connecting.

## Settings

| Variable | Where | Default | Notes |
|---|---|---|---|
| `DATABASE_URL` | secret | none | Direct Postgres URL (see step 3) |
| `ALLOWED_ORIGINS` | `fly.toml` | `http://localhost:5173,http://127.0.0.1:5173` | Comma-separated; the public URL in production |
| `COOKIE_SECURE` | image | `1` | Session cookie is `Secure` (HTTPS only) |
| `WEB_CONCURRENCY` | image / `fly.toml` | `2` | uvicorn workers per machine |
| `AUTH_RATE_PER_MINUTE` | `fly.toml` | `20` | Signup + login attempts per client IP, per worker; `0` turns it off |
| `DEMO_ENABLED` | optional | `1` | `0` turns sandboxes off (the button then shows "Not found") |
| `DEMO_RATE_PER_MINUTE` | optional | `3` | New sandboxes per client IP, per worker; `0` turns it off |
| `DEMO_MAX_SANDBOXES` | optional | `500` | Live guest accounts at once; past this, new demos get a 503 |
| `DEMO_TTL_HOURS` | optional | `24` | How long a sandbox lives |
| `FANOUT_POLL_SECONDS` | optional | `2.0` | Safety poll of the op log if a NOTIFY is ever missed |
| `STATIC_DIR` | image | `/srv/static` | The built SPA; unset in development (Vite serves it) |

The client IP for the rate limit comes from `X-Forwarded-For`, trusted from any peer (`--forwarded-allow-ips '*'`). On Fly only the edge proxy can reach a machine's port, so that's safe there. Don't publish the container's port directly on a host you expose to the internet without changing that flag.

## Roll back (Fly)

```sh
fly releases               # find the last good version
fly deploy --image registry.fly.io/<app-name>:<previous-image-tag>
```

Schema changes so far are additive (new tables, new nullable or defaulted columns, relaxed CHECKs), so the previous image runs against the migrated database.
