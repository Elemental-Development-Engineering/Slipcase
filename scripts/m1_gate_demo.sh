#!/usr/bin/env bash
# M1 gate demo (docs/implementation-plan.md §14 M1 gate), scripted against the real image.
#
#   setup code -> human login -> add book manually -> search -> search via accessionctl ->
#   agent dry-runs then adds a second copy -> audit shows agent + sponsor -> restart without loss
#
# "Search on phone" is the one manual step (docs/verification-pending.md); the same search is
# exercised here over REST.
#
# Usage: GATE_IMAGE=accession:dev scripts/m1_gate_demo.sh   (default: builds accession:gate)
# Needs: docker, curl, python3, uv. Leaves nothing running.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PORT="${GATE_PORT:-18081}"
BASE="http://127.0.0.1:${PORT}"
NAME="accession-m1-gate-$$"
WORK="$(mktemp -d)"
JAR="$WORK/cookies.txt"
IMAGE="${GATE_IMAGE:-}"

step() { printf '\n== %s\n' "$*"; }
fail() { printf 'GATE FAIL: %s\n' "$*" >&2; exit 1; }
json() { python3 -c "import json,sys; d=json.load(sys.stdin); print(eval(sys.argv[1], {'d': d}))" "$1"; }
VOL="$NAME-data"
cleanup() { docker rm -f "$NAME" >/dev/null 2>&1 || true; docker volume rm -f "$VOL" >/dev/null 2>&1 || true; rm -rf "$WORK"; }
trap cleanup EXIT

if [ -z "$IMAGE" ]; then
  step "building image accession:gate"
  docker build -q -t accession:gate "$ROOT" >/dev/null
  IMAGE=accession:gate
fi

# A named volume, not a bind mount: Docker Desktop bind mounts (virtiofs) are not coherent for
# SQLite WAL shared memory across processes (server + `docker exec accession-admin`). The volume is
# pre-populated so Docker does not reset its ownership to the image's /data on every mount.
docker volume create "$VOL" >/dev/null
docker run --rm --user 0 --entrypoint sh -v "$VOL:/data" "$IMAGE" -c 'mkdir -p /data/db && chown -R 4321:4321 /data && chmod 700 /data'
start() {
  docker run -d --name "$NAME" --user 4321:4321 --read-only --tmpfs /tmp \
    --cap-drop ALL --security-opt no-new-privileges:true \
    -v "$VOL:/data" -p "127.0.0.1:${PORT}:8080" "$IMAGE" >/dev/null
  for _ in $(seq 1 60); do
    [ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/readyz")" = 200 ] && return 0
    sleep 1
  done
  docker logs "$NAME" | tail -20; fail "/readyz never became 200"
}
admin() { docker exec -i "$NAME" accession-admin "$@"; }
ctl() { ACCESSION_URL="$BASE" ACCESSION_TOKEN="$TOKEN" uv run -q --project "$ROOT/clients/accessionctl" accessionctl "$@"; }
api() { # method path [body]  (cookie session + CSRF)
  local m="$1" p="$2" b="${3:-}"
  local args=(-s -b "$JAR" -c "$JAR" -X "$m" -H "Origin: $BASE" -H "Content-Type: application/json")
  [ -n "${CSRF:-}" ] && args+=(-H "X-CSRF-Token: $CSRF")
  [ "$m" = POST ] && [ "$p" = /api/v1/catalog-entries ] && args+=(-H "Idempotency-Key: $(python3 -c 'import uuid;print(uuid.uuid4())')")
  [ -n "$b" ] && args+=(--data "$b")
  curl "${args[@]}" -w '\n%{http_code}' "$BASE$p"
}
body() { sed '$d' <<<"$1"; }
code() { tail -n1 <<<"$1"; }

step "1. start a fresh instance (empty volume, UID 4321, read-only root)"
start

