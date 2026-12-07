#!/bin/sh
# Installer end-to-end test against real Docker (`make install-e2e`): packs a locally built image
# into a side-load bundle laid out like a release candidate's (docs/guides/garage-agent-rc-sideload.md),
# then runs install.sh in bundle mode into a temp directory and drives the `accession` helper:
# ready, the built-in https address and certificate names, claim with the printed setup code
# through the API, status, agent add (the env-file mode: no OS account is created) with an
# authenticated REST and MCP call using the delivered token, agent list, check and access, an
# offline install of the image's client bundle in a throwaway container (no network, non-root),
# agent remove (the token then gets 401), backup, update (same version: "Already on", a backup
# first), a second install with the same --name (refused, nothing left, the first untouched), a
# failed fresh install next to a catalog volume it did not make (the volume survives, with its
# data; on Docker Desktop the volume first stops the install), uninstall --delete-data.
# Cleans up everything it created, also on failure.
#
#   sh scripts/install_e2e.sh                               # builds easy-installer-accession:e2e
#   E2E_IMAGE=accession:dev sh scripts/install_e2e.sh       # reuse a prebuilt image
#
# Names: project, container and volume are E2E_NAME (default `easy-installer-e2e`); host ports
# E2E_PORT and E2E_HTTPS_PORT (default 18110, 18111). The image is retagged as the release image
# ghcr.io/elemental-development-engineering/accession:0.0.0-e2e for the run, then untagged
# (E2E_RELEASE_REPO names another repository, to leave that one alone while a release is built).
set -eu

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
E2E_IMAGE="${E2E_IMAGE:-}"
E2E_PORT="${E2E_PORT:-18110}"
E2E_HTTPS_PORT="${E2E_HTTPS_PORT:-18111}"
E2E_NAME="${E2E_NAME:-easy-installer-e2e}"
VERSION=0.0.0-e2e
REL_IMAGE="${E2E_RELEASE_REPO:-ghcr.io/elemental-development-engineering/accession}:$VERSION"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/easy-installer-e2e.XXXXXX")"
WORK="$(cd "$WORK" && pwd -P)"
BUNDLE="$WORK/accession-$VERSION-bundle"
DIR="$WORK/$E2E_NAME"
BASE="http://127.0.0.1:$E2E_PORT"
PASSED=0

log() { printf '== %s\n' "$*"; }
# extract VAR: the text of one of install.sh's embedded agent-side scripts (VAR='...').
extract() { sed -n "/^$1='/,/'\$/p" "$ROOT/install.sh" | sed -e "1s/^$1='//" -e "\$s/'\$//"; }
fail() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

cleanup() {
    rc=$?
    if [ "$PASSED" -ne 1 ] && [ -f "$DIR/compose.yaml" ]; then
        log "failure; container logs follow"
        (cd "$DIR" && docker compose logs --tail 60 accession 2>&1) || true
    fi
    if [ -f "$DIR/compose.yaml" ]; then
        (cd "$DIR" && docker compose down -v >/dev/null 2>&1) || true
    fi
    docker rm -f "$E2E_NAME" >/dev/null 2>&1 || true
    docker volume rm "${E2E_NAME}_accession-data" >/dev/null 2>&1 || true
    docker rm -f "$E2E_NAME-p0" >/dev/null 2>&1 || true
    docker network rm "$E2E_NAME-p0_default" >/dev/null 2>&1 || true
    docker volume rm "$E2E_NAME-p0_accession-data" >/dev/null 2>&1 || true
    if [ -d "$DIR" ] && docker image inspect "$REL_IMAGE" >/dev/null 2>&1; then
        docker run --rm --user 0 --entrypoint sh -v "$WORK:/w" "$REL_IMAGE" -c "rm -rf /w/$E2E_NAME" >/dev/null 2>&1 || true
    fi
    docker image rm "$REL_IMAGE" >/dev/null 2>&1 || true
    rm -rf "$WORK" 2>/dev/null || true
    exit "$rc"
}
trap cleanup EXIT INT TERM

command -v docker >/dev/null || fail "docker not found"
command -v curl >/dev/null || fail "curl not found"
docker image inspect "$REL_IMAGE" >/dev/null 2>&1 && fail "$REL_IMAGE already exists; remove it first"

if [ -z "$E2E_IMAGE" ]; then
    E2E_IMAGE="easy-installer-accession:e2e"
    log "building $E2E_IMAGE"
    docker build -q --build-arg VERSION="$VERSION" -t "$E2E_IMAGE" "$ROOT" >/dev/null
