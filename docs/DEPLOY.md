# Deploying retro-room (Koyeb + Neon, free)

The live demo runs on free tiers: the app on a **Koyeb free instance**, the database on **Neon's free plan**. Nobody deploys by hand from a laptop. Koyeb builds the root `Dockerfile` from GitHub and redeploys on every push to `main`. Only deploy with the owner's go-ahead.

## What gets deployed

- **One image** (`Dockerfile` at the repo root). Node builds `client/dist`; the Python stage serves the SPA, `/api` and `/ws` from the same origin, like the Vite proxy does in development. It runs as a non-root user and listens on port **8080**.
- **One worker.** The free instance has 0.1 vCPU and 512 MB, so `WEB_CONCURRENCY=1`. More workers or machines are safe whenever there's room: fan-out goes through the `board_ops` log and Postgres LISTEN/NOTIFY (EDGE M1–M6).
- **Migrations run at startup.** Every worker applies the idempotent schema under an advisory lock before it serves (EDGE F5), so no release step is needed. Schema changes are additive, so a rollback to an older image still runs against the migrated database.

## How the free tiers behave, and why it fits

- **Koyeb's free instance sleeps** after an hour with no traffic and no open connection. An open WebSocket counts as a connection, so it stays up for as long as anyone has the app open. The first visit after a quiet hour waits a few seconds while it wakes. One free instance per Koyeb account, in Washington, D.C. or Frankfurt.
- **Neon's free plan gives 100 compute-hours a month** and suspends the database after 5 minutes idle. While the app runs, it touches the database every 10 s (presence heartbeat), so **the database is awake exactly as long as the app is.** At the smallest size (0.25 CU) that's about **400 awake hours a month**. A normal visit costs its own length plus the hour before Koyeb sleeps, so that's a few hundred visits a month.
- **Don't add a keep-alive pinger.** Keeping the app awake all month (about 744 h) uses up Neon's allowance in about 17 days, and the demo is down until the month resets. A forgotten open tab has the same effect while it's open.
- **To hide the wake-up**, a page that links the demo can wake it when that page loads: `fetch('https://<public-url>/api/health', { mode: 'no-cors' })`. By the time someone clicks, it's usually up.

## One-time setup

