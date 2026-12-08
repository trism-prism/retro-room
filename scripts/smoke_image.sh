#!/usr/bin/env bash
# Smoke-test the production image (CI, Linux): migrate, serve the SPA + API + WebSocket on one origin, then seed
# the demo twice (the second run must change nothing).
#   SMOKE_DATABASE_URL=postgresql://... scripts/smoke_image.sh retro-room:ci
set -euo pipefail
IMAGE=${1:-retro-room:prod}
DB=${SMOKE_DATABASE_URL:?set SMOKE_DATABASE_URL}
PORT=${SMOKE_PORT:-18080}
BASE="http://127.0.0.1:$PORT"

docker run --rm --network host -e DATABASE_URL="$DB" "$IMAGE" python -m app.migrate
cid=$(docker run -d --network host -e DATABASE_URL="$DB" -e PORT="$PORT" -e ALLOWED_ORIGINS="$BASE" \
  -e COOKIE_SECURE=0 "$IMAGE")
ok=0
trap '[ $ok = 1 ] || docker logs "$cid" | tail -40; docker rm -f "$cid" >/dev/null' EXIT

for _ in $(seq 1 30); do curl -sf "$BASE/api/health" >/dev/null && break; sleep 1; done
fail() { echo "SMOKE FAIL: $*"; exit 1; }
[ "$(curl -sf "$BASE/api/health")" = '{"ok":true}' ] || fail health
curl -sf "$BASE/" | grep -q '<div id="root">' || fail "index.html at /"
curl -sf "$BASE/retro/00000000-0000-0000-0000-000000000000" | grep -q '<div id="root">' || fail "SPA deep link"
asset=$(curl -sf "$BASE/" | grep -o '/assets/[^"]*\.js' | head -1)
curl -sfD - -o /dev/null "$BASE$asset" | grep -qi 'cache-control: .*immutable' || fail "immutable assets"
[ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/nope")" = 404 ] || fail "unknown API path is not the SPA"
[ "$(docker exec "$cid" id -un)" = app ] || fail "runs as non-root"

seq_sum() { docker run --rm --network host postgres:16 psql "$DB" -tAc "SELECT coalesce(sum(seq),0) FROM boards"; }
DEMO_PASSWORD=smoke-pass-123 python scripts/seed_demo.py "$BASE"
first=$(seq_sum)
DEMO_PASSWORD=smoke-pass-123 python scripts/seed_demo.py "$BASE"
[ "$(seq_sum)" = "$first" ] || fail "second seed changed the boards"
ok=1
echo "SMOKE OK (board seq total $first)"