fi

log "packing the bundle ($REL_IMAGE)"
mkdir -p "$BUNDLE"
docker tag "$E2E_IMAGE" "$REL_IMAGE"
docker save "$REL_IMAGE" | gzip -1 >"$BUNDLE/image.tar.gz"
docker image rm "$REL_IMAGE" >/dev/null   # the installer must load it from the bundle
sed -E "s|^([[:space:]]*image:[[:space:]]*)[^[:space:]]+|\1$REL_IMAGE|" "$ROOT/compose.yaml" >"$BUNDLE/compose.yaml"
cp "$ROOT/.env.example" "$ROOT/install.sh" "$BUNDLE/"
if command -v sha256sum >/dev/null 2>&1; then SUM="sha256sum"; else SUM="shasum -a 256"; fi
(cd "$BUNDLE" && $SUM image.tar.gz compose.yaml .env.example install.sh >SHA256SUMS)

log "install.sh in bundle mode into $DIR"
OUT="$WORK/install.out"
sh "$BUNDLE/install.sh" --yes --no-tailscale --dir "$DIR" --port "$E2E_PORT" --https-port "$E2E_HTTPS_PORT" \
    >"$OUT" 2>"$WORK/install.err" </dev/null || { cat "$OUT" "$WORK/install.err" >&2; fail "install.sh failed"; }
log "installer output (verbatim)"
cat "$OUT"
[ "$(wc -l <"$OUT")" -le 45 ] || fail "the installer printed more than 45 lines"
grep -q "docker load" "$WORK/install.err" && fail "installer leaked docker output"
[ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/readyz")" = 200 ] || fail "/readyz is not 200 after install"
CODE="$(sed -n 's|.*/setup#code=\([0-9A-Z-]*\).*|\1|p' "$OUT" | head -n 1)"
[ -n "$CODE" ] || fail "the installer printed no setup link"
LATEST="$(cd "$DIR" && docker compose logs --no-log-prefix accession 2>&1 \
    | sed -n 's/.*ACCESSION SETUP CODE: \([0-9A-Z-]*\).*/\1/p' | tail -n 1)"
[ "$CODE" = "$LATEST" ] || fail "printed code $CODE is not the latest in the log ($LATEST)"
grep -q "^PUID=$(id -u)$" "$DIR/.env" || fail ".env does not run the container as $(id -u)"
[ -x "$DIR/accession" ] || fail "the accession helper was not installed"

log "built-in https (ADR-0014): summary line, listener, certificate names from HTTPS_HOSTS"
grep -q "Secure (built in):   https://[^ ]*:$E2E_HTTPS_PORT\$" "$OUT" || fail "the summary has no built-in https address"
CONN="$(curl -ks "https://127.0.0.1:$E2E_HTTPS_PORT/api/v1/connection" | tr -d ' \n')"
[ "$CONN" = "{\"auto_https\":true,\"https_port\":$E2E_HTTPS_PORT}" ] || fail "https /api/v1/connection said: $CONN"
HOSTS="$(sed -n 's/^HTTPS_HOSTS=//p' "$DIR/.env")"
DOCTOR="$(cd "$DIR" && { docker compose exec -T accession accession-admin doctor 2>/dev/null || true; })"
TLS="$(printf '%s\n' "$DOCTOR" | grep '^\[ *[A-Z]*\] tls: ' || true)"
case "$TLS" in *"automatic HTTPS on port 8443 (published as $E2E_HTTPS_PORT)"*) ;; *) fail "doctor tls: $TLS" ;; esac
printf '%s\n' "$DOCTOR" | grep '\] https_hosts: ' && fail "the app left HTTPS_HOSTS entries out ($HOSTS)"
for h in $(printf '%s' "$HOSTS" | tr ',' ' '); do
    lower="$(printf '%s' "$h" | tr '[:upper:]' '[:lower:]')"
    case "$(printf '%s' "$TLS" | tr '[:upper:]' '[:lower:]')" in *"$lower"*) ;; *) fail "certificate lacks $h (HTTPS_HOSTS=$HOSTS): $TLS" ;; esac
done
echo "HTTPS_HOSTS=$HOSTS"
echo "$TLS"

log "accession setup-link (real QR from accession-admin qr)"
"$DIR/accession" setup-link | tee "$WORK/link.out"
grep -q "setup#code=$CODE" "$WORK/link.out" || fail "setup-link did not repeat the code"

