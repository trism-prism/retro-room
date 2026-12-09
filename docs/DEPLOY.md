# Deploying retro-room (Render + Neon, free)

The live demo runs on free tiers: the app on a **Render free web service**, the database on **Neon's free plan**. Nobody deploys by hand from a laptop. Render builds the root `Dockerfile` from GitHub, from the Blueprint in `render.yaml`, and redeploys on every push to `main`. Only deploy with the owner's go-ahead.

(Koyeb was the first choice on 2026-12-08, but its free tier is closed to new accounts since Mistral AI bought it.)

## What gets deployed

- **One image** (`Dockerfile` at the repo root). Node builds `client/dist`; the Python stage serves the SPA, `/api` and `/ws` from the same origin, like the Vite proxy does in development. It runs as a non-root user and listens on `$PORT` (Render sets it; 8080 otherwise).
- **One worker.** The free instance has 0.1 CPU and 512 MB, so `WEB_CONCURRENCY=1`. More workers or instances are safe whenever there's room: fan-out goes through the `board_ops` log and Postgres LISTEN/NOTIFY (EDGE M1–M6).
- **Migrations run at startup.** Every worker applies the idempotent schema under an advisory lock before it serves (EDGE F5), so no release step is needed. Schema changes are additive, so a rollback to an older image still runs against the migrated database.

## How the free tiers behave, and why it fits

- **Render's free instance sleeps** after 15 minutes with no inbound traffic. An open tab keeps it up (the client pings every 25 s), and a new request or WebSocket wakes it; the first visit after a quiet spell waits up to about a minute. Render's 750 free instance-hours a month cover one service running all month.
- **Neon's free plan gives 100 compute-hours a month** and suspends the database after 5 minutes idle. While the app runs, it touches the database every 10 s (presence heartbeat), so **the database is awake exactly as long as the app is.** At the smallest size (0.25 CU) that's about **400 awake hours a month**: a visit costs its own length plus the 15 minutes before Render sleeps.
- **Don't add a keep-alive pinger or an uptime monitor.** Keeping the app awake all month (about 744 h) uses up Neon's allowance in about 17 days, and the demo is down until the month resets. A forgotten open tab has the same effect while it's open.
- **To hide the wake-up**, a page that links the demo can wake it when that page opens: `fetch('https://<public-url>/api/health', { mode: 'no-cors' })`. By the time someone clicks, it's usually up.

## One-time setup

1. **Neon: create the database.**
   - New project, Postgres 16 or newer, region **AWS US East (N. Virginia)** (closest to Render's Virginia region).
   - Compute size: set autoscaling to **0.25 CU min and max**, so the 100 CU-hours last as long as possible.
   - **Copy the direct connection string:** turn *Connection pooling* **off** in the Connect dialog, so the host has no `-pooler`. Each worker holds a `LISTEN` session, and Neon's pooler (PgBouncer in transaction mode) silently drops LISTEN/NOTIFY: ops would then reach other workers only through the 2 s safety poll.
   - Use the string as Neon gives it (`?sslmode=require&channel_binding=require`). The app drops `channel_binding`, which asyncpg doesn't support.

2. **Render: create the service from the Blueprint.** Sign in at render.com with GitHub and give Render access to `trism-prism/retro-room`. Then **New → Blueprint**, pick the repo and branch `main`. Render reads `render.yaml`:

   | Setting | Value (from `render.yaml`) |
   |---|---|
   | Service | web, `retro-room`, runtime **Docker**, plan **Free**, region **Virginia** |
   | Build | `./Dockerfile`, context the repo root |
   | Health check | `GET /api/health` |
   | Env `DATABASE_URL` | asked for when the Blueprint is applied: paste the Neon string. Render stores it; it never goes in git |
   | Env `WEB_CONCURRENCY` | `1` |
   | Env `ALLOWED_ORIGINS` | `https://retro-room.onrender.com` (no trailing slash) |

   If the name `retro-room` is taken, Render adds a suffix to the URL. Then set `ALLOWED_ORIGINS` to the real URL (service → Environment, and in `render.yaml`) and redeploy: until it matches, WebSocket handshakes and logged-in writes are refused (wrong origin), so the demo won't work.

## Deploying a change

Merging to `main` redeploys (`autoDeploy` in `render.yaml`). A change to `render.yaml` itself is applied from the Blueprint page.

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
3. The service logs (Render dashboard → service → Logs): no `ERROR` lines, and the listener logs that it connected.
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

The client IP for the rate limit comes from `X-Forwarded-For`, trusted from any peer (`--forwarded-allow-ips '*'`). On Render (and Fly) only the platform's proxy can reach the instance's port, so that's safe there. Don't publish the container's port directly on a host you expose to the internet without changing that flag.

## Roll back

Render keeps every deploy: service → Events → pick the last good deploy → **Rollback**. Schema changes so far are additive (new tables, new nullable or defaulted columns, relaxed CHECKs), so the previous image runs against the migrated database.

## Alternative: Fly.io (paid)

`fly.toml` is kept for a paid setup with two always-on machines: `fly launch --no-deploy --copy-config --name <app-name>` (then set `app` and `ALLOWED_ORIGINS` in `fly.toml`), `fly secrets set DATABASE_URL='<direct url>'`, `fly deploy`, `fly scale count 2`. Its `release_command` runs `python -m app.migrate` before machines start; roll back with `fly releases` and `fly deploy --image registry.fly.io/<app-name>:<tag>`.