step "2. setup code from the log -> create the first admin"
SETUP_CODE=""
for _ in $(seq 1 20); do
  # `|| true`: with pipefail a log without a code yet must not abort before the loud failure below.
  SETUP_CODE="$(docker logs "$NAME" 2>&1 | grep -Eo '[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}' | tail -1 || true)"
  [ -n "$SETUP_CODE" ] && break
  sleep 1
done
[ -n "$SETUP_CODE" ] || { docker logs "$NAME" 2>&1 | tail -20; fail "no setup code in the container log (is the data dir writable by UID 4321?)"; }
R="$(api POST /api/v1/setup "{\"setup_code\":\"$SETUP_CODE\",\"username\":\"ada\",\"password\":\"correct horse battery staple\",\"display_name\":\"Ada\"}")"
[ "$(code "$R")" = 201 ] || fail "setup: $(code "$R") $(body "$R")"
R="$(api POST /api/v1/setup "{\"setup_code\":\"$SETUP_CODE\",\"username\":\"eve\",\"password\":\"correct horse battery staple\",\"display_name\":\"Eve\"}")"
[ "$(code "$R")" = 409 ] || fail "second setup should be 409, got $(code "$R")"
echo "setup ok; second setup refused (409)"

step "3. human logout + login"
CSRF="$(body "$(api GET /api/v1/auth/me)" | json "d['csrf_token']")"
[ "$(code "$(api POST /api/v1/auth/logout)")" = 204 ] || fail "logout"
CSRF=""
R="$(api POST /api/v1/auth/login '{"username":"ada","password":"correct horse battery staple"}')"
[ "$(code "$R")" = 200 ] || fail "login: $(body "$R")"
CSRF="$(body "$R" | json "d['csrf_token']")"
echo "logged in as $(body "$R" | json "d['user']['username']")"

step "4. unauthenticated write is blocked"
U="$(curl -s -o /dev/null -w '%{http_code}' -X POST -H "Origin: $BASE" -H 'Content-Type: application/json' --data '{}' "$BASE/api/v1/catalog-entries")"
[ "$U" = 401 ] || fail "unauthenticated write returned $U"
echo "anonymous POST -> 401"

step "5. human adds a book manually"
R="$(api POST /api/v1/catalog-entries '{"work":{"mode":"new","type":"BOOK","title":"The Lantern Keeper","original_year":1993,"metadata_state":"VERIFIED"},"release":{"mode":"new","display_name":"Paperback","release_year":1994,"metadata_state":"VERIFIED","formats":[{"code":"PAPERBACK","quantity":1}],"identifiers":[{"scheme":"ISBN_13","value":"9781000000313"}]},"holding":{"ownership_kind":"PHYSICAL","status":"OWNED","condition":"GOOD"}}')"
[ "$(code "$R")" = 201 ] || fail "add: $(body "$R")"
WORK_ID="$(body "$R" | json "d['work']['id']")"
RELEASE_ID="$(body "$R" | json "d['release']['id']")"
echo "work $WORK_ID, release $RELEASE_ID"

step "6. search over REST (the phone uses this same endpoint)"
R="$(api GET '/api/v1/search?q=lantern')"
[ "$(code "$R")" = 200 ] || fail "search: $(body "$R")"
grep -q "$WORK_ID" <<<"$(body "$R")" || fail "search did not find the work"
echo "REST search finds the work"

step "7. issue an agent token (catalog:read + catalog:write, sponsored by ada)"
TOKEN="$(admin tokens create --name malcador --sponsor ada --scope catalog:read --scope catalog:write --json | json "d['token']")"
[[ "$TOKEN" == acc_* ]] || fail "no token issued"
ctl auth check

step "8. search via accessionctl"
ctl search lantern --json | grep -q "$WORK_ID" || fail "accessionctl search did not find the work"
echo "accessionctl search finds the work"