log "claim through the API with the printed code"
BODY="$(printf '{"setup_code":"%s","username":"e2e","password":"e2e-test passphrase 12345","display_name":"E2E","base_url":null,"confirm_origin_change":false}' "$CODE")"
status="$(curl -s -o "$WORK/setup.json" -w '%{http_code}' -X POST "$BASE/api/v1/setup" \
    -H 'Content-Type: application/json' -H "Origin: $BASE" -d "$BODY")"
[ "$status" = 201 ] || { cat "$WORK/setup.json" >&2; fail "setup returned $status"; }

log "accession status"
"$DIR/accession" status | tee "$WORK/status.out"
grep -q "Setup:               done" "$WORK/status.out" || fail "status does not say setup is done"
grep -q "Ready:               yes" "$WORK/status.out" || fail "status does not say ready"
grep -q "Secure (built in):   https://[^ ]*:$E2E_HTTPS_PORT\$" "$WORK/status.out" || fail "status shows no built-in https address"

log "claimed: a name answers only once allowed (accession-admin hosts, as for a Tailscale name)"
host_status() { curl -s -o /dev/null -w '%{http_code}' -H "Host: $1" "$BASE/api/v1/version"; }
[ "$(host_status e2e-name.example)" = 400 ] || fail "an unknown name is answered after the claim"
(cd "$DIR" && docker compose exec -T accession accession-admin hosts add e2e-name.example) >/dev/null || fail "hosts add failed"
[ "$(host_status e2e-name.example)" = 200 ] || fail "an added name is not answered"
(cd "$DIR" && docker compose exec -T accession accession-admin hosts remove e2e-name.example) >/dev/null || fail "hosts remove failed"
[ "$(host_status e2e-name.example)" = 400 ] || fail "a removed name is still answered"

log "accession agent add (no --user: the token goes into agents/<name>.env)"
"$DIR/accession" agent add e2e-agent >"$WORK/agent.out" 2>"$WORK/agent.err" </dev/null \
    || { cat "$WORK/agent.out" "$WORK/agent.err" >&2; fail "agent add failed"; }
log "agent add output (verbatim)"
cat "$WORK/agent.out" "$WORK/agent.err"
ENVF="$DIR/agents/e2e-agent.env"
[ -f "$ENVF" ] || fail "agent add did not write $ENVF"
# shellcheck disable=SC2012
case "$(ls -ln "$ENVF" | awk '{print $1}')" in -rw-------*) ;; *) fail "$ENVF is not mode 0600" ;; esac
# The secret: read from the file into memory only; never printed, never in an argument list.
TOKEN="$(sed -n 's/^ACCESSION_TOKEN=//p' "$ENVF")"
case "$TOKEN" in acc_*) ;; *) fail "$ENVF holds no token" ;; esac
for f in "$WORK/agent.out" "$WORK/agent.err" "$DIR/agents/e2e-agent.agent"; do
    printf '%s\n' "$TOKEN" | grep -qF -f - "$f" && fail "the token secret appears in $f"
done
grep -q "^Checked: the token in .* reached .* as agent:e2e-agent (REST and MCP answer, via curl)" "$WORK/agent.out" \
    || grep -q "Checked: the token in .* as agent:e2e-agent (REST and MCP answer, via curl)" "$WORK/agent.out" \
    || fail "agent add did not report a successful check"
[ "$(cd "$DIR" && docker compose exec -T accession accession-admin mcp status)" = "mcp_enabled = true (setting)" ] \
    || fail "agent add did not turn MCP on"

log "an authenticated call with the delivered token (REST and MCP)"
auth() { printf 'header = "Authorization: Bearer %s"\n' "$TOKEN"; }
status="$(auth | curl -s -o "$WORK/me.json" -w '%{http_code}' -K - "$BASE/api/v1/auth/me")"
[ "$status" = 200 ] || { cat "$WORK/me.json" >&2; fail "/api/v1/auth/me with the delivered token returned $status"; }
grep -q 'e2e-agent' "$WORK/me.json" || fail "/api/v1/auth/me did not name the agent"
INIT='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"e2e","version":"1"}}}'
status="$({ auth; printf 'header = "Content-Type: application/json"\nheader = "Accept: application/json, text/event-stream"\n'; } \
    | curl -s -o "$WORK/mcp.json" -w '%{http_code}' -K - --data "$INIT" "$BASE/mcp")"
