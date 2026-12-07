#!/bin/sh
# Install the verified Slipcase release with Docker Compose.
slipcase_main() {
    set -eu
    umask 077
    export LC_ALL=C

    die() { printf 'Slipcase: %s\n' "$*" >&2; exit 1; }
    usage() {
        cat <<'USAGE'
Usage: sh install.sh [options]
  --dir PATH     Install directory (default: ~/slipcase)
  --name NAME    Compose project (default: slipcase)
  --port PORT    Published HTTP port (default: 8080)
  --bind ADDR    Bind address (default: 0.0.0.0)
  --local-only   Bind to 127.0.0.1
  --version TAG  GitHub release tag, with or without v (default: latest release)
  --bundle DIR   Use a verified local release bundle instead of GitHub
  --yes          Skip the confirmation prompt
  --help         Show this help
Existing .env settings take precedence on a rerun.
USAGE
    }

    dir='' name='' port=8080 bind=0.0.0.0 version='' bundle='' yes=0
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --help) usage; return ;;
            --yes) yes=1; shift; continue ;;
            --local-only) bind=127.0.0.1; shift; continue ;;
            --dir|--name|--port|--bind|--version|--bundle) ;;
            *) die "unknown option $1 (see --help)" ;;
        esac
        case "${2:-}" in ''|--*) die "$1 needs a value" ;; esac
        case "$1" in
            --dir) dir=$2 ;;
            --name) name=$2 ;;
            --port) port=$2 ;;
            --bind) bind=$2 ;;
            --version) version=$2 ;;
            --bundle) bundle=$2 ;;
        esac
        shift 2
    done
    case "$name" in [-_]*|*[!a-z0-9_-]*) die "invalid project name: $name" ;; esac
    case "$port" in ''|0*|*[!0-9]*|??????*) die "invalid port: $port" ;; esac
    [ "$port" -le 65535 ] || die "invalid port: $port"
    case "$bind" in
        *:*) bind=${bind#\[}; bind=${bind%\]}
             case "$bind" in *[!0-9a-fA-F:.]*) die "invalid IPv6 bind address" ;; esac
             bind="[$bind]" ;;
        ''|*[!0-9.]*) die "use an IPv4 or IPv6 bind address" ;;
    esac
    case "$version" in *[!a-zA-Z0-9._-]*|.*|v) die "invalid release tag: $version" ;; esac
    [ -z "$version" ] || [ -z "$bundle" ] || die "choose either --version or --bundle"
    dir=${dir:-${HOME:?HOME is required}/slipcase}
    case "$dir" in /*) ;; *) dir="$(pwd -P)/$dir" ;; esac
    while [ "${dir%/}" != "$dir" ]; do dir=${dir%/}; done
    case "$dir" in ''|*/.|*/..) die "choose a dedicated install directory" ;; esac

    uid=$(command -p id -u)
    [ "$uid" != 0 ] || die "run as your own Docker-enabled user"
    case "$(uname -s)" in Linux) os=linux ;; Darwin) os=darwin ;; *) die "Linux or macOS is required" ;; esac
    case "$(uname -m)" in
        x86_64|amd64) arch=amd64 ;; aarch64|arm64) arch=arm64 ;; *) die "amd64 or arm64 is required" ;;
    esac
    command -v docker >/dev/null || die "Docker is required"
    endpoint=${DOCKER_HOST:-}
    if [ -z "$endpoint" ] || [ -n "${DOCKER_CONTEXT:-}" ]; then
        endpoint=$(docker context inspect --format '{{.Endpoints.docker.Host}}') || die "cannot inspect the Docker context"
    fi
    case "$endpoint" in unix://*) ;; *) die "select a local Docker daemon" ;; esac
    engine=$(docker info --format '{{.OperatingSystem}} {{.SecurityOptions}}') ||
        die "cannot reach the Docker daemon"
    compose_version=$(docker compose version --short) || die "Docker Compose 2.24+ is required"
    printf '%s\n' "${compose_version#v}" | awk -F. '
        /^[0-9]+\.[0-9]+\.[0-9]+/ && ($1 > 2 || ($1 == 2 && $2 >= 24)) { ok = 1 }
        END { exit !ok }' || die "Docker Compose 2.24+ is required"
    desktop=0 rootless=0 puid=$uid pgid=$(id -g)
    case "$os $engine" in darwin*|*'Docker Desktop'*) desktop=1 ;; esac
    case "$engine" in *name=rootless*) rootless=1 ;; esac
    if [ "$desktop" = 1 ] || [ "$rootless" = 1 ]; then puid=65532 pgid=65532; fi

    for path in "$dir" "$dir/data" "$dir/backups"; do
        [ ! -L "$path" ] || die "expected a real directory at $path"
        [ ! -e "$path" ] || [ -d "$path" ] || die "expected a real directory at $path"
    done
    for path in "$dir/.env" "$dir/compose.yaml" "$dir/compose.override.yaml"; do
        [ ! -L "$path" ] || die "expected a regular file at $path"
        [ ! -e "$path" ] || [ -f "$path" ] || die "expected a regular file at $path"
        [ ! -e "$path" ] || [ -r "$path" ] || die "cannot read $path"
    done
    if [ -d "$dir" ] && [ -z "$(find "$dir" -prune -user "$uid" ! -perm -020 ! -perm -002)" ]; then
        die "the install directory must be yours and writable only by you"
    fi
    if [ -f "$dir/compose.yaml" ]; then
        [ -d "$dir/backups" ] || die "the existing project's backups directory is missing"
        if [ ! -f "$dir/compose.override.yaml" ]; then
            [ "$desktop" = 0 ] || die "configure a Docker Desktop data volume before upgrading (see docs/deployment.md)"
            [ -d "$dir/data" ] || die "the existing project's data directory is missing"
        fi
    fi
    if [ "$yes" = 0 ]; then
        printf 'Install or update Slipcase in %s? [y/N] ' "$dir" >&2
        read -r answer || die "confirmation required (use --yes for unattended installs)"
        case "$answer" in y|Y|yes|YES) ;; *) die "cancelled" ;; esac
    fi

    work=$(mktemp -d "${TMPDIR:-/tmp}/slipcase.XXXXXXXX")
    stage=''
    trap 'rm -rf "$work" ${stage:+"$stage"}' 0
    trap 'exit 1' HUP INT TERM
    sha256() {
        if command -v sha256sum >/dev/null; then sha256sum; else shasum -a 256; fi
    }
    manifest_hash() {
        awk -v file="$1" '{ sub(/^\*?(\.\/)?/, "", $2) } $2 == file { print $1 }' "$work/SHA256SUMS"
    }
    verify() {
        expected=$(manifest_hash "$1")
        actual=$(sha256 <"$work/$1") || die "cannot hash $1 (install sha256sum or shasum)"
        [ "${actual%% *}" = "$expected" ] || die "checksum mismatch for $1"
    }
    fetch() {
        if command -v curl >/dev/null; then
            curl -q -fsSL --proto '=https' --proto-redir '=https' --max-time 60 -o "$2" "$1"
            return
        fi
        command -v wget >/dev/null || die "curl or GNU wget is required to download a release"
        # GNU wget's --https-only applies to recursive links, so check each redirect ourselves.
        url=$1
        for _ in 1 2 3 4 5; do
            if wget --no-config --max-redirect=0 --timeout=30 --tries=1 -S -O "$2" "$url" 2>"$work/headers"; then
                return 0
            fi
            next=$(sed -n 's/^[[:space:]]*[Ll]ocation:[[:space:]]*\([^[:space:]]*\).*$/\1/p' "$work/headers" | tail -n 1)
            case "$next" in
                https://*) url=$next ;;
                //*) return 1 ;;
                /*) host=${url#https://}; url=https://${host%%/*}$next ;;
                *) return 1 ;;
            esac
        done
        return 1
    }
    get_asset() {
        if [ -n "$bundle" ]; then
            if [ ! -f "$bundle/$1" ] || ! cp "$bundle/$1" "$work/$1"; then
                die "cannot read $1 from bundle $bundle"
            fi
        else
            fetch "$asset_url/$1" "$work/$1" || die "could not download $1"
        fi
    }
    image_tar=''
    if [ -n "$bundle" ]; then
        case "$bundle" in /*) ;; *) bundle="$(pwd -P)/$bundle" ;; esac
        image_tar=image.tar.gz
        [ -f "$bundle/$image_tar" ] || image_tar=image.tar
    else
        release=https://github.com/Elemental-Development-Engineering/Slipcase/releases
        asset_url=$release/latest/download
        [ -z "$version" ] || asset_url=$release/download/v${version#v}
    fi
    get_asset SHA256SUMS
    get_asset compose.yaml; verify compose.yaml
    if [ -n "$image_tar" ]; then get_asset "$image_tar"; verify "$image_tar"; fi
    host_cli=slipcase-$os-$arch
    if [ -n "$(manifest_hash "$host_cli")" ]; then
        get_asset "$host_cli"; verify "$host_cli"
        path=$dir/slipcase
        if [ -L "$path" ] || { [ -e "$path" ] && [ ! -f "$path" ]; }; then die "expected a regular file at $path"; fi
    else host_cli=''; fi

    mkdir -p "$dir"
    dir=$(CDPATH='' cd -P "$dir" && pwd -P)
    stage=$(mktemp -d "$dir/.install.XXXXXXXX")
    if [ -n "$host_cli" ]; then install -m 0755 "$work/$host_cli" "$stage/slipcase"; fi
    unset COMPOSE_PROJECT_NAME COMPOSE_ENV_FILES COMPOSE_DISABLE_ENV_FILE
    unset PUID PGID SLIPCASE_BIND SLIPCASE_HTTP_PORT
    if [ -f "$dir/.env" ]; then
        config=$(docker compose --project-directory "$dir" -f "$work/compose.yaml" config)
        project=$(printf '%s\n' "$config" | sed -n 's/^name: //p')
        unset config
        project=${project#\"}; project=${project%\"}
        case "$project" in ''|[-_]*|*[!a-z0-9_-]*) die "could not resolve the existing Compose project name" ;; esac
        [ -z "$name" ] || [ "$name" = "$project" ] || die "--name differs from the existing project ($project)"
        name=$project
    else
        name=${name:-slipcase}
        printf 'COMPOSE_PROJECT_NAME=%s\nPUID=%s\nPGID=%s\nSLIPCASE_BIND=%s\nSLIPCASE_HTTP_PORT=%s\n' \
            "$name" "$puid" "$pgid" "$bind" "$port" >"$stage/.env"
    fi
    projects=$(docker ps -a --filter "label=com.docker.compose.project=$name" \
        --format '{{.Label "com.docker.compose.project.working_dir"}}')
    if printf '%s\n' "$projects" | grep -vFx -e '' -e "$dir" >/dev/null; then
        die "Compose project $name is already used in another directory"
    fi
    pull=missing
    if [ -n "$image_tar" ]; then
        docker load -i "$work/$image_tar" >/dev/null
        pull=never
    fi
    if [ "$desktop" = 1 ] && [ ! -e "$dir/compose.override.yaml" ]; then
        volumes=$(docker volume ls --filter "name=^${name}_slipcase-data$" --format '{{.Name}}')
        [ -z "$volumes" ] || die "a Docker data volume for $name already exists; use another project name"
        cat >"$stage/compose.override.yaml" <<'YAML'
services:
  slipcase:
    user: "65532:65532"
    volumes:
      - slipcase-data:/data
volumes:
  slipcase-data: {}
YAML
        ln "$stage/compose.override.yaml" "$dir/compose.override.yaml"
    fi
    new_mounts=''
    for folder in data backups; do
        [ ! -d "$dir/$folder" ] || continue
        [ "$folder" != data ] || [ ! -f "$dir/compose.yaml" ] || continue
        mode=0700
        [ "$folder" != backups ] || mode=0750
        mkdir -m "$mode" "$dir/$folder"
        new_mounts="$new_mounts $folder"
    done
    [ ! -f "$stage/.env" ] || ln "$stage/.env" "$dir/.env"
    cp "$work/compose.yaml" "$stage/compose.yaml"
    mv -f "$stage/compose.yaml" "$dir/compose.yaml"
    if [ -n "$host_cli" ]; then mv -f "$stage/slipcase" "$dir/slipcase"; fi

    compose() {
        if [ -f "$dir/compose.override.yaml" ]; then set -- -f "$dir/compose.override.yaml" "$@"; fi
        docker compose -p "$name" --project-directory "$dir" -f "$dir/compose.yaml" "$@"
    }
    if [ "$rootless" = 1 ] && [ -f "$stage/.env" ] && [ -n "$new_mounts" ]; then
        image=$(compose config --images)
        for folder in $new_mounts; do
            docker run --rm --network none --pull "$pull" --user 0 --entrypoint chown \
                -v "$dir/$folder:/owned" "$image" 65532:65532 /owned
        done
    fi
    compose up -d --pull "$pull"
    state=$(compose exec -T slipcase python - <<'PY'
import http.client, json, os, signal, ssl, time

signal.alarm(60)
scheme = "https" if os.getenv("TLS_CERT_FILE") and os.getenv("TLS_KEY_FILE") else "http"
address = ("127.0.0.1", int(os.getenv("PORT") or 8080))
conn = (http.client.HTTPSConnection(*address, timeout=2, context=ssl._create_unverified_context())
        if scheme == "https" else http.client.HTTPConnection(*address, timeout=2))
while True:
    try:
        conn.request("GET", "/readyz")
        if conn.getresponse().status == 200:
            break
    except (OSError, http.client.HTTPException):
        pass
    finally:
        conn.close()
    time.sleep(1)
conn.request("GET", "/api/v1/setup")
print(scheme, "pending" if json.load(conn.getresponse())["setup_required"] else "claimed")
PY
    ) || die "Slipcase did not become ready; check docker compose logs slipcase in $dir"
    published=$(compose port slipcase 8080)
    case "$published" in 0.0.0.0:*) published=127.0.0.1:${published##*:} ;; \[::\]:*) published="[::1]:${published##*:}" ;; esac
    url="${state%% *}://$published"
    printf '\nSlipcase is ready at %s\n' "$url"
    if [ "${state#* }" = pending ]; then
        container=$(compose ps -q slipcase)
        started=$(docker inspect --format '{{.State.StartedAt}}' "$container")
        code=$(compose logs --no-color --no-log-prefix --since "$started" slipcase 2>&1 |
            sed -n 's/.*SLIPCASE SETUP CODE: \([0-9A-Z]\{4\}-[0-9A-Z]\{4\}-[0-9A-Z]\{4\}\).*/\1/p' | tail -n 1)
        if [ -n "$code" ]; then printf 'Create your account: %s/setup#code=%s\n' "$url" "$code"
        else printf 'See docker compose logs slipcase for the setup code.\n'; fi
    fi
    printf '\nFrom %s:\n' "$dir"
    if [ -n "$host_cli" ]; then
        printf '  Host CLI installed at %s/slipcase\n' "$dir"
        printf "  ./slipcase %s --dir \"\$(pwd -P)\"\n" \
            status update backup 'restore ARCHIVE.zip --verify-only' doctor 'uninstall --yes'
    fi
    cat <<'NEXT'
  docker compose ps
  docker compose logs slipcase
  docker compose pull && docker compose up -d
  docker compose exec slipcase slipcase-admin backup
  docker compose exec slipcase slipcase-admin doctor
  docker compose exec slipcase slipcase-admin tokens create --help

In Settings → Agents, enable MCP and create a read-only token.
Copy its configuration into your isolated agent runtime and keep the secret there.
https://github.com/Elemental-Development-Engineering/Slipcase/blob/HEAD/docs/agent-guide.md
NEXT
    case "$url" in
        http://127.0.0.1:*) printf '\nHTTPS on your tailnet: tailscale serve --bg %s\n' "$url" ;;
    esac
}
slipcase_main "$@"