step "9. agent dry-runs adding a second copy (nothing is written)"
# M6 review policy (ADR-0006): an agent adds a copy directly only to a VERIFIED Release, with the
# scanned code as exact-identifier evidence. Without that evidence the dry run says "review".
ENTRY="$WORK/second-copy.json"
UNPROVEN="$WORK/second-copy-no-evidence.json"
printf '{"release":{"mode":"existing","release_id":"%s"},"holding":{"ownership_kind":"PHYSICAL","status":"OWNED","condition":"FAIR"}}' "$RELEASE_ID" >"$UNPROVEN"
printf '{"release":{"mode":"existing","release_id":"%s"},"holding":{"ownership_kind":"PHYSICAL","status":"OWNED","condition":"FAIR"},"evidence":{"identifiers":[{"scheme":"ISBN_13","value":"9781000000313"}]}}' "$RELEASE_ID" >"$ENTRY"
[ "$(ctl catalog add --file "$UNPROVEN" --dry-run --json | json "d['requires_review']")" = True ] || fail "an unproven agent copy add should need review"
KEY="gate-second-copy-$$"
holdings() { docker exec "$NAME" rm -f /tmp/count.sqlite3; admin snapshot --out /tmp/count.sqlite3 >/dev/null && docker exec "$NAME" python -c "import sqlite3;print(sqlite3.connect('/tmp/count.sqlite3').execute('select count(*) from holdings').fetchone()[0])"; }
BEFORE="$(holdings)"
DRY="$(ctl catalog add --file "$ENTRY" --dry-run --idempotency-key "$KEY" --json)"
[ "$(json "d['dry_run']" <<<"$DRY")" = True ] || fail "dry run flag missing"
[ "$(json "d['requires_review']" <<<"$DRY")" = False ] || fail "dry run requires review"
json "[w['code'] for w in d['warnings']]" <<<"$DRY"
[ "$(holdings)" = "$BEFORE" ] || fail "dry run wrote a holding"
echo "dry run ok; holdings still $BEFORE"

step "10. agent adds the second copy; a retry with the same key does not duplicate it"
H1="$(ctl catalog add --file "$ENTRY" --idempotency-key "$KEY" --json | json "d['holding']['id']")"
H2="$(ctl catalog add --file "$ENTRY" --idempotency-key "$KEY" --json | json "d['holding']['id']")"
[ "$H1" = "$H2" ] || fail "retry created a different holding ($H1 vs $H2)"
N="$(holdings)"; [ "$N" = "$((BEFORE + 1))" ] || fail "expected exactly one new holding (before $BEFORE, now [$N])"
echo "holding $H1 created once"

step "11. audit shows the agent and its sponsor"
AUDIT="$(docker exec "$NAME" python -c "
import sqlite3
c = sqlite3.connect('/tmp/count.sqlite3')
row = c.execute(\"select a.actor_label, u.username, a.action from audit_events a left join users u on u.id = a.sponsor_user_id where a.entity_id = ?\", ('$H1',)).fetchone()
print(row)")"
echo "$AUDIT"
grep -q "agent:malcador" <<<"$AUDIT" && grep -q "'ada'" <<<"$AUDIT" || fail "audit row lacks agent/sponsor"

step "12. restart without loss"
docker restart "$NAME" >/dev/null
READY=""
for _ in $(seq 1 60); do
  [ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/readyz")" = 200 ] && { READY=1; break; }
  sleep 1
done
[ -n "$READY" ] || { docker logs "$NAME" 2>&1 | tail -20; fail "/readyz not 200 within 60s after restart"; }
ctl work show "$WORK_ID" --json | grep -q "The Lantern Keeper" || fail "work missing after restart"
[ "$(holdings)" = "$((BEFORE + 1))" ] || fail "holding count changed across restart"
R="$(api GET /api/v1/auth/me)"
[ "$(code "$R")" = 200 ] || fail "session lost across restart"
echo "work, holdings and session survive restart"

printf '\nM1 GATE DEMO: PASS (manual remainder: search on a phone — docs/verification-pending.md)\n'