[ "$status" = 200 ] || { cat "$WORK/mcp.json" >&2; fail "MCP initialize with the delivered token returned $status"; }
echo "ok: GET /api/v1/auth/me 200, POST /mcp initialize 200"
if command -v uv >/dev/null 2>&1; then
    # The commands `agent add` runs as the agent's account when accessionctl is installed.
    TOKEN_FILE="$WORK/agent-token"
    (umask 077 && printf '%s\n' "$TOKEN" >"$TOKEN_FILE")
    (cd "$ROOT/clients/accessionctl" && ACCESSION_URL="$BASE" uv run --quiet --locked accessionctl auth check \
        --token-file "$TOKEN_FILE" >/dev/null) || fail "accessionctl auth check with the delivered token failed"
    (cd "$ROOT/clients/accessionctl" && ACCESSION_URL="$BASE" uv run --quiet --locked accessionctl mcp \
        --token-file "$TOKEN_FILE" </dev/null >/dev/null 2>"$WORK/bridge.err") \
        || { cat "$WORK/bridge.err" >&2; fail "the accessionctl MCP bridge did not connect"; }
    echo "ok: accessionctl auth check and the MCP bridge (accessionctl mcp </dev/null) with the token file"
fi
log "how the server sees a same-host agent (client_ip of those requests; plain-HTTP warning?)"
(cd "$DIR" && docker compose logs --no-log-prefix accession 2>&1) | grep '"/api/v1/auth/me"' | tail -n 1 \
    | sed -n 's/.*"client_ip": *"\([^"]*\)".*/client_ip of a request to 127.0.0.1: \1/p'
if (cd "$DIR" && docker compose logs --no-log-prefix accession 2>&1) | grep -q 'agent token used over plain HTTP from a non-loopback client'; then
    echo "the server logged its once-a-day plain-HTTP warning for this token"
else
    echo "no plain-HTTP warning"
fi

log "accession agent list / check"
"$DIR/accession" agent list | tee "$WORK/agent-list.out"
grep -Eq '^e2e-agent +propose ' "$WORK/agent-list.out" || fail "agent list does not show e2e-agent with propose access"
"$DIR/accession" agent check e2e-agent </dev/null | tee "$WORK/agent-check.out" || fail "agent check failed"

log "accession agent access e2e-agent read: new scopes and tool list, same secret"
grep -q 'catalog_propose_change' "$WORK/agent.out" || fail "the propose block from agent add lists no catalog_propose_change"
"$DIR/accession" agent access e2e-agent read </dev/null >"$WORK/agent-access.out" 2>&1 \
    || { cat "$WORK/agent-access.out" >&2; fail "agent access failed"; }
cat "$WORK/agent-access.out"
grep -q "agent:e2e-agent: propose -> read" "$WORK/agent-access.out" || fail "agent access did not report the change"
grep -q "restart the agent runtime" "$WORK/agent-access.out" || fail "agent access did not say to restart the agent"
grep -q 'include: \[.*catalog_search' "$WORK/agent-access.out" || fail "agent access printed no tool list"
grep -q 'catalog_propose_change' "$WORK/agent-access.out" && fail "the read block still lists catalog_propose_change"
(cd "$DIR" && docker compose exec -T accession accession-admin tokens list) | grep ' agent:e2e-agent ' \
    | grep -q ' scopes=catalog:read ' || fail "the token's scopes are not catalog:read"
status="$(auth | curl -s -o /dev/null -w '%{http_code}' -K - "$BASE/api/v1/auth/me")"
[ "$status" = 200 ] || fail "after agent access the same secret returned $status"
"$DIR/accession" agent list | grep -Eq '^e2e-agent +read ' || fail "agent list does not show read access"
printf '%s\n' "$TOKEN" | grep -qF -f - "$WORK/agent-access.out" && fail "the token secret appears in the agent access output"
echo "ok: agent access read: scopes catalog:read, no proposal tools in the block, the same secret still answers 200"

log "the client bundle in the image installs offline (no network) as a non-root user"
CL_SCRIPT="$WORK/agent-clients.sh"
extract AGENT_CLIENTS_SCRIPT >"$CL_SCRIPT"
(cd "$DIR" && docker compose exec -T accession accession-admin clients export) >"$WORK/clients.tar"
docker run --rm -i --network none --user 4242:4242 -e HOME=/tmp/h --entrypoint sh \
    -v "$CL_SCRIPT:/agent-clients.sh:ro" "$REL_IMAGE" \
    -c 'mkdir -p /tmp/h/.hermes && sh /agent-clients.sh auto auto yes 0 && /tmp/h/.local/bin/accessionctl --version' \
    <"$WORK/clients.tar" | tee "$WORK/clients.out"
