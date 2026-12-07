#!/bin/sh
# Install smoke test (M1-01, ADR-0010 "Consequences"): fresh empty volume owned by an arbitrary
# UID, read-only root, tmpfs /tmp, all caps dropped; read the setup code from the log, POST
# /api/v1/setup, check /readyz, restart-safety, a backup written to /backups (spec scenario 16),
# then clean up. Needs only sh, docker and curl.
#
#   sh scripts/install_smoke.sh                             # builds slipcase:smoke
#   SMOKE_IMAGE=slipcase:dev sh scripts/install_smoke.sh   # reuse a prebuilt image (no build)
set -eu

SMOKE_UID="${SMOKE_UID:-4321}"
SMOKE_PORT="${SMOKE_PORT:-18080}"
SMOKE_IMAGE="${SMOKE_IMAGE:-}"
NAME="slipcase-smoke-$$"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/slipcase-smoke.XXXXXX")"
BASE="http://127.0.0.1:${SMOKE_PORT}"
PASSED=0

log() { printf '== %s\n' "$*"; }
fail() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

cleanup() {
    rc=$?
    if [ "$PASSED" -ne 1 ]; then
        log "failure; container logs follow"
        docker logs "$NAME" 2>&1 | tail -n 60 || true
    fi
    docker rm -f "$NAME" >/dev/null 2>&1 || true
    # Volume files belong to $SMOKE_UID, so empty it as root inside a throwaway container,
    # then drop the host directory.
    if [ -n "$SMOKE_IMAGE" ]; then
        docker run --rm --user 0 --entrypoint sh -v "$WORK:/w" "$SMOKE_IMAGE" \
            -c 'rm -rf /w/data /w/backups' >/dev/null 2>&1 || true
    fi
    rm -rf "$WORK" 2>/dev/null || true
    exit "$rc"
}
trap cleanup EXIT INT TERM

command -v docker >/dev/null || fail "docker not found"
command -v curl >/dev/null || fail "curl not found"

if [ -z "$SMOKE_IMAGE" ]; then
    SMOKE_IMAGE="slipcase:smoke"
    log "building $SMOKE_IMAGE"
    docker build -t "$SMOKE_IMAGE" "$ROOT"
fi

log "preparing empty volume owned by UID $SMOKE_UID"
mkdir -p "$WORK/data" "$WORK/backups"
docker run --rm --user 0 --entrypoint sh -v "$WORK:/w" "$SMOKE_IMAGE" \
    -c "chown $SMOKE_UID:$SMOKE_UID /w/data /w/backups && chmod 0700 /w/data"

wait_ready() {
    i=0
    code=""
    while [ "$i" -lt 60 ]; do
        code="$(curl -s -o /dev/null -w '%{http_code}' "$BASE/readyz" || true)"
        [ "$code" = "200" ] && return 0
        [ "$(docker inspect -f '{{.State.Running}}' "$NAME")" = "true" ] || fail "container exited early"
        i=$((i + 1))
        sleep 1
    done
    fail "/readyz did not return 200 within 60s (last: $code)"
}

setup_state() { curl -s "$BASE/api/v1/setup" | tr -d ' \n'; }

# Loopback Origin whose host matches Host: passes the setup Origin check, derives no base URL.
post_setup() {
    curl -s -o "$WORK/resp.json" -w '%{http_code}' -X POST "$BASE/api/v1/setup" \
        -H 'Content-Type: application/json' -H "Origin: $BASE" -d "$1"
}

log "starting container (UID $SMOKE_UID, read-only root, tmpfs /tmp, cap-drop ALL)"
docker run -d --name "$NAME" \
    --user "$SMOKE_UID:$SMOKE_UID" \
    --read-only --tmpfs /tmp:rw,nosuid,nodev,size=128m \
    --cap-drop ALL --security-opt no-new-privileges:true \
    -p "127.0.0.1:${SMOKE_PORT}:8080" \
    -e TZ=UTC \
    -v "$WORK/data:/data" -v "$WORK/backups:/backups" \
    "$SMOKE_IMAGE" >/dev/null
wait_ready
log "/readyz = 200"

log "reading setup code from the log"
CODE=""
i=0
while [ "$i" -lt 20 ] && [ -z "$CODE" ]; do
    CODE="$(docker logs "$NAME" 2>&1 \
        | grep -Eo '[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}' | tail -n 1 || true)"
    [ -n "$CODE" ] || { i=$((i + 1)); sleep 1; }
done
[ -n "$CODE" ] || fail "no setup code found in container log"

[ "$(setup_state)" = '{"setup_required":true}' ] || fail "GET /api/v1/setup did not report setup_required=true"

BODY="$(printf '{"setup_code":"%s","username":"smoke","password":"smoke-test passphrase 12345","display_name":"Smoke","base_url":null,"confirm_origin_change":false}' "$CODE")"

log "POST /api/v1/setup"
code="$(post_setup "$BODY")"
[ "$code" = "201" ] || { cat "$WORK/resp.json" >&2; fail "setup returned $code, expected 201"; }

log "second setup must be refused"
code="$(post_setup "$BODY")"
[ "$code" = "409" ] || fail "second setup returned $code, expected 409"

log "restart and check persistence"
docker restart "$NAME" >/dev/null
wait_ready
[ "$(setup_state)" = '{"setup_required":false}' ] \
    || fail "setup_required did not stay false after restart (data not persisted?)"
# Checked from inside the container: on Linux the data dir is 0700 and owned by the container UID,
# so the host user running this script cannot stat files in it.
docker exec "$NAME" test -f /data/current/db/catalog.sqlite3 \
    || fail "catalog database missing in the mounted volume"

# Spec scenario 16: the real image, under this non-default UID with a read-only root, writes a
# backup archive into /backups. The archive is 0600 and owned by $SMOKE_UID, so it is listed and
# checked from inside the container, never from the host user.
log "backup: slipcase-admin backup, then ls /backups (UID $SMOKE_UID)"
docker exec "$NAME" slipcase-admin backup >"$WORK/backup.txt" 2>&1 \
    || { cat "$WORK/backup.txt" >&2; fail "slipcase-admin backup failed"; }
LISTING="$(docker exec "$NAME" ls -1 /backups)"
ARCHIVE="$(printf '%s\n' "$LISTING" | grep -E '^slipcase-backup-.*\.zip$' | head -n 1 || true)"
[ -n "$ARCHIVE" ] || { printf '%s\n' "$LISTING" >&2; fail "no slipcase-backup-*.zip in /backups after a backup"; }
OWNER="$(docker exec "$NAME" stat -c '%u' "/backups/$ARCHIVE")"
[ "$OWNER" = "$SMOKE_UID" ] || fail "backup archive is owned by UID $OWNER, expected $SMOKE_UID"
SIZE="$(docker exec "$NAME" stat -c '%s' "/backups/$ARCHIVE")"
[ "$SIZE" -gt 0 ] || fail "backup archive $ARCHIVE is empty"
log "restore --verify-only on $ARCHIVE (changes nothing)"
docker exec "$NAME" slipcase-admin restore "/backups/$ARCHIVE" --verify-only --data-dir /data/tmp/verify >"$WORK/verify.txt" 2>&1 \
    || { cat "$WORK/verify.txt" >&2; fail "the backup archive does not verify"; }

PASSED=1
echo "install smoke: PASS ($ARCHIVE written to /backups by UID $SMOKE_UID)"