1. **Neon: create the database.**
   - New project, Postgres 16 or newer, region **AWS US East (N. Virginia)** (closest to Koyeb's Washington region).
   - Compute size: set autoscaling to **0.25 CU min and max**, so the 100 CU-hours last as long as possible.
   - **Copy the direct connection string:** turn *Connection pooling* **off** in the Connect dialog, so the host has no `-pooler`. Each worker holds a `LISTEN` session, and Neon's pooler (PgBouncer in transaction mode) silently drops LISTEN/NOTIFY: ops would then reach other workers only through the 2 s safety poll.
   - Use the string as Neon gives it (`?sslmode=require&channel_binding=require`). The app drops `channel_binding`, which asyncpg doesn't support.

2. **Koyeb: store the URL as a secret.** Control panel → **Secrets** → Create: name `DATABASE_URL`, value the Neon string. It never goes in git.

3. **Koyeb: create the web service.** Control panel → Create **Web Service** → GitHub:

   | Setting | Value |
   |---|---|
   | Repository / branch | `trism-prism/retro-room`, `main` |
   | Builder | **Dockerfile** (`Dockerfile` at the repo root, no build args) |
   | Instance | **Free** |
   | Region | **Washington, D.C.** |
   | Port | `8080`, protocol **HTTP**, public route `/` |
   | Health check | **HTTP** `GET /api/health` on port `8080` |
   | Env `DATABASE_URL` | `{{secret.DATABASE_URL}}` |
   | Env `WEB_CONCURRENCY` | `1` |
   | Env `ALLOWED_ORIGINS` | the service's public URL, e.g. `https://<app>-<org>.koyeb.app` (no trailing slash) |

   The public URL appears once the app exists. If you don't know it yet, deploy, copy the URL from the service page, set `ALLOWED_ORIGINS`, and redeploy. Until then, WebSocket handshakes and logged-in writes are refused (wrong origin), so the demo won't work.

   CLI equivalent (check the flag names with `koyeb services create --help`; the free instance type and region slugs below are the expected ones, not verified):

   ```sh
   koyeb secrets create DATABASE_URL --value '<neon direct url>'
   koyeb apps create retro-room
   koyeb services create web --app retro-room \
     --git github.com/trism-prism/retro-room --git-branch main \
     --git-builder docker --git-docker-dockerfile Dockerfile \
     --instance-type free --regions was \
     --ports 8080:http --routes /:8080 --checks 8080:http:/api/health \
     --env 'DATABASE_URL={{secret.DATABASE_URL}}' --env WEB_CONCURRENCY=1 \
     --env ALLOWED_ORIGINS=https://<public-url>
   ```

## Deploying a change

Merging to `main` redeploys (Koyeb's autodeploy). Turn autodeploy off in the service settings if you'd rather redeploy by hand from the control panel.

## The demo

Nothing to do: the **Try the demo** button on the login page builds a private sandbox per visitor (README, "Try the demo"). Expired sandboxes are deleted every 10 minutes by whichever worker gets there first. Link the app's root URL from anywhere; a visitor lands on the login page and is one click from a live retro.

### Optional: shared demo accounts

The seed creates `demo_alex`, `demo_sam` and `demo_kai`, and one retro in each phase. Sprint 14 carries over Sprint 13's unfinished action items. It runs against the public URL like any client: it doesn't need database access, and it's safe to run again.

```sh
DEMO_PASSWORD='<choose one>' server/.venv/Scripts/python scripts/seed_demo.py https://<public-url>
```

(`server/.venv/bin/python` on macOS/Linux. In PowerShell, set it first: `$env:DEMO_PASSWORD = '...'`.)

Signup is open, so visitors can also make their own accounts. To reset the demo, delete and recreate the Neon database, then redeploy (or restart) and seed again. There's no automated nightly reset.

## Check it

1. `https://<public-url>/api/health` returns `{"ok":true}`.
2. Click **Try the demo**. You land in "Sprint 14 retro" with two teammates online; within about 20 s three "Someone is writing…" notes appear per teammate. Start Group: their text shows, and one of them groups two notes into "Flaky CI".
3. The service logs (Koyeb control panel → service → Logs): no `ERROR` lines, and the listener logs that it connected.
4. Open the demo in two browsers (or a private window): each has its own sandbox, and neither sees the other's retro.

## Settings

| Variable | Where | Default | Notes |
|---|---|---|---|
| `DATABASE_URL` | secret | none | Direct (unpooled) Postgres URL (setup step 1). `channel_binding` is dropped; other libpq options are kept |
| `ALLOWED_ORIGINS` | service env | `http://localhost:5173,http://127.0.0.1:5173` | Comma-separated; the public URL in production |
| `COOKIE_SECURE` | image | `1` | Session cookie is `Secure` (HTTPS only) |
| `WEB_CONCURRENCY` | service env | `2` (image) | uvicorn workers per instance; `1` on the free instance |
| `AUTH_RATE_PER_MINUTE` | optional | `20` | Signup + login attempts per client IP, per worker; `0` turns it off |
| `DEMO_ENABLED` | optional | `1` | `0` turns sandboxes off (the button then shows "Not found") |
| `DEMO_RATE_PER_MINUTE` | optional | `3` | New sandboxes per client IP, per worker; `0` turns it off |
| `DEMO_MAX_SANDBOXES` | optional | `500` | Live guest accounts at once; past this, new demos get a 503 |
| `DEMO_TTL_HOURS` | optional | `24` | How long a sandbox lives |
| `FANOUT_POLL_SECONDS` | optional | `2.0` | Safety poll of the op log if a NOTIFY is ever missed |
| `STATIC_DIR` | image | `/srv/static` | The built SPA; unset in development (Vite serves it) |

The client IP for the rate limit comes from `X-Forwarded-For`, trusted from any peer (`--forwarded-allow-ips '*'`). On Koyeb (and Fly) only the edge proxy can reach the instance's port, so that's safe there. Don't publish the container's port directly on a host you expose to the internet without changing that flag.

## Roll back

Koyeb keeps every deployment: service → Deployments → pick the last good one → **Redeploy**. Schema changes so far are additive (new tables, new nullable or defaulted columns, relaxed CHECKs), so the previous image runs against the migrated database.

## Alternative: Fly.io (paid)

`fly.toml` is kept for a paid setup with two always-on machines: `fly launch --no-deploy --copy-config --name <app-name>` (then set `app` and `ALLOWED_ORIGINS` in `fly.toml`), `fly secrets set DATABASE_URL='<direct url>'`, `fly deploy`, `fly scale count 2`. Its `release_command` runs `python -m app.migrate` before machines start; roll back with `fly releases` and `fly deploy --image registry.fly.io/<app-name>:<tag>`.