grep -q "^skill /tmp/h/.hermes/skills/accession$" "$WORK/clients.out" || fail "the skill was not installed"
grep -q "^cli venv /tmp/h/.local/bin/accessionctl " "$WORK/clients.out" || fail "accessionctl was not installed offline"

log "the isolation check and the token writer on Linux (dash), as a non-root account"
extract AGENT_ISOLATION_SCRIPT >"$WORK/agent-isolation.sh"
extract AGENT_WRITER_SCRIPT >"$WORK/agent-writer.sh"
printf 'acc_e2efakefake0_not-a-real-secret\n' | docker run --rm -i --network none --user 0 --entrypoint sh \
    -v "$WORK/agent-isolation.sh:/iso.sh:ro" -v "$WORK/agent-writer.sh:/writer.sh:ro" "$REL_IMAGE" -c '
    set -e
    mkdir -p /srv/acc/data /home/agent/.hermes
    chmod 700 /srv/acc/data && : >/srv/acc/.env && chmod 600 /srv/acc/.env
    printf "KEEP=1\nACCESSION_TOKEN=old\n" >/home/agent/.hermes/.env
    chown -R 4242:4242 /home/agent
    run() { setpriv --reuid 4242 --regid 4242 --clear-groups env HOME=/home/agent "$@"; }
    run sh /iso.sh /srv/acc /nonexistent.sock
    run sh /writer.sh http://127.0.0.1:8080 auto e2e
    stat -c "%a %n" /home/agent/.config/accession /home/agent/.config/accession/token /home/agent/.hermes/.env
    sed "s/=acc_.*/=acc_<redacted>/" /home/agent/.hermes/.env' | tee "$WORK/writer.out"
[ "$(grep -c '^ok ' "$WORK/writer.out")" = 5 ] || fail "the isolation check did not pass 5 checks for an isolated account"
for want in "token /home/agent/.config/accession/token" "hermes /home/agent/.hermes/.env" \
    "700 /home/agent/.config/accession" "600 /home/agent/.config/accession/token" "600 /home/agent/.hermes/.env" \
    "KEEP=1" "ACCESSION_TOKEN=acc_<redacted>"; do
    grep -qxF "$want" "$WORK/writer.out" || fail "writer: expected the line: $want"
done
[ "$(grep -c '^ACCESSION_TOKEN=' "$WORK/writer.out")" = 1 ] || fail "writer: ACCESSION_TOKEN is not exactly once in .hermes/.env"

log "accession agent remove --yes: the token stops working"
"$DIR/accession" agent remove e2e-agent --yes </dev/null | tee "$WORK/agent-remove.out"
[ ! -e "$ENVF" ] || fail "agent remove left $ENVF"
status="$(auth | curl -s -o /dev/null -w '%{http_code}' -K - "$BASE/api/v1/auth/me")"
[ "$status" = 401 ] || fail "the removed agent's token still answers $status"
echo "ok: the removed agent's token gets 401"
TOKEN=""

log "accession backup"
"$DIR/accession" backup | tee "$WORK/backup.out"
ARCHIVE="$(sed -n 's|^Backup saved: \([^ ]*\).*|\1|p' "$WORK/backup.out")"
[ -n "$ARCHIVE" ] || fail "backup did not say where the archive is"
NAME="$(basename "$ARCHIVE")"
[ -s "$DIR/backups/$NAME" ] || fail "the archive $NAME is not in $DIR/backups"

log "accession update --bundle (same version)"
"$DIR/accession" update --bundle "$BUNDLE" >"$WORK/update.out" 2>&1 || { cat "$WORK/update.out" >&2; fail "update failed"; }
cat "$WORK/update.out"
grep -q "Already on $VERSION" "$WORK/update.out" || fail "update did not say it is already on $VERSION"
grep -q "Accession $VERSION is running" "$WORK/update.out" || fail "update did not report the version"
grep -q "setup#code" "$WORK/update.out" && fail "update printed a setup link for a claimed instance"
[ "$(curl -s "$BASE/api/v1/setup" | tr -d ' \n')" = '{"setup_required":false}' ] \
    || fail "the instance is no longer claimed after update (data lost?)"

