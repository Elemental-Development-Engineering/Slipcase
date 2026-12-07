#!/bin/sh
# Exercise a side-loaded release, setup, rerun, backup, offline restore and doctor on real Docker.
# Set E2E_IMAGE to use an existing local image. E2E_PORT defaults to 18110.
set -eu
umask 077

root=$(CDPATH='' cd "$(dirname "$0")/.." && pwd -P)
port=${E2E_PORT:-18110}
name=${E2E_NAME:-slipcase-e2e-$$}
release_image="${E2E_RELEASE_REPO:-slipcase-e2e}:$name"
base="http://127.0.0.1:$port"

fail() { printf 'Installer E2E: %s\n' "$*" >&2; exit 1; }
command -v docker >/dev/null || fail "Docker is required"
command -v curl >/dev/null || fail "curl is required"
command -v python3 >/dev/null || fail "Python 3 is required"
docker info >/dev/null || fail "cannot reach the Docker daemon"

existing=$(docker ps -aq --filter "label=com.docker.compose.project=$name")
[ -z "$existing" ] || fail "Compose project $name already exists"
existing=$(docker ps -a --filter "name=^/$name$" --format '{{.Names}}')
[ -z "$existing" ] || fail "container $name already exists"
existing=$(docker volume ls --filter "name=^${name}_slipcase-data$" --format '{{.Name}}')
[ -z "$existing" ] || fail "data volume for $name already exists"
if docker image inspect "$release_image" >/dev/null 2>&1; then fail "image $release_image already exists"; fi

work=$(mktemp -d "${TMPDIR:-/tmp}/slipcase-e2e.XXXXXXXX")
work=$(CDPATH='' cd "$work" && pwd -P)
bundle=$work/bundle
dir=$work/instance
dc() { (cd "$dir" && docker compose "$@"); }
admin() { dc exec -T slipcase slipcase-admin "$@"; }
http() { curl -q --noproxy '*' --max-time 5 -fsS "$@"; }
cleanup() {
    rc=$?
    if [ -f "$dir/compose.yaml" ]; then
        if [ "$rc" -ne 0 ]; then
            dc logs --tail 40 slipcase 2>&1 | sed 's/SLIPCASE SETUP CODE:.*/SLIPCASE SETUP CODE: [redacted]/' >&2 || true
        fi
        dc down --volumes >/dev/null 2>&1 || true
    fi
    if docker image inspect "$release_image" >/dev/null 2>&1; then
        # Rootless bind mounts may now be owned by a mapped container UID.
        docker run --rm --user 0 --network none --entrypoint rm \
            -v "$work:/scratch" "$release_image" -rf /scratch/instance >/dev/null 2>&1 || true
        docker image rm "$release_image" >/dev/null 2>&1 || true
    fi
    rm -rf "$work" || true
    exit "$rc"
}
trap cleanup 0
trap 'exit 1' HUP INT TERM

mkdir "$bundle"
if [ -n "${E2E_IMAGE:-}" ]; then
    docker tag "$E2E_IMAGE" "$release_image"
else
    docker build -q --build-arg VERSION=0.0.0-e2e -t "$release_image" "$root"
fi
docker save -o "$bundle/image.tar" "$release_image"
docker image rm "$release_image" >/dev/null
sed "s|^\([[:space:]]*image:[[:space:]]*\)[^[:space:]]*|\1$release_image|" "$root/compose.yaml" >"$bundle/compose.yaml"
(
    cd "$bundle"
    if command -v sha256sum >/dev/null; then
        sha256sum compose.yaml image.tar
    else
        shasum -a 256 compose.yaml image.tar
    fi
) >"$bundle/SHA256SUMS"

install() {
    if ! sh "$root/install.sh" --yes --bundle "$bundle" --dir "$dir" "$@" >"$work/install.out"; then
        fail "bootstrap failed"
    fi
}
printf '%s\n' 'Installing from the bundle and claiming the catalog'
install --name "$name" --port "$port" --local-only
[ "$(dc port slipcase 8080)" = "127.0.0.1:$port" ] || fail "wrong published address"
http "$base/readyz" >/dev/null
code=$(sed -n 's|^Create your account: .*/setup#code=\([0-9A-Z-]*\)$|\1|p' "$work/install.out")
[ -n "$code" ] || fail "no setup link printed"
printf '{"setup_code":"%s","username":"e2e","password":"e2e-test passphrase 12345","display_name":"E2E"}' "$code" |
    http -H "Origin: $base" -H 'Content-Type: application/json' --data-binary @- "$base/api/v1/setup" >/dev/null

printf '%s\n' 'Rerunning the verified bundle and checking the catalog'
cp "$dir/.env" "$work/original.env"
install
cmp "$work/original.env" "$dir/.env"
if grep -q '/setup#code=' "$work/install.out"; then fail "claimed instance printed a setup link"; fi
http "$base/api/v1/setup" | python3 -c 'import json, sys; assert json.load(sys.stdin)["setup_required"] is False'
dc ps
admin doctor

printf '%s\n' 'Backing up, verifying and restoring with the server stopped'
admin backup --json >"$work/backup.json"
archive=$(python3 -c 'import json, sys; m=json.load(sys.stdin); print(m["destination"] + "/" + m["name"])' <"$work/backup.json")
sha=$(python3 -c 'import json, sys; print(json.load(sys.stdin)["sha256"])' <"$work/backup.json")
case "$archive" in /backups/*.zip) ;; *) fail "backup was not written to the host backup mount" ;; esac
dc stop slipcase
dc run --rm -T --no-deps slipcase slipcase-admin restore "$archive" --verify-only --expect-sha256 "$sha"
dc run --rm -T --no-deps slipcase slipcase-admin restore "$archive" --force --expect-sha256 "$sha" --json >"$work/restore.json"
python3 -c '
import json, sys
report = json.load(sys.stdin)
assert report["result"] == "completed" and report["counts_match_manifest"], report
assert report["integrity_check"] == report["foreign_key_check"] == "ok", report
' <"$work/restore.json"
install
http "$base/readyz" >/dev/null
http "$base/api/v1/setup" | python3 -c 'import json, sys; assert json.load(sys.stdin)["setup_required"] is False'
admin doctor
printf '%s\n' 'Bundle install, rerun, backup, restore and doctor passed'