log "a second install with the same --name is refused and leaves nothing (the first is untouched)"
WD_BEFORE="$(docker container inspect --format '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' "$E2E_NAME")"
if sh "$BUNDLE/install.sh" --yes --no-tailscale --dir "$WORK/second" --name "$E2E_NAME" \
    --port 18112 --https-port 18113 >"$WORK/second.out" 2>&1 </dev/null; then
    cat "$WORK/second.out" >&2; fail "a second install with the same name was not refused"
fi
cat "$WORK/second.out"
grep -q "container $E2E_NAME (.*Compose project \"$E2E_NAME\"" "$WORK/second.out" || fail "the refusal does not name the other install"
grep -q -- "--name $E2E_NAME-2\$" "$WORK/second.out" || fail "the refusal does not offer a free name"
! grep -q -- "--name $E2E_NAME\$" "$WORK/second.out" || fail "the refusal offers a choice with the name that is taken"
[ ! -e "$WORK/second" ] || fail "the refused install left $WORK/second"
[ "$(docker container inspect --format '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' "$E2E_NAME")" = "$WD_BEFORE" ] \
    || fail "the first install's container was taken over"
[ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/readyz")" = 200 ] || fail "the first install stopped answering"

log "a failed fresh install never removes a catalog volume it did not make"
P0="$E2E_NAME-p0"
docker volume create "${P0}_accession-data" >/dev/null
docker run --rm --user 0 --entrypoint sh -v "${P0}_accession-data:/data" "$REL_IMAGE" \
    -c "mkdir -p /data/db && echo precious >/data/db/marker && chown -R $(id -u):$(id -g) /data" >/dev/null   # an earlier install's, as this user
case "$(docker info --format '{{.OperatingSystem}}' 2>/dev/null)" in
    *"Docker Desktop"*)
        # The volume of an earlier install of that name: refused until the person says to use it.
        if sh "$BUNDLE/install.sh" --yes --no-tailscale --dir "$WORK/p0" --name "$P0" --port 18114 --https-port 18115 \
            >"$WORK/p0a.out" 2>&1 </dev/null; then cat "$WORK/p0a.out" >&2; fail "an existing catalog volume did not stop a fresh install"; fi
        grep -q "a Docker volume named ${P0}_accession-data already exists" "$WORK/p0a.out" || { cat "$WORK/p0a.out" >&2; fail "the refusal does not name the volume"; }
        [ ! -e "$WORK/p0" ] || fail "the refused install left $WORK/p0" ;;
esac
# Fails after `compose up --no-start` made the container: the https port is the first install's.
if sh "$BUNDLE/install.sh" --yes --no-tailscale --dir "$WORK/p0" --name "$P0" --use-existing-data \
    --port 18114 --https-port "$E2E_HTTPS_PORT" >"$WORK/p0b.out" 2>&1 </dev/null; then
    cat "$WORK/p0b.out" >&2; fail "the install on a busy https port did not fail"
fi
cat "$WORK/p0b.out"
grep -q "already in use" "$WORK/p0b.out" || fail "the failure was not the busy port"
[ "$(docker run --rm --user 0 --entrypoint cat -v "${P0}_accession-data:/data" "$REL_IMAGE" /data/db/marker 2>/dev/null)" = precious ] \
    || fail "the failed install removed or emptied the catalog volume it did not make"
docker inspect "$P0" >/dev/null 2>&1 && fail "the failed install left its container"
docker network inspect "${P0}_default" >/dev/null 2>&1 && fail "the failed install left its network"
[ ! -e "$WORK/p0" ] || fail "the failed install left $WORK/p0"
docker volume rm "${P0}_accession-data" >/dev/null

log "accession uninstall --delete-data (typed confirmations)"
printf 'uninstall\n%s\n' "$DIR" >"$WORK/answers"
ACCESSION_TTY="$WORK/answers" "$DIR/accession" uninstall --delete-data </dev/null | tee "$WORK/uninstall.out"
[ ! -e "$DIR" ] || fail "uninstall --delete-data left $DIR"
docker inspect "$E2E_NAME" >/dev/null 2>&1 && fail "the container still exists"
docker volume inspect "${E2E_NAME}_accession-data" >/dev/null 2>&1 && fail "the data volume still exists"

PASSED=1
echo "install e2e: PASS (bundle install, built-in https, claim, status, agent add/list/check/access/remove, offline client bundle, backup, update, same-name second install refused, a failed install keeps a volume it did not make, uninstall)"
