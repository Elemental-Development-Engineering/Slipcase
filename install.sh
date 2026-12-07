#!/bin/sh
# Accession installer, and the `accession` helper it leaves in the install directory.
#
#   curl -fsSL https://github.com/Elemental-Development-Engineering/Accession/releases/latest/download/install.sh | sh
#   sh install.sh --help                 # every option
#   ~/accession/accession help           # after the install: status, update, backup, ...
#
# What it does: checks Docker, creates ~/accession (data/, backups/, .env) as you, without sudo,
# downloads compose.yaml for the release and checks it against the release's SHA256SUMS (or uses
# a side-loaded bundle), picks free ports, starts the app, waits until it is ready, optionally
# publishes it on your tailnet with `tailscale serve`, and prints the address and a setup link.
# Running it again updates the install it made and never touches data/. It acts only on what
# its record (accession.record) lists, and leaves alone any install it did not make.
#
# Plain POSIX sh (dash, busybox, macOS /bin/sh). Needs docker with the compose plugin, and curl
# or wget. The whole script is one function called on the last line, so a truncated download
# runs nothing. It never evaluates downloaded content, never prints a secret or puts one in a
# command's arguments, and only downloads over HTTPS. The one secret it handles, an agent's token
# (`accession agent add`), goes through pipes into mode-0600 files of the agent's account.
# ACCESSION-INSTALLER (marker: this file is the installer and helper)

accession_main() {
set -eu
umask 077
# fd 4: this script's stderr, for messages from signal traps (which can run while the command
# they interrupted has its output sent elsewhere).
exec 4>&2

# ------------------------------------------------------------------------------------ constants
REPO_URL="https://github.com/Elemental-Development-Engineering/Accession"
MIN_COMPOSE_MAJOR=2
MIN_COMPOSE_MINOR=24
MIN_FREE_KB=1048576
READY_TIMEOUT="${ACCESSION_READY_TIMEOUT:-90}"
TTY_IN="${ACCESSION_TTY:-/dev/tty}"
INSTALL_DOCS="$REPO_URL/blob/mvp/docs/deployment.md"
# Commands that can wait for an answer (tailscale serve, when Serve is not enabled) get this long.
SLOW_TIMEOUT="${ACCESSION_SLOW_TIMEOUT:-20}"
TS_APP="${ACCESSION_TAILSCALE_APP:-/Applications/Tailscale.app/Contents/MacOS/Tailscale}"
# Set by cmd_install; read by summary and the exit trap.
NAME=""
OLD_VERSION=""
SAME_VERSION=0
BACKUP_NAME=""
TS_HINT=0
UNDO=0
USE_EXISTING=0
NO_BACKUP=0
STOP_NOTE="nothing was changed."
CMD_NAME=""
# The image's repository: the one place that says which images are Accession's (accession_image).
OFFICIAL_REPO="ghcr.io/elemental-development-engineering/accession"
EXTRA_REPO="${ACCESSION_IMAGE_REPO:-}"
# The install record (what the installer made here: accession_record) and the lock.
RECORD_NAME="accession.record"
LOCK_NAME=".accession.lock"
LOCK_CMD=""
DIR_MADE=0
DIR_REAL=""
CATALOG_VOLUME_NEW=""
ARG_DIR=""
ARG_NAME=""
DESKTOP=0
ROOTLESS=0
OS="$(uname -s 2>/dev/null || echo unknown)"
BUNDLE=""
FETCHED=0

# --------------------------------------------------------------------------------------- output
say() { printf '%s\n' "$*"; }
step() { printf '  - %s\n' "$*"; }
warn() { printf 'Note: %s\n' "$*" >&2; }
# die "what is wrong" "the command that fixes it" ["more about the fix"]
die() {
    # A first install being taken away again (UNDO): its helper goes too, so no hint names it.
    if [ "$UNDO" = 1 ] && [ -n "${HELPER:-}" ]; then
        case "${2:-}|${3:-}" in *"$HELPER"*) set -- "$1" "" "Run this again once that is fixed." ;; esac
    fi
    printf '\nAccession: %s\n' "$1" >&2
    if [ -n "${2:-}" ]; then printf '  To fix it, run:  %s\n' "$2" >&2; fi
    if [ -n "${3:-}" ]; then printf '  %s\n' "$3" >&2; fi
    exit 1
}
# tilde PATH: ~/ for the home directory, also when PATH is the resolved form of it (macOS: /var is
# /private/var; the record keeps resolved directories).
HOME_REAL=""
# shellcheck disable=SC2088  # a literal ~ for display
tilde() {
    [ -n "$HOME_REAL" ] || HOME_REAL="$(cd "${HOME:-/nonexistent}" 2>/dev/null && pwd -P || echo /nonexistent)"
    case "$1" in
        "$HOME"/*) printf '~/%s\n' "${1#"$HOME"/}" ;;
        "$HOME_REAL"/*) printf '~/%s\n' "${1#"$HOME_REAL"/}" ;;
        *) printf '%s\n' "$1" ;;
    esac
}
# qp PATH: PATH for a printed command line: ~/ for the home directory, the rest single-quoted when
# it holds anything a shell would split or expand.
qp() {
    _qp="$(tilde "$1")"
    _qh=""
    # shellcheck disable=SC2088  # a literal ~/ for display
    case "$_qp" in "~/"*) _qh="~/"; _qp="${_qp#"~/"}" ;; esac
    case "$_qp" in *[!A-Za-z0-9/._+,:@%-]*) _qp="'$(printf '%s' "$_qp" | sed "s/'/'\\\\''/g")'" ;; esac
    printf '%s%s\n' "$_qh" "$_qp"
}

# ---------------------------------------------------------------------------------- interaction
INTERACTIVE=0
ASSUME_YES=0
open_tty() {
    if [ "$ASSUME_YES" = 1 ]; then INTERACTIVE=0; return 0; fi
    if (exec 3<"$TTY_IN") 2>/dev/null; then
        exec 3<"$TTY_IN"
        INTERACTIVE=1
    fi
}
# ask "question" default(y|n): returns 0 for yes. Without a terminal, the default.
ask() {
    if [ "$INTERACTIVE" != 1 ]; then [ "$2" = y ]; return; fi
    if [ "$2" = y ]; then printf '%s [Y/n] ' "$1" >&2; else printf '%s [y/N] ' "$1" >&2; fi
    _ans=""
    read -r _ans <&3 || _ans=""
    case "$_ans" in
        [Yy]*) return 0 ;;
        [Nn]*) return 1 ;;
        *) [ "$2" = y ] ;;
    esac
}
# typed "prompt" "expected": the person must type exactly the expected text.
typed() {
    [ "$INTERACTIVE" = 1 ] || return 1
    printf '%s ' "$1" >&2
    _ans=""
    read -r _ans <&3 || _ans=""
    [ "$_ans" = "$2" ]
}

# ------------------------------------------------------------------------------- host detection
detect_platform() {
    OS="$(uname -s 2>/dev/null || echo unknown)"
    case "$OS" in
        Linux | Darwin) ;;
        *) die "this installer supports Linux and macOS; this computer runs $OS." "" \
            "Use the manual compose.yaml install instead: $INSTALL_DOCS" ;;
    esac
    _m="$(uname -m 2>/dev/null || echo unknown)"
    case "$_m" in
        x86_64 | amd64) ARCH=amd64 ;;
        aarch64 | arm64) ARCH=arm64 ;;
        *) die "Accession images exist for amd64 and arm64 only; this computer is $_m." ;;
    esac
}

have() { command -v "$1" >/dev/null 2>&1; }

check_fetcher() {
    if have curl; then FETCH=curl
    elif have wget; then FETCH=wget
    else
        if [ "$OS" = Linux ] && have apt-get; then _fix="sudo apt-get install -y curl"
        elif [ "$OS" = Linux ] && have dnf; then _fix="sudo dnf install -y curl"
        else _fix=""; fi
        die "neither curl nor wget is installed; the installer needs one of them." "$_fix"
    fi
}

check_docker() {
    if ! have docker; then
        if [ "$OS" = Darwin ]; then
            die "Docker is not installed." "brew install --cask docker" \
                "Or download Docker Desktop from https://www.docker.com/products/docker-desktop/, start it once, then run this installer again."
        fi
        die "Docker is not installed." "curl -fsSL https://get.docker.com | sh" \
            "Then run: sudo usermod -aG docker \"\$USER\", log out and back in, and run this installer again."
    fi
    _err="$(docker info --format '{{.ServerVersion}}' 2>&1 >/dev/null)" || {
        case "$_err" in
            *[Pp]ermission\ denied*)
                die "your user is not allowed to use Docker (permission denied on the Docker socket)." \
                    "sudo usermod -aG docker \"\$USER\"" \
                    "Then log out and back in (or run: newgrp docker) and run this installer again. It does not need sudo itself." ;;
        esac
        if [ "$OS" = Darwin ]; then
            die "Docker is installed but not running." "open -a Docker" "Wait for Docker Desktop to finish starting, then run this installer again."
        fi
        die "Docker is installed but not running." "sudo systemctl enable --now docker"
    }
    DOCKER_VERSION="$(docker info --format '{{.ServerVersion}}' 2>/dev/null || echo unknown)"
    DOCKER_OS="$(docker info --format '{{.OperatingSystem}}' 2>/dev/null || echo unknown)"
    DESKTOP=0
    case "$DOCKER_OS" in *"Docker Desktop"* | *OrbStack* | *colima*) DESKTOP=1 ;; esac
    [ "$OS" = Darwin ] && DESKTOP=1
    # Rootless Docker maps the container's root to the user who runs Docker.
    ROOTLESS=0
    case "$(docker info --format '{{.SecurityOptions}}' 2>/dev/null)" in *rootless*) ROOTLESS=1 ;; esac
    if [ "$OS" = Linux ] && have apt-get; then _cfix="sudo apt-get update && sudo apt-get install -y docker-compose-plugin"
    elif [ "$OS" = Linux ] && have dnf; then _cfix="sudo dnf install -y docker-compose-plugin"
    elif [ "$OS" = Darwin ]; then _cfix="brew upgrade --cask docker"
    else _cfix="curl -fsSL https://get.docker.com | sh"; fi
    COMPOSE_VERSION="$(docker compose version --short 2>/dev/null || true)"
    [ -n "$COMPOSE_VERSION" ] || die "the Docker Compose plugin (docker compose) is missing." "$_cfix"
    _v="${COMPOSE_VERSION#v}"
    _maj="${_v%%.*}"
    _rest="${_v#*.}"
    _min="${_rest%%.*}"
    case "$_maj$_min" in *[!0-9]* | "") die "could not read the Docker Compose version ($COMPOSE_VERSION)." "docker compose version" ;; esac
    if [ "$_maj" -lt "$MIN_COMPOSE_MAJOR" ] || { [ "$_maj" -eq "$MIN_COMPOSE_MAJOR" ] && [ "$_min" -lt "$MIN_COMPOSE_MINOR" ]; }; then
        die "Docker Compose $COMPOSE_VERSION is too old; Accession needs $MIN_COMPOSE_MAJOR.$MIN_COMPOSE_MINOR or newer." "$_cfix"
    fi
}

check_disk() {
    _d="$1"
    while [ ! -d "$_d" ]; do _d="$(dirname "$_d")"; done
    _kb="$(df -Pk "$_d" 2>/dev/null | awk 'NR==2 {print $4}')"
    case "$_kb" in "" | *[!0-9]*) return 0 ;; esac
    if [ "$_kb" -lt "$MIN_FREE_KB" ]; then
        die "only $((_kb / 1024)) MB is free on the disk holding $_d; Accession needs at least 1 GB to start." \
            "docker system prune" "Or free space another way, or choose another disk with --dir PATH, and run this again."
    fi
}

# ---------------------------------------------------------------------------------------- HTTP
# http_code URL: prints the status code (000 when nothing answers). Only ever asks this computer's
# own app (127.0.0.1), which may serve https with its own certificate (TLS_CERT_FILE).
http_code() {
    if [ "$FETCH" = curl ]; then
        curl -ks -o /dev/null -w '%{http_code}' --max-time 5 "$1" 2>/dev/null || true
    elif wget -q -O /dev/null -T 5 --no-check-certificate "$1" 2>/dev/null; then echo 200
    else echo 000; fi
}
http_body() {
    if [ "$FETCH" = curl ]; then curl -ksfS --max-time 5 "$1" 2>/dev/null || true
    else wget -q -O - -T 5 --no-check-certificate "$1" 2>/dev/null || true; fi
}
https_answers() {
    if [ "$FETCH" = curl ]; then curl -ksf -o /dev/null --max-time 5 "$1" 2>/dev/null
    else wget -q -O /dev/null -T 5 --no-check-certificate "$1" 2>/dev/null; fi
}
# download URL FILE: HTTPS only, redirects included. curl enforces that itself. wget cannot, so
# when it knows --max-redirect (GNU wget) each redirect is followed here, only to another https
# address; BusyBox wget follows redirects itself (the checksums still decide what is used).
download() {
    case "$1" in https://*) ;; *) die "refusing to download over plain http: $1" ;; esac
    if [ "$FETCH" = curl ]; then
        curl -fsSL --proto '=https' --proto-redir '=https' --tlsv1.2 --retry 3 -o "$2" "$1" 2>/dev/null
        return
    fi
    if ! wget --help 2>&1 | grep -q max-redirect; then
        wget -q -O "$2" "$1" 2>/dev/null
        return
    fi
    _dl="$1"
    _hop=0
    while [ "$_hop" -lt 6 ]; do
        if _hdrs="$(wget -S --max-redirect=0 -T 30 -O "$2" "$_dl" 2>&1)"; then return 0; fi
        _dl="$(printf '%s\n' "$_hdrs" | sed -n 's/^ *[Ll]ocation: *\([^ ]*\).*/\1/p' | tail -n 1 | tr -d '\r')"
        case "$_dl" in https://*) ;; *) rm -f "$2"; return 1 ;; esac
        _hop=$((_hop + 1))
    done
    return 1
}
# latest_tag: the tag of the latest release (vX.Y.Z), from GitHub's redirect to its page. All the
# files then come from that one release, so a release published in the middle of the download
# cannot mix two releases' files.
latest_tag() {
    if [ "$FETCH" = curl ]; then
        _lt="$(curl -fsSIL --proto '=https' --proto-redir '=https' --tlsv1.2 --retry 3 -o /dev/null -w '%{url_effective}' "$REPO_URL/releases/latest" 2>/dev/null)" || return 1
    else
        _lt="$(wget -S -T 30 -O /dev/null "$REPO_URL/releases/latest" 2>&1 | sed -n 's/^ *[Ll]ocation: *\([^ ]*\).*/\1/p' | grep '/releases/tag/' | head -n 1 | tr -d '\r')"
    fi
    _lt="${_lt##*/}"
    case "$_lt" in v[0-9]*) ;; *) return 1 ;; esac
    case "$_lt" in *[!0-9A-Za-z.+-]*) return 1 ;; esac
    printf '%s\n' "$_lt"
}

# ------------------------------------------------------------------------------------ checksums
sha256_of() {
    if have sha256sum; then sha256sum "$1" | awk '{print $1}'
    elif have shasum; then shasum -a 256 "$1" | awk '{print $1}'
    elif have openssl; then openssl dgst -sha256 -r "$1" | awk '{print $1}'
    else die "no sha256 tool found (sha256sum, shasum or openssl) to check the download." ; fi
}
# expected_sum SUMS NAME
expected_sum() {
    awk -v f="$2" '{ n = $2; sub(/^\*/, "", n); if (n == f) { print tolower($1); exit } }' "$1"
}
# verify_file SUMS DIR NAME "what to do": dies on a missing line or a mismatch.
verify_file() {
    _want="$(expected_sum "$1" "$3")"
    [ -n "$_want" ] || die "$3 is not listed in SHA256SUMS, so it cannot be checked." "" "$4"
    [ -f "$2/$3" ] || die "$3 is missing from $(tilde "$2")." "" "$4"
    _got="$(sha256_of "$2/$3" | tr 'A-F' 'a-f')"
    [ "$_got" = "$_want" ] || die "$3 does not match its checksum in SHA256SUMS: the download or bundle is damaged or was changed." "" "$4"
}

# ----------------------------------------------------------------------------------------- .env
env_get() {
    [ -f "$DIR/.env" ] || return 0
    sed -n "s/^[[:space:]]*\(export[[:space:]][[:space:]]*\)\{0,1\}$1=//p" "$DIR/.env" | tail -n 1 | tr -d '\r' \
        | sed -e 's/^"\(.*\)"$/\1/' -e t -e "s/^'\(.*\)'\$/\1/"
}
env_set() { kv_write "$DIR/.env" eset "$1" "$2"; }
env_unset() { [ ! -f "$DIR/.env" ] || kv_write "$DIR/.env" unset "$1"; }
# kv_write FILE MODE KEY [VALUE]: the one writer of .env and the record. One awk run writes the
# new content to FILE.tmp.PID and says how many lines it wrote; only when that file is there,
# holds exactly that many lines (none missing) and, for the record, its format line, does it
# replace FILE (one rename). Otherwise FILE is left as it was and the run stops.
#   set    KEY=VALUE in place of every KEY= line (none when VALUE is empty)   eset: keeps KEY=
#   unset  no KEY= line          del: no line KEY=VALUE        add: KEY=VALUE, unless there
#   op     no op= or op_*= line; then VALUE's lines (op_*=..., those with a value)
kv_write() {
    _kvt="$1.tmp.$$"
    _kvi="$1"
    [ -f "$1" ] || _kvi=/dev/null
    _kvr=0
    [ "$1" = "$DIR/$RECORD_NAME" ] && _kvr=1
    _kvn="$(KV_OUT="$_kvt" KV_VAL="${4:-}" awk -v m="$2" -v k="$3" -v rec="$_kvr" -v fresh="$([ "$_kvi" = /dev/null ] && echo 1)" '
        function out(l) { print l > o; n++ }
        BEGIN { o = ENVIRON["KV_OUT"]; v = ENVIRON["KV_VAL"]; n = 0
            if (m != "op" && v ~ /[\n\r]/) { bad = 1; exit }
            if (rec && fresh) {
                out("# Accession install record: what the installer made in this directory and what it is doing.")
                out("# Written by the installer and the helper; no secrets. Do not edit it.")
                out("format=1")
            } }
        { l = $0; sub(/^[ \t]*(export[ \t]+)?/, "", l) }
        (m == "set" || m == "eset" || m == "unset") && index(l, k "=") == 1 { if (m != "unset" && !done && (v != "" || m == "eset")) out(k "=" v); done = 1; next }
        m == "del" && $0 == k "=" v { next }
        m == "add" && $0 == k "=" v { seen = 1 }
        m == "op" && $0 ~ /^op(_[a-z_]*)?=/ { next }
        { out($0) }
        END {
            if (bad) { print "bad"; exit }
            if ((m == "set" && !done && v != "") || (m == "eset" && !done) || (m == "add" && !seen)) out(k "=" v)
            if (m == "op") { c = split(v, a, "\n"); for (i = 1; i <= c; i++) if (a[i] ~ /^op(_[a-z_]*)?=./) out(a[i]) }
            close(o); print n
        }' "$_kvi" 2>/dev/null)" || _kvn=""
    [ "$_kvn" != bad ] || die "the value for $3 holds a line break, which $(tilde "$1") cannot hold, so it was left as it was and nothing more was changed." "" "Report it: $REPO_URL/issues"
    if [ -n "$_kvn" ] && [ "$_kvn" -gt 0 ] 2>/dev/null && [ -f "$_kvt" ] && [ "$(wc -l <"$_kvt" | tr -d ' ')" = "$_kvn" ] \
        && { [ "$_kvr" = 0 ] || grep -qx 'format=1' "$_kvt"; } && chmod 0600 "$_kvt" 2>/dev/null && mv "$_kvt" "$1" 2>/dev/null; then
        return 0
    fi
    rm -f "$_kvt" 2>/dev/null || true
    die "could not write $(tilde "$1") (a full disk, or permissions?), so it was left as it was and nothing more was changed." "ls -ld $(qp "$DIR")"
}

# ------------------------------------------------------------------------------------- compose
# dc ARGS: `docker compose` for this install and nothing else, whatever the person's shell
# exports. The project (-p, from the install record), every file (-f compose.yaml, and
# compose.override.yaml as Compose itself would add it), the project directory and .env are given
# explicitly, and every COMPOSE_* variable (COMPOSE_FILE, COMPOSE_PROJECT_NAME, COMPOSE_PROFILES,
# COMPOSE_ENV_FILES, ...) is unset for the call. Docker itself is the one this shell's `docker`
# talks to (DOCKER_HOST, DOCKER_CONTEXT): the same for every call of a run, and recorded nowhere.
# dc_with FILE ARGS: the same with FILE in place of compose.yaml (the new release's, before it
# replaces compose.yaml). dc_stdin: dc that keeps stdin (a pipe into the app).
dc_core() {
    _dcf="$1"
    shift
    (
        for _dv in $(env | sed -n 's/^\(COMPOSE_[A-Za-z0-9_]*\)=.*/\1/p'); do unset "$_dv"; done
        cd "$DIR" || exit 1
        if [ -f "$DIR/.env" ]; then set -- --env-file "$DIR/.env" "$@"; fi
        for _do in compose.override.yaml compose.override.yml; do
            if [ -f "$DIR/$_do" ]; then set -- -f "$DIR/$_do" "$@"; break; fi
        done
        exec docker compose -p "$PROJECT" --project-directory "$DIR" -f "$_dcf" "$@"
    )
}
dc() { dc_core "$DIR/compose.yaml" "$@" </dev/null; }
dc_with() { _dwf="$1"; shift; dc_core "$_dwf" "$@" </dev/null; }
dc_stdin() { dc_core "$DIR/compose.yaml" "$@"; }
image_of() { sed -n 's/^[[:space:]]*image:[[:space:]]*\([^[:space:]#]*\).*/\1/p' "$1" | head -n 1; }
# version_of IMAGE: the tag of repo:TAG or repo:TAG@sha256:DIGEST (release assets pin both).
version_of() {
    _vo="${1%%@*}"
    case "${_vo##*/}" in *:*) printf '%s\n' "${_vo##*:}" ;; *) printf '\n' ;; esac
}
# image_repo IMAGE: the repository part (no tag, no digest).
image_repo() {
    _ir="${1%%@*}"
    case "${_ir##*/}" in *:*) _ir="${_ir%:*}" ;; esac
    printf '%s\n' "$_ir"
}
# accession_image IMAGE: the one place that decides what counts as Accession's image: its
# repository is exactly the official one (OFFICIAL_REPO), or the one this install was installed
# with (the record's image_repo: a side-loaded bundle's), or the bundle's being installed now, or
# ACCESSION_IMAGE_REPO (a mirror, or a test build).
BUNDLE_REPO=""
accession_image() {
    _air="$(image_repo "$1")"
    [ -n "$_air" ] || return 1
    [ "$_air" = "$OFFICIAL_REPO" ] && return 0
    [ -n "$EXTRA_REPO" ] && [ "$_air" = "$EXTRA_REPO" ] && return 0
    [ -n "$BUNDLE_REPO" ] && [ "$_air" = "$BUNDLE_REPO" ] && return 0
    _arr="$(ir_get image_repo)"
    [ -n "$_arr" ] && [ "$_air" = "$_arr" ] && return 0
    return 1
}
sanitize_name() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]' | tr -c 'a-z0-9_-' '-' | sed 's/^[-_]*//'; }
# Docker needs at least two characters in a container name.
valid_name() {
    case "$1" in "" | [!a-z0-9]* | *[!a-z0-9_-]*) return 1 ;; esac
    [ "${#1}" -ge 2 ] && [ "${#1}" -le 40 ]
}
installed_version() { version_of "$(image_of "$DIR/compose.yaml" 2>/dev/null || true)"; }
real_dir() { (cd "$1" 2>/dev/null && pwd -P) || printf '%s\n' "$1"; }
# same_dir PATH: PATH is the install directory. Compared as files are (test -ef: the same
# directory however it is spelt; macOS ignores case, and links lead there too), never as strings.
same_dir() { [ "$1" = "$DIR" ] || { [ -d "$1" ] && [ "$1" -ef "$DIR" ]; }; }
# inside PATH BASE: PATH is BASE or lies below it (each parent compared with -ef).
inside() {
    _ip="$1"
    while [ -n "$_ip" ]; do
        [ -d "$_ip" ] && [ "$_ip" -ef "$2" ] && return 0
        case "$_ip" in /) return 1 ;; esac
        _ip="$(dirname "$_ip")"
    done
    return 1
}

# --------------------------------------------------------------------------------- the record
# accession.record lists exactly what the installer made here and what it is doing, one
# KEY=VALUE per line (a key may repeat: file=, dir=, copy=, kept=). Every command that removes,
# overwrites, recreates, stops or changes the owner of something acts only on what the record
# lists, checked again against Docker at that moment. No secret is ever in it.
#   project, image_repo, state (installing|installed|uninstalled), dir_made
#   container_id               the app's container (its labels are checked before each use)
#   catalog                    volume:NAME or bind:data; catalog_made=1 when this install made it,
#                              catalog_adopted=NAME when it took it over (--use-existing-data)
#   image_from                 bundle or registry: where its image came from
#   network, network_made      the Compose network
#   file=, dir=, copy=         files and directories it made; copies of compose.yaml it kept
#   kept=NAME|PATH|KIND|SIZE   archives it asked the app to keep (PATH as the app sees it)
#   link=                      the PATH link to the helper
#   previous_version, previous_copy, previous_backup   the way back from the last update
#   return_version, return_backup                      the way back from the last rollback
#   tailscale, tailscale_url   the tailnet address it set up
#   op, op_step, op_since, ... an update or rollback under way (the "operation in progress")
ir_get() { [ -f "$DIR/$RECORD_NAME" ] || return 0; sed -n "s/^$1=//p" "$DIR/$RECORD_NAME" | tail -n 1; }
ir_all() { [ -f "$DIR/$RECORD_NAME" ] || return 0; sed -n "s/^$1=//p" "$DIR/$RECORD_NAME"; }
ir_has() { ir_all "$1" | grep -qxF -- "$2"; }
ir_set() { kv_write "$DIR/$RECORD_NAME" set "$1" "$2"; }
ir_add() { kv_write "$DIR/$RECORD_NAME" add "$1" "$2"; }
ir_del() { [ ! -f "$DIR/$RECORD_NAME" ] || kv_write "$DIR/$RECORD_NAME" del "$1" "$2"; }
op_write() { kv_write "$DIR/$RECORD_NAME" op op "$1"; }
have_record() { [ -f "$DIR/$RECORD_NAME" ]; }
# The Compose project, which compose.yaml also gives the container: the record's, else the name
# chosen for this install.
PROJECT=""
catalog_volume() {
    _cv="$(ir_get catalog)"
    case "$_cv" in volume:*) printf '%s\n' "${_cv#volume:}" ;; esac
    return 0
}
data_place() {
    _dv="$(catalog_volume)"
    if [ -n "$_dv" ]; then printf 'the Docker volume %s\n' "$_dv"; else printf '%s/data\n' "$(tilde "$DIR")"; fi
}

# ------------------------------------------------------------------ which Docker, which place
# The record names the Docker engine the install was made with (engine=, `docker info`'s ID) and
# its directory (home=). A command that changes the install compares both first: another engine
# (Docker pointed elsewhere: DOCKER_HOST, DOCKER_CONTEXT, another context; Docker reinstalled or
# reset; or a second server on the same catalog) or another directory (the install was moved or
# copied) stops it, with what to do. A reading command says so in a note.
ENGINE_ID=""
engine_id() {
    ENGINE_ID="$(docker info -f '{{.ID}}' 2>/dev/null </dev/null)" || ENGINE_ID=""
    case "$ENGINE_ID" in "" | *[!A-Za-z0-9:_.-]*) ENGINE_ID=""; return 1 ;; esac
    return 0
}
check_engine() {
    engine_id || die "Docker did not answer (docker info), so nothing was changed." "docker info"
    _re="$(ir_get engine)"
    [ "$_re" = "$ENGINE_ID" ] && return 0
    die "this install was made with another Docker engine than the one docker talks to now (recorded: ${_re:-none}; now: $ENGINE_ID), so nothing was changed." \
        "docker context ls" \
        "Docker may point elsewhere (DOCKER_HOST, DOCKER_CONTEXT, another context): point it back. Or Docker was reinstalled or reset, or a second server uses this catalog (never run two). Only if this engine is where Accession runs from now on: $HELPER accept-engine"
}
engine_note() {
    _re="$(ir_get engine)"
    if ! engine_id; then say "  Note:                Docker did not answer (docker info)"
    elif [ -n "$_re" ] && [ "$_re" != "$ENGINE_ID" ]; then
        say "  Note:                docker talks to another Docker engine ($ENGINE_ID) than this install was made with ($_re): commands that change it stop; see: $HELPER doctor"
    fi
    return 0
}
cmd_accept_engine() {
    engine_id || die "Docker did not answer (docker info), so nothing was changed." "docker info"
    _re="$(ir_get engine)"
    if [ "$_re" = "$ENGINE_ID" ]; then say "This install already uses this Docker engine ($ENGINE_ID)."; return 0; fi
    check_home read
    [ -z "$COPY_OF" ] || check_home write   # a copy: refused, with what to do
    open_tty
    [ "$INTERACTIVE" = 1 ] || die "accept-engine needs a terminal to confirm." "$HELPER accept-engine"
    say "This install was made with the Docker engine ${_re:-?}; docker now talks to $ENGINE_ID."
    say "Accept it only if this engine is where Accession runs from now on (never two servers on one catalog)."
    typed "Type accept to continue:" accept || die "nothing was changed (the confirmation did not match)." "$HELPER accept-engine"
    check_home write
    ir_set engine "$ENGINE_ID"
    say "Recorded: this install uses the Docker engine $ENGINE_ID."
}
# check_home write|read: the directory the helper runs in is the one the record names (home=).
# Elsewhere, and that one still holds this install's record: a copy (refused). Elsewhere, and it
# does not: the install was moved; while its container (made from the old place) is there, a
# command that changes it stops and says how to carry on here or move it back; once Docker says
# it is gone, the new place is recorded. A reading command only sets MOVED_FROM or COPY_OF.
MOVED_FROM=""
COPY_OF=""
MOVED_OLD=""
check_home() {
    MOVED_FROM=""
    MOVED_OLD=""
    COPY_OF=""
    _rh="$(ir_get home)"
    if [ -z "$_rh" ]; then
        [ "$1" = read ] || ir_set home "$DIR_REAL"
        return 0
    fi
    if [ -d "$_rh" ] && [ "$_rh" -ef "$DIR" ]; then return 0; fi
    if [ -f "$_rh/$RECORD_NAME" ] && [ "$(sed -n 's/^project=//p' "$_rh/$RECORD_NAME" | tail -n 1)" = "$PROJECT" ]; then
        COPY_OF="$_rh"
        [ "$1" = read ] && return 0
        die "$(tilde "$DIR") is a copy of the install in $(tilde "$_rh"), which is still there, so nothing was changed: two installs must not share one name or one catalog." "" \
            "For a second install, make a fresh one ($FRESH_CMD --dir NEW_DIR --name NEW_NAME) and restore a backup into it (its helper: restore NAME). Then delete this copy."
    fi
    MOVED_FROM="$_rh"
    MOVED_OLD=""
    if ! _hi="$(inventory)"; then
        [ "$1" = read ] && return 0
        die "could not list Docker's containers, so nothing was changed." "docker ps -a"
    fi
    _old="$(printf '%s\n' "$_hi" | awk -F'|' -v p="$PROJECT" -v c="$(ir_get container_id)" -v d="$_rh" \
        '$1 != "" && $3 == p && ($1 == c || $4 == d) { print $2 "|" $6 }' | head -n 1)"
    MOVED_OLD="$_old"
    [ "$1" = read ] && return 0
    if [ -z "$_old" ]; then
        ir_set home "$DIR_REAL"
        MOVED_FROM=""
        step "This install was moved here from $(tilde "$_rh"): its new place is recorded"
        return 0
    fi
    {
        printf '\nAccession: this install was moved here from %s, and its container %s (%s) was made there, so nothing was changed.\n' "$(tilde "$_rh")" "${_old%|*}" "${_old#*|}"
        printf '  To carry on here, remove that container (the catalog is not in it), then start from here:\n'
        printf '    docker rm -f %s && %s start\n' "${_old%|*}" "$(tilde "$DIR")/accession"
        printf '  Or move the install back:\n'
        printf '    mv %s %s\n' "$(qp "$DIR")" "$(qp "$_rh")"
    } >&2
    exit 1
}
place_note() {
    [ -z "$MOVED_FROM" ] || say "  Note:                this install was moved here from $(tilde "$MOVED_FROM"); the next command that changes it says what to do"
    [ -z "$COPY_OF" ] || say "  Note:                this is a copy of the install in $(tilde "$COPY_OF"): commands that change it stop here"
    return 0
}

# ------------------------------------------------------------------------- Docker's own facts
# dq KIND ARGS: one question to Docker (docker ARGS), asked up to three times. 0: it answered
# (DQ_OUT); 1: it said there is no such KIND (volume, network, image, container: its own words);
# 2: no answer, or anything else. Silence is never taken for "not there".
DQ_OUT=""
dq() {
    _dqk="$1"
    shift
    _dqe="$(mktemp "${TMPDIR:-/tmp}/accession-dq.XXXXXX" 2>/dev/null)" || _dqe=""
    _dqn=0
    _dqr=2
    while [ "$_dqn" -lt 3 ]; do
        if DQ_OUT="$(docker "$@" 2>"${_dqe:-/dev/null}" </dev/null)"; then _dqr=0; break; fi
        DQ_OUT=""
        case "$_dqk:$(cat "${_dqe:-/dev/null}" 2>/dev/null)" in
            volume:*[Nn]"o such volume"* | network:*"network "*" not found"* | network:*[Nn]"o such network"* \
                | image:*[Nn]"o such image"* | container:*[Nn]"o such object"* | container:*[Nn]"o such container"*)
                _dqr=1
                break ;;
        esac
        _dqn=$((_dqn + 1))
    done
    [ -z "$_dqe" ] || rm -f "$_dqe"
    return "$_dqr"
}
# epoch_of TIME: Docker's time (2026-01-02T03:04:05.123Z, ...+01:00, or 2026-01-02 03:04:05 +0000
# UTC) in seconds since 1970; status 1 when it is none of these.
epoch_of() {
    printf '%s\n' "$1" | awk '
        function days(y, m, d) { if (m <= 2) { y--; m += 12 } return 365 * y + int(y / 4) - int(y / 100) + int(y / 400) + int((153 * (m - 3) + 2) / 5) + d - 719469 }
        NR == 1 && /^[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9][T ][0-9][0-9]:[0-9][0-9]:[0-9][0-9]/ {
            t = days(substr($0, 1, 4) + 0, substr($0, 6, 2) + 0, substr($0, 9, 2) + 0) * 86400 + substr($0, 12, 2) * 3600 + substr($0, 15, 2) * 60 + substr($0, 18, 2)
            r = substr($0, 20); sub(/^\.[0-9]*/, "", r); sub(/^ /, "", r)
            if (r ~ /^[+-][0-9][0-9]:?[0-9][0-9]/) { sub(/:/, "", r); o = substr(r, 2, 2) * 3600 + substr(r, 4, 2) * 60; t += (substr(r, 1, 1) == "+") ? -o : o }
            else if (r !~ /^(Z|UTC|$)/) exit 1
            printf "%d\n", t; ok = 1 }
        END { exit !ok }'
}
# docker_now: Docker's own clock, in seconds (the start of a run, to tell what it made).
docker_now() {
    dq info info -f '{{.SystemTime}}' || return 1
    epoch_of "$DQ_OUT"
}
# inventory: every container, one line each:
#   id|name|project|working_dir|image|status|mounts|oneoff
# (Compose's labels; mounts "type:volume-name:source;" each; oneoff True for a `compose run`
# container.) Only a volume mount has a Name: Docker 29 fails the whole template on .Name of a
# bind mount. No answer at all (while there are containers) counts as Docker not answering.
INV_FMT='{{.Id}}|{{.Name}}|{{index .Config.Labels "com.docker.compose.project"}}|{{index .Config.Labels "com.docker.compose.project.working_dir"}}|{{.Config.Image}}|{{.State.Status}}|{{range .Mounts}}{{.Type}}:{{if eq .Type "volume"}}{{.Name}}{{end}}:{{.Source}};{{end}}|{{index .Config.Labels "com.docker.compose.oneoff"}}'
inventory() {
    _ids="$(docker ps -aq --no-trunc 2>/dev/null </dev/null)" || return 1
    [ -n "$_ids" ] || return 0
    # shellcheck disable=SC2086  # one id per word
    _ivo="$(docker inspect -f "$INV_FMT" $_ids 2>/dev/null </dev/null)" || [ -n "$_ivo" ] || return 1
    printf '%s\n' "$_ivo" | sed 's/<no value>//g; s/^\([^|]*\)|\//\1|/'
}
# own_ok ID: the container ID exists and is this install's: of its Compose project, made from
# this directory, with Accession's image.
own_ok() {
    [ -n "$1" ] || return 1
    _oi="$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}|{{index .Config.Labels "com.docker.compose.project.working_dir"}}|{{.Config.Image}}' "$1" 2>/dev/null </dev/null | sed 's/<no value>//g')" || return 1
    _op="${_oi%%|*}"
    _ow="${_oi#*|}"
    _ow="${_ow%|*}"
    [ "$_op" = "$PROJECT" ] && [ -n "$_ow" ] && same_dir "$_ow" && accession_image "${_oi##*|}"
}
# own_id: the recorded container, when it still is this install's (else empty).
own_id() {
    _oc="$(ir_get container_id)"
    if own_ok "$_oc"; then printf '%s\n' "$_oc"
    elif [ -n "$REREC_ID" ] && own_ok "$REREC_ID"; then printf '%s\n' "$REREC_ID"; fi
}
# rerecord: the recorded container is gone, and exactly one container is there that Compose made
# for this install (its project and name, from this directory, Accession's image): someone ran
# `docker compose up` here by hand. A command that changes the install records that one (said in
# one line); a reading command only uses it (REREC_ID), and writes nothing.
REREC_ID=""
rerecord() {
    have_record || return 0
    [ -z "$(own_id)" ] || return 0
    _rri="$(inventory)" || return 0
    _rrc="$(printf '%s\n' "$_rri" | while IFS='|' read -r _i _n _p _w _im _s _m _t; do
        [ -n "$_i" ] && [ "$_t" != True ] && [ "$_n" = "$PROJECT" ] && [ "$_p" = "$PROJECT" ] && [ -n "$_w" ] && same_dir "$_w" && accession_image "$_im" && printf '%s\n' "$_i"
    done || true)"
    [ -n "$_rrc" ] && [ "$(printf '%s\n' "$_rrc" | wc -l | tr -d ' ')" = 1 ] || return 0
    if [ -z "$LOCK" ]; then REREC_ID="$_rrc"; return 0; fi
    ir_set container_id "$_rrc"
    step "Recorded Accession's container again: it was made anew since (by docker compose, by hand)"
}
# container_state: the app's container's state (running, exited, ...), missing when Docker says
# there is none of this install's, unknown when Docker does not answer.
container_state() {
    _cs="$(own_id)"
    if [ -z "$_cs" ]; then
        # own_ok takes silence for "not this install's": ask again about the recorded one.
        _csr="$(ir_get container_id)"
        _csq=0
        [ -z "$_csr" ] || dq container inspect -f '{{.Id}}' "$_csr" || _csq=$?
        [ "$_csq" != 2 ] || { echo unknown; return 0; }
        _csq=0
        dq container ps -aq --no-trunc || _csq=$?
        [ "$_csq" = 0 ] && echo missing || echo unknown
        return 0
    fi
    _csq=0
    dq container inspect -f '{{.State.Status}}' "$_cs" || _csq=$?
    case "$_csq" in 0) printf '%s\n' "$DQ_OUT" ;; 1) echo missing ;; *) echo unknown ;; esac
}
# record_container: after `docker compose up` (which makes the container again when its settings
# changed), the app's container as Compose made it: of this project, from this directory.
record_container() {
    _rc=""
    for _rci in $(dc ps -aq --no-trunc accession 2>/dev/null); do
        if own_ok "$_rci"; then _rc="$_rci"; break; fi
    done
    [ -n "$_rc" ] && ir_set container_id "$_rc"
    return 0
}

# others_using: Docker's answer to "is anything else using this install?". Sets OTHERS to the
# containers (inventory lines) that are not this install's own container nor one of its own
# one-off containers (`compose run`: a backup or a restore of this install, made from this
# directory, of its project, with Accession's image), and that (a) were made by Compose from
# this directory, (b) mount this directory, its data/, or the catalog volume, (c) hold the
# container name, or (d) belong to the Compose project. ADMIN_RUNNING: such a one-off container
# that is still running (killed helpers leave theirs running to the end). Docker that cannot be
# asked counts as a conflict (nothing is changed).
OTHERS=""
ADMIN_RUNNING=""
others_using() {
    OTHERS=""
    ADMIN_RUNNING=""
    DIR_REAL="$(real_dir "$DIR")"
    _inv="$(inventory)" || die "could not list Docker's containers, so nothing was changed." "docker ps -a"
    rerecord
    _mine="$(own_id)"
    # own_ok takes silence for "not this install's": never count this install's own container
    # as another's because Docker did not answer about it.
    [ -n "$_mine" ] || [ -z "$(ir_get container_id)" ] || [ "$(container_state)" != unknown ] \
        || die "Docker did not answer about Accession's container (docker inspect), so nothing was changed." "docker inspect $(ir_get container_id)"
    _vol="$(catalog_volume)"
    [ -n "$_vol" ] || _vol="${CATALOG_VOLUME_NEW:-}"
    OTHERS="$(printf '%s\n' "$_inv" | others_scan)"
    ADMIN_RUNNING="$(printf '%s\n' "$OTHERS" | sed -n 's/^ADMIN|//p' | head -n 1)"
    LEFTOVERS="$(printf '%s\n' "$OTHERS" | sed -n 's/^LEFTOVER|//p')"
    OTHERS="$(printf '%s\n' "$OTHERS" | grep -v '^ADMIN|' | grep -v '^LEFTOVER|' || true)"
    return 0
}
# compose_leftover ID NAME: the container is what `docker compose up` leaves when it is cut off
# while it makes the app's container anew: Compose makes the new one first, named after the first
# 12 characters of the old one's ID (<12 hex digits>_NAME), and renames it only after the old one
# is removed. Proven by that name (the recorded container's ID: so only an install with a record
# has one), its labels (this project, this directory, the accession service, not a one-off),
# Accession's image, and that it never ran (Docker's state "created", asked again just before).
# It holds nothing (the catalog is in its volume or data/); left there, the next `compose up`
# removes the running container and leaves this one unstarted, under that name.
LEFTOVERS=""
compose_leftover() {
    _clr="$(ir_get container_id)"
    [ -n "$_clr" ] && [ "$2" = "$(printf '%.12s' "$_clr")_$PROJECT" ] || return 1
    _clo="$(docker inspect -f '{{.State.Status}}|{{index .Config.Labels "com.docker.compose.service"}}' "$1" 2>/dev/null </dev/null)" || return 1
    [ "$_clo" = "created|accession" ]
}
# others_scan: the inventory lines on stdin that others_using counts (a function: a case inside
# $(...) trips some shells); this install's running one-off container as ADMIN|NAME.
others_scan() {
    while IFS='|' read -r _i _n _p _w _im _s _m _t; do
        [ -n "$_i" ] || continue
        [ -n "$_mine" ] && [ "$_i" = "$_mine" ] && continue
        if [ "$_t" = True ] && [ "$_p" = "$PROJECT" ] && [ -n "$_w" ] && same_dir "$_w" && accession_image "$_im"; then
            case "$_s" in running | restarting | paused) printf 'ADMIN|%s\n' "$_n" ;; esac
            continue
        fi
        if [ "$_t" != True ] && [ "$_s" = created ] && [ "$_p" = "$PROJECT" ] && [ -n "$_w" ] && same_dir "$_w" \
            && accession_image "$_im" && compose_leftover "$_i" "$_n"; then
            printf 'LEFTOVER|%s|%s\n' "$_i" "$_n"
            continue
        fi
        if [ "$_n" = "$PROJECT" ] || [ "$_p" = "$PROJECT" ] || { [ -n "$_w" ] && same_dir "$_w"; } || mounts_install "$_m"; then
            printf '%s|%s|%s|%s|%s|%s\n' "$_i" "$_n" "$_p" "$_w" "$_im" "$_s"
        fi
    done
}
# mounts_install MOUNTS: one of the mounts ("type:volume:source;" each) is the catalog volume,
# this directory, or its data/ (or anything in it).
mounts_install() {
    _rest="$1"
    while [ -n "$_rest" ]; do
        _e="${_rest%%;*}"
        _rest="${_rest#*;}"
        [ "$_e" = "$_rest" ] && _rest=""
        _mt="${_e%%:*}"
        _mr="${_e#*:}"
        _mn="${_mr%%:*}"
        _ms="${_mr#*:}"
        if [ "$_mt" = volume ] && [ -n "$_vol" ] && [ "$_mn" = "$_vol" ]; then return 0; fi
        if [ "$_mt" = bind ] && [ -n "$_ms" ]; then
            { [ -d "$_ms" ] && [ "$_ms" -ef "$DIR" ]; } && return 0
            [ -d "$DIR/data" ] && inside "$_ms" "$DIR/data" && return 0
        fi
    done
    return 1
}
# others_lines: OTHERS in words, one line each.
others_lines() {
    printf '%s\n' "$OTHERS" | while IFS='|' read -r _i _n _p _w _im _s; do
        [ -n "$_i" ] || continue
        if [ -n "$_p" ] && [ -n "$_w" ]; then
            printf '    container %s (%s, %s), Compose project "%s", made from %s\n' "$_n" "${_im:-no image}" "${_s:-unknown}" "$_p" "$_w"
        else
            printf '    container %s (%s, %s), not made by Docker Compose\n' "$_n" "${_im:-no image}" "${_s:-unknown}"
        fi
    done
}
# rm_lines: the exact commands that remove those containers, should the person choose to.
rm_lines() {
    printf '%s\n' "$OTHERS" | while IFS='|' read -r _i _n _p _w _im _s; do
        [ -n "$_i" ] || continue
        case "$_s" in running | restarting | paused) printf '      docker rm -f %s\n' "$_n" ;; *) printf '      docker rm %s\n' "$_n" ;; esac
    done
}
# name_free NAME: no container holds NAME as its name or its Compose project, and no catalog
# volume NAME_accession-data exists (the check a new install named NAME would make).
name_free() {
    _nf="$(inventory)" || return 1
    printf '%s\n' "$_nf" | awk -F'|' -v n="$1" '$2 == n || $3 == n { f = 1 } END { exit f }' || return 1
    _nfq=0
    dq volume volume inspect "$1_accession-data" >/dev/null || _nfq=$?
    [ "$_nfq" = 1 ]
}
free_name() {
    _fn=2
    while [ "$_fn" -le 9 ]; do
        if name_free "$1-$_fn"; then printf '%s-%s\n' "$1" "$_fn"; return 0; fi
        _fn=$((_fn + 1))
    done
    return 1
}
# dir_free PATH: missing or empty, and no container was made from it or mounts it.
dir_free() {
    if [ -e "$1" ] || [ -h "$1" ]; then [ -d "$1" ] && [ -z "$(ls -A "$1" 2>/dev/null)" ] || return 1; fi
    _df="$(inventory)" || return 1
    ! printf '%s\n' "$_df" | awk -F'|' -v d="$1" '$4 == d || index($7, ":" d ";") || index($7, ":" d "/") { f = 1 } END { exit !f }'
}
free_dir() {
    _fd=2
    while [ "$_fd" -le 9 ]; do
        if dir_free "$1-$_fd"; then printf '%s-%s\n' "$1" "$_fd"; return 0; fi
        _fd=$((_fd + 1))
    done
    return 1
}
# refuse_others WHAT: stops when anything else uses this install (others_using), with what it is
# and the exact commands; nothing it lists is replaced, removed or recreated, and every choice it
# offers passes the same check.
refuse_others() {
    others_using
    if [ -n "$LEFTOVERS" ]; then
        # Every caller holds the lock. Never forced: one that started meanwhile stays, and stops this.
        printf '%s\n' "$LEFTOVERS" | while IFS='|' read -r _li _ln; do
            [ -n "$_li" ] || continue
            docker rm "$_li" >/dev/null 2>&1 </dev/null || die "could not remove $_ln (a container docker compose made for this install and never started: it may have started meanwhile), so nothing was changed." "docker ps -a"
            step "Removed $_ln: a container docker compose made for this install and never started (an interrupted start or update left it)"
        done || exit 1
    fi
    if [ -n "$ADMIN_RUNNING" ]; then
        { printf '\nAccession: this install'"'"'s admin command (a one-off container, %s) is still running, so %s changed nothing: wait for it to finish, then run this again.\n' "$ADMIN_RUNNING" "$1"
          [ -z "$(ir_get op)" ] || op_text; } >&2
        exit 1
    fi
    [ -n "$OTHERS" ] || return 0
    _by_dir=0
    printf '%s\n' "$OTHERS" | while IFS='|' read -r _i _n _p _w _im _s; do if [ -n "$_w" ] && same_dir "$_w"; then exit 3; fi; done || _by_dir=1
    {
        if [ "$AS_HELPER" = 1 ] || have_record; then
            printf '\nAccession: other containers use this install (its name, its directory or its catalog), so %s changed nothing:\n' "$1"
        else
            printf '\nAccession: other containers already use this name, this directory or its catalog, so the installer changed nothing:\n'
        fi
        others_lines
        _ch=""
        if [ "$AS_HELPER" = 0 ] && ! have_record; then
            if [ "$_by_dir" = 0 ] && _fnn="$(free_name "$PROJECT")"; then
                _ch="$(printf '    install with another name:      %s%s --name %s' "$RERUN" "${ARG_DIR:+ --dir $(qp "$DIR")}" "$_fnn")"
            fi
            # Another directory, with the name it would have there (--name, else the directory's
            # own): offered only when that name is free too.
            if _fdd="$(free_dir "$DIR")" && name_free "${ARG_NAME:-$(sanitize_name "$(basename "$_fdd")")}"; then
                _ch="${_ch:+$_ch
}$(printf '    install into another directory: %s --dir %s%s' "$RERUN" "$(qp "$_fdd")" "${ARG_NAME:+ --name $ARG_NAME}")"
            fi
        fi
        if [ -n "$_ch" ]; then
            printf '  They are left alone. Choose one:\n%s\n' "$_ch"
            printf '    or, if you no longer need them, remove them yourself, then run this again:\n'
        else
            printf '  They are left alone. If you no longer need them, remove them yourself, then run this again:\n'
        fi
        rm_lines
    } >&2
    exit 1
}

# ------------------------------------------------------------------------------- traps, lock
SRC=""
cleanup() {
    if [ "$UNDO" = 1 ]; then undo_fresh; fi
    if [ -n "$SRC" ] && [ -d "$SRC" ]; then rm -rf "$SRC"; fi
    release_lock
    if [ "$DIR_MADE" = 1 ] && ! have_record; then rmdir "$DIR" 2>/dev/null || true; fi
}
# Ctrl-C, a closed terminal or a closed pipe: the temp dir goes (EXIT), and the person hears
# what state the install is in. The exit status is the shell's for that signal (INT 130, TERM 143).
interrupted() {
    trap - INT TERM HUP PIPE
    printf '\nStopped: %s\n' "$STOP_NOTE" >&4 || true
    exit "$(signal_status "$1")"
}
signal_status() { case "$1" in HUP) echo 129 ;; TERM) echo 143 ;; PIPE) echo 141 ;; *) echo 130 ;; esac; }
set_traps() {
    trap cleanup EXIT
    trap 'interrupted INT' INT
    trap 'interrupted TERM' TERM
    trap 'interrupted HUP' HUP
    trap 'interrupted PIPE' PIPE
}

# proc_start PID: what tells this process from a later one with the same pid: its start time
# (Linux: /proc/PID/stat field 22, with the boot id; elsewhere `ps -o lstart`). Empty with
# status 1: no such process. Status 2: this computer cannot tell.
proc_start() {
    case "$1" in "" | *[!0-9]*) return 1 ;; esac
    if [ -d /proc/self ]; then
        [ -r "/proc/$1/stat" ] || return 1
        _pst="$(sed 's/^.*) //' "/proc/$1/stat" 2>/dev/null | cut -d' ' -f20)"
        [ -n "$_pst" ] || return 1
        printf '%s@%s\n' "$_pst" "$(cat /proc/sys/kernel/random/boot_id 2>/dev/null || true)"
        return 0
    fi
    have ps || return 2
    _pst="$(LC_ALL=C ps -o lstart= -p "$1" 2>/dev/null | sed 's/  */ /g; s/^ //; s/ $//')" || true
    [ -n "$_pst" ] || return 1
    printf '%s\n' "$_pst"
}
# take_lock: one installer or helper command at a time changes an install. The lock is a
# directory (mkdir is atomic) holding who has it: pid, start time, command, since when. A lock
# whose process is gone, or whose pid now belongs to another process (its start time differs),
# is stale and is taken over, by one run at a time (.accession.lock.takeover, also a mkdir). When
# this computer cannot tell, it stops and prints the command that clears the lock.
LOCK=""
take_lock() {
    _lk="$DIR/$LOCK_NAME"
    if [ ! -d "$DIR" ]; then
        mkdir -p "$DIR" 2>/dev/null || return 0   # check_target says why
        DIR_MADE=1
    fi
    if [ ! -w "$DIR" ]; then
        die "$(tilde "$DIR") is read-only for $(id -un 2>/dev/null || echo you) (a read-only disk, or another user's directory), so nothing was changed." "ls -ld $(qp "$DIR")"
    fi
    _clear="rm -rf $(qp "$_lk")"
    _tries=0
    while ! mkdir "$_lk" 2>/dev/null; do
        [ -d "$_lk" ] || die "could not create the lock $(tilde "$_lk"), so nothing was changed." "ls -ld $(qp "$DIR")"
        _lp="$(sed -n 's/^pid=//p' "$_lk/owner" 2>/dev/null | head -n 1)"
        case "$_lp" in *[!0-9]*) _lp="" ;; esac
        _ls="$(sed -n 's/^start=//p' "$_lk/owner" 2>/dev/null | head -n 1)"
        _lc="$(sed -n 's/^command=//p' "$_lk/owner" 2>/dev/null | head -n 1)"
        _lw="$(sed -n 's/^since=//p' "$_lk/owner" 2>/dev/null | head -n 1)"
        if [ -z "$_lp" ]; then
            # Just made, the owner not written yet: a moment. Still none: never taken over (the
            # run that made it may be alive and slow); the person decides.
            if [ "$_tries" -lt 5 ]; then _tries=$((_tries + 1)); sleep 1; continue; fi
            die "the lock $(tilde "$_lk") names no owner (a run that is just starting, or one killed as it began), so nothing was changed." \
                "$_clear" "(Only if no installer or helper command is running for this install.) Then run this again."
        else
            _now=""
            _pr=0
            _now="$(proc_start "$_lp")" || _pr=$?
            if [ "$_pr" = 2 ]; then
                die "the lock $(tilde "$_lk") says pid $_lp (${_lc:-a command}, since ${_lw:-?}) is working on this install, and this computer cannot tell whether that process still runs; nothing was changed." \
                    "$_clear" "(Only if no installer or helper command is running for this install.) Then run this again."
            fi
            if [ "$_pr" = 0 ] && { [ -z "$_ls" ] || [ "$_ls" = "$_now" ]; }; then
                die "another installer or helper command (pid $_lp: ${_lc:-?}, since ${_lw:-?}) is working on this install, so this one changed nothing." \
                    "" "Wait for it to finish. If you are sure it is not running (it was killed, or the computer restarted), clear the lock with: $_clear"
            fi
        fi
        # Stale: taken over by one run at a time, and only while it still is the same stale lock.
        if mkdir "$_lk.takeover" 2>/dev/null; then
            if [ "$(sed -n 's/^pid=//p' "$_lk/owner" 2>/dev/null | head -n 1)" = "$_lp" ]; then rm -rf "$_lk"; fi
            if mkdir "$_lk" 2>/dev/null; then rmdir "$_lk.takeover" 2>/dev/null || true; break; fi
            rmdir "$_lk.takeover" 2>/dev/null || true
        fi
        _tries=$((_tries + 1))
        [ "$_tries" -lt 15 ] || die "could not take the lock $(tilde "$_lk") (another run is taking it over, or it is stuck), so nothing was changed." \
            "rmdir $(qp "$_lk.takeover"); $_clear" "(Only if no installer or helper command is running for this install.)"
        sleep 1
    done
    _ms="$(proc_start $$ 2>/dev/null || true)"
    LOCK="$_lk"
    if ! { printf 'pid=%s\nstart=%s\ncommand=%s\nsince=%s\n' "$$" "$_ms" "${LOCK_CMD:-install}" "$(date -u '+%Y-%m-%d %H:%M UTC' 2>/dev/null || true)" >"$_lk/owner.tmp" \
        && mv "$_lk/owner.tmp" "$_lk/owner"; }; then
        die "could not write the lock $(tilde "$_lk/owner") (a full disk?), so nothing was changed." "df -h $(qp "$DIR")"
    fi
    # A run killed between writing a temp file and moving it into place left it here. Only the
    # lock holder writes these names, so with the lock they are leftovers (installs with a record).
    if have_record; then
        (cd "$DIR" 2>/dev/null && rm -f -- ./"$RECORD_NAME".tmp.* ./.env.tmp.* ./compose.yaml.new ./compose.override.yaml.new \
            ./.env.example.new ./accession.new ./compose.yaml.before-*.new 2>/dev/null) || true
    fi
}
release_lock() {
    if [ -n "$LOCK" ]; then rm -rf "$LOCK" 2>/dev/null || true; fi
    LOCK=""
}
# helper_traps: a helper command that changes the install lets the lock go however it ends.
helper_traps() {
    trap release_lock EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    trap 'exit 129' HUP
}

# --------------------------------------------------------------------------------------- ports
port_busy() {
    _p="$1"
    if have ss; then
        ss -ltn 2>/dev/null | awk -v p="$_p" '{ n = split($4, a, ":"); if (a[n] == p) f = 1 } END { exit !f }' && return 0
    elif have netstat; then
        netstat -an 2>/dev/null | awk -v p="$_p" '/LISTEN/ { n = split($4, a, /[.:]/); if (a[n] == p) f = 1 } END { exit !f }' && return 0
    elif have lsof; then
        lsof -nP -iTCP:"$_p" -sTCP:LISTEN >/dev/null 2>&1 && return 0
    fi
    docker ps --format '{{.Ports}}' 2>/dev/null | grep -Eq "[:.]$_p->" && return 0
    return 1
}
# pick_port START AVOID
pick_port() {
    _c="$1"
    while [ "$_c" -lt "$(($1 + 200))" ]; do
        if [ "$_c" != "$2" ] && ! port_busy "$_c"; then echo "$_c"; return 0; fi
        _c=$((_c + 1))
    done
    die "no free port found between $1 and $(($1 + 199))." "$RERUN --port 18080 --https-port 18443"
}
valid_port() {
    case "$1" in "" | *[!0-9]*) return 1 ;; esac
    [ "$1" -ge 1 ] && [ "$1" -le 65535 ]
}

# ----------------------------------------------------------------------------------- addresses
is_private_ip() {
    case "$1" in 10.* | 192.168.* | 172.1[6-9].* | 172.2[0-9].* | 172.3[01].*) return 0 ;; esac
    return 1
}
# detect_addresses: LAN_IP is this computer's address on the home network. The default route can
# leave through a VPN or a Tailscale exit node, so a private address on a real interface wins.
detect_addresses() {
    LAN_IP=""
    if [ "$OS" = Linux ]; then
        _route_src=""
        if have ip; then _route_src="$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -n 1)"; fi
        if is_private_ip "$_route_src"; then LAN_IP="$_route_src"; fi
        if [ -z "$LAN_IP" ] && have ip; then
            LAN_IP="$(ip -4 -o addr show scope global 2>/dev/null | awk '{ split($4, a, "/"); print $2, a[1] }' \
                | grep -vE '^(docker|br-|veth|virbr|tailscale|wg|tun|tap|zt|cni|flannel|cali|lxc|podman)' \
                | while read -r _n _a; do if is_private_ip "$_a"; then echo "$_a"; break; fi; done)"
        fi
        if [ -z "$LAN_IP" ] && have hostname; then
            LAN_IP="$(hostname -I 2>/dev/null | tr ' ' '\n' | while read -r _a; do if is_private_ip "$_a"; then echo "$_a"; break; fi; done)"
        fi
        # No private address at all (a server on a public one): the route's, unless it is a
        # Tailscale/CGNAT one (100.64.0.0/10).
        if [ -z "$LAN_IP" ]; then
            case "$_route_src" in 100.6[4-9].* | 100.[7-9][0-9].* | 100.1[01][0-9].* | 100.12[0-7].*) ;; *) LAN_IP="$_route_src" ;; esac
        fi
    else
        _if="$(route -n get default 2>/dev/null | awk '/interface:/ {print $2; exit}')"
        case "$_if" in utun* | ipsec* | ppp* | tun* | wg*) _if="" ;; esac   # a VPN
        if [ -n "$_if" ]; then LAN_IP="$(ipconfig getifaddr "$_if" 2>/dev/null || true)"; fi
        [ -n "$LAN_IP" ] || LAN_IP="$(ipconfig getifaddr en0 2>/dev/null || true)"
        [ -n "$LAN_IP" ] || LAN_IP="$(ipconfig getifaddr en1 2>/dev/null || true)"
    fi
    case "$LAN_IP" in *[!0-9.]* | "" | 127.*) LAN_IP="" ;; esac
    HOST_FULL="$(hostname 2>/dev/null || uname -n 2>/dev/null || true)"
    HOST_SHORT="${HOST_FULL%%.*}"
    case "$HOST_SHORT" in localhost | *[!A-Za-z0-9-]* | -* | *- ) HOST_SHORT="" ;; esac
}
# https_hosts_value: the existing list plus this host's LAN IP and names (deduplicated).
https_hosts_value() {
    _list="$(env_get HTTPS_HOSTS)"
    if [ "$(env_get ACCESSION_BIND)" != 127.0.0.1 ]; then
        for _h in $LAN_IP $HOST_SHORT; do
            case ",$_list," in *",$_h,"*) ;; *) _list="${_list:+$_list,}$_h" ;; esac
        done
        # Only a plain DNS name (the app leaves anything else out of its certificate, with a warning).
        case "$HOST_FULL" in *[!A-Za-z0-9.-]* | .* | *. | *..* | -* | *-.* | *.-* ) ;; *.*)
            case ",$_list," in *",$HOST_FULL,"*) ;; *) _list="${_list:+$_list,}$HOST_FULL" ;; esac ;;
        esac
    fi
    printf '%s\n' "$_list"
}

# ------------------------------------------------------------------------------- release source
# fetch_release: fills SRC (a temp dir) with a verified compose.yaml, .env.example and, when the
# release has it, install.sh; sets NEW_IMAGE and NEW_VERSION. Loads the image in bundle mode.
fetch_release() {
    SRC="$(mktemp -d "${TMPDIR:-/tmp}/accession-install.XXXXXX")"
    set_traps
    if [ -n "$BUNDLE" ]; then
        [ -d "$BUNDLE" ] || die "the bundle directory $BUNDLE does not exist." "ls -d ~/accession-*"
        BUNDLE="$(cd "$BUNDLE" && pwd)"
        _again="Copy the bundle again (for example: rsync -a accession-<version>-<arch> <this-host>:) and run this again."
        [ -f "$BUNDLE/SHA256SUMS" ] || die "the bundle in $(tilde "$BUNDLE") has no SHA256SUMS file." "" "$_again"
        awk '{ n = $2; sub(/^\*/, "", n); print n }' "$BUNDLE/SHA256SUMS" >"$SRC/names"
        while IFS= read -r _n; do
            case "$_n" in */* | ..*) die "SHA256SUMS in the bundle names a file outside it ($_n)." "" "$_again" ;; esac
            verify_file "$BUNDLE/SHA256SUMS" "$BUNDLE" "$_n" "$_again"
        done <"$SRC/names"
        verify_file "$BUNDLE/SHA256SUMS" "$BUNDLE" compose.yaml "$_again"
        verify_file "$BUNDLE/SHA256SUMS" "$BUNDLE" image.tar.gz "$_again"
        cp "$BUNDLE/compose.yaml" "$SRC/compose.yaml"
        if expected_sum "$BUNDLE/SHA256SUMS" .env.example | grep -q .; then cp "$BUNDLE/.env.example" "$SRC/.env.example"; fi
        if expected_sum "$BUNDLE/SHA256SUMS" install.sh | grep -q .; then cp "$BUNDLE/install.sh" "$SRC/install.sh"; fi
        SOURCE_NOTE="bundle $(tilde "$BUNDLE"), checksums verified"
    else
        if [ -n "$WANT_VERSION" ]; then
            _tag="v${WANT_VERSION#v}"
            _which="release $_tag"
        else
            _tag="$(latest_tag)" || die "could not find the latest release on GitHub (check the network)." \
                "curl -fsSI $REPO_URL/releases/latest" "If you have a side-loaded bundle instead, use: --bundle DIR"
            _which="the latest release ($_tag)"
        fi
        _base="$REPO_URL/releases/download/$_tag"
        download "$_base/SHA256SUMS" "$SRC/SHA256SUMS" \
            || die "could not download $_which from GitHub (check the network and the version)." \
                "curl -fsSI $_base/SHA256SUMS" "If you have a side-loaded bundle instead, use: --bundle DIR"
        _again="Run the installer again; if this keeps happening, report it: $REPO_URL/issues"
        download "$_base/compose.yaml" "$SRC/compose.yaml" || die "could not download compose.yaml from $_which." "" "$_again"
        verify_file "$SRC/SHA256SUMS" "$SRC" compose.yaml "$_again"
        if [ -n "$(expected_sum "$SRC/SHA256SUMS" .env.example)" ] && download "$_base/.env.example" "$SRC/.env.example"; then
            verify_file "$SRC/SHA256SUMS" "$SRC" .env.example "$_again"
        else rm -f "$SRC/.env.example"; fi
        if [ -n "$(expected_sum "$SRC/SHA256SUMS" install.sh)" ] && download "$_base/install.sh" "$SRC/install.sh"; then
            verify_file "$SRC/SHA256SUMS" "$SRC" install.sh "$_again"
        else rm -f "$SRC/install.sh"; fi
        SOURCE_NOTE="downloaded from GitHub, checksums verified"
    fi
    # The image line: repo:VERSION, and in a release's compose.yaml also @sha256:DIGEST (a bundle's
    # names the tag of the image it carries).
    NEW_IMAGE="$(image_of "$SRC/compose.yaml")"
    NEW_VERSION="$(version_of "$NEW_IMAGE")"
    case "$NEW_IMAGE" in
        "" | *:latest | *:latest@* | *[!A-Za-z0-9./:_@-]*) die "the release's compose.yaml does not pin an image version ($NEW_IMAGE)." ;;
    esac
    [ -n "$NEW_VERSION" ] || die "the release's compose.yaml does not pin an image version ($NEW_IMAGE)."
    case "$NEW_VERSION" in *[!0-9A-Za-z.+_-]*) die "the release's compose.yaml names an odd image version ($NEW_VERSION)." ;; esac
}

get_image() {
    if [ -n "$BUNDLE" ]; then
        step "Loading the image from the bundle"
        _out="$(docker load -i "$BUNDLE/image.tar.gz" 2>&1 </dev/null)" \
            || die "docker could not load image.tar.gz from the bundle: $(printf '%s' "$_out" | tail -n 1)" "docker load -i $(qp "$BUNDLE/image.tar.gz")"
        docker image inspect "$NEW_IMAGE" >/dev/null 2>&1 \
            || die "the bundle's image.tar.gz does not contain $NEW_IMAGE, which its compose.yaml names." "" "Ask for a fresh bundle."
    else
        step "Downloading the image $NEW_VERSION (this can take a minute)"
        _out="$(docker pull -q "$NEW_IMAGE" 2>&1 </dev/null)" \
            || die "could not download the image $NEW_IMAGE: $(printf '%s' "$_out" | tail -n 1)" "docker pull $NEW_IMAGE"
    fi
}

# ------------------------------------------------------------------------- data and its owner
# owner_of PATH: "UID GID" (ls -n is the portable way; stat differs between GNU and BSD).
# shellcheck disable=SC2012
owner_of() { ls -nd "$1" 2>/dev/null | awk '{print $3" "$4}'; }
# mount_points: every mount point on this computer, one per line, in mountinfo's encoded form
# (a backslash, space, tab and newline in a path written \134, \040, \011, \012), so that one
# line is one path whatever it holds (Linux: /proc/self/mountinfo, already so; elsewhere `mount`,
# encoded here). Status 1 when they cannot be listed.
mount_points() {
    _mi="${ACCESSION_MOUNTINFO:-/proc/self/mountinfo}"
    if [ -r "$_mi" ]; then
        awk '{ print $5 }' "$_mi"
        return 0
    fi
    have mount || return 1
    _mo="$(LC_ALL=C mount 2>/dev/null)" || return 1
    # Linux: "dev on PATH type fs (opts)"; BSD and macOS: "dev on PATH (fs, opts)". (`t` alone in
    # its own -e: BSD sed reads the rest of a line after `t` as its label.)
    printf '%s\n' "$_mo" | sed -n -e 's/^.* on \(\/.*\) type .*$/\1/p' -e t -e 's/^.* on \(\/.*\) (.*$/\1/p' \
        | awk '{ gsub(/\\/, "\\134"); gsub(/ /, "\\040"); gsub(/\t/, "\\011"); print }'
}
# mounted_or_link PATH: a link, a mount point, or a directory with a mount point anywhere below
# it (a NAS share mounted at backups/nas): the installer never deletes through it or changes its
# owner. When the mounts cannot be listed, it counts as one.
mounted_or_link() {
    [ -h "$1" ] && return 0
    [ -d "$1" ] || return 1
    _ml="$(mount_points)" || return 0
    # The path in the same encoded form (the backslash first).
    MOUNT_AT="$(real_dir "$1")" awk 'BEGIN { p = ENVIRON["MOUNT_AT"]; gsub(/\\/, "\\134", p); gsub(/ /, "\\040", p); gsub(/\t/, "\\011", p); gsub(/\n/, "\\012", p) }
        $0 == p || index($0, p "/") == 1 { f = 1 } END { exit !f }' <<EOF
$_ml
EOF
}
# choose_ids: PUID/PGID, the user the app runs as: from .env; for a new install the user who runs
# this (on rootless Docker 0, which is that user outside the container; as root the image's
# unprivileged 65532). PUID=0 found in .env outside rootless Docker is left as it is: the summary
# and `doctor` say what it means and how to change it by hand.
choose_ids() {
    PUID="$(env_get PUID)"
    PGID="$(env_get PGID)"
    [ -n "$PGID" ] || PGID="$PUID"
    [ -z "$PUID" ] || return 0
    if [ "$ROOTLESS" = 1 ]; then
        PUID=0; PGID=0
        step "Rootless Docker: the app runs as root inside its container, which is you outside it"
    elif [ "$(id -u)" = 0 ]; then
        PUID=65532; PGID=65532
    else
        PUID="$(id -u)"; PGID="$(id -g)"
    fi
}
ROOT_NOTE=""
# check_data_owner: an existing data/ the app cannot write stops an install or an update before
# anything changes (the installer never changes the owner of existing data); an unwritable
# backups/ is a warning only.
check_data_owner_note() {
    ROOT_NOTE=""
    [ "$PUID" = 0 ] && [ "$ROOTLESS" != 1 ] || return 0
    case "$(docker info --format '{{.SecurityOptions}}' 2>/dev/null </dev/null)" in *rootless*) return 0 ;; esac
    ROOT_NOTE="PUID=0 in $(tilde "$DIR")/.env runs the app as root. To run it as yourself: $HELPER stop, then sudo chown -R $(id -u):$(id -g) $(data_place_cmd) $(qp "$DIR/backups"), set PUID=$(id -u) and PGID=$(id -g) in .env, and run $HELPER start"
}
check_data_owner() {
    check_data_owner_note
    [ "$OS" = Linux ] && [ "$DESKTOP" = 0 ] || return 0
    [ "$PUID" = 0 ] && return 0
    if [ -z "$(catalog_volume)" ] && not_apps "$DIR/data"; then
        die "$DIR/data belongs to UID $_na, and the app runs as $PUID (PUID in .env), so it could not write its catalog; nothing was changed." \
            "sudo chown -R $PUID:$PGID $(qp "$(real_dir "$DIR/data")")" "Then run this again."
    fi
    if not_apps "$DIR/backups"; then
        warn "$DIR/backups belongs to UID $_na, and the app runs as $PUID: backups go to the app's fallback inside its data until you run: sudo chown $PUID:$PGID $(qp "$(real_dir "$DIR/backups")")"
    fi
}
# not_apps DIR: DIR exists and the app (PUID) certainly cannot write it: root owns it, or this
# user is PUID and cannot write it. Sets _na to its owner's UID.
not_apps() {
    [ -d "$1" ] || return 1
    _na="$(owner_of "$1")"
    _na="${_na% *}"
    [ "$_na" = 0 ] && return 0
    [ "$(id -u)" = "$PUID" ] && [ ! -w "$1" ]
}
data_place_cmd() { if [ -n "$(catalog_volume)" ]; then printf '(the volume: docker run --rm -v %s:/w --entrypoint chown IMAGE -R UID:GID /w)' "$(catalog_volume)"; else qp "$DIR/data"; fi; }
# make_dirs: data/ (unless the catalog is a Docker volume) and backups/, made by this run and
# recorded; as root they go to the app's user (they are new: nothing else is ever chowned).
make_dirs() {
    for _d in data backups; do
        [ "$_d" = data ] && [ -n "$(catalog_volume)" ] && continue
        [ -e "$DIR/$_d" ] || [ -h "$DIR/$_d" ] && continue
        if [ "$_d" = data ]; then mkdir -m 0700 "$DIR/$_d"; else mkdir -m 0750 "$DIR/$_d"; fi
        ir_add dir "$_d"
        if [ "$(id -u)" = 0 ] && [ "$PUID" != 0 ]; then chown "$PUID:$PGID" "$DIR/$_d" 2>/dev/null || true; fi
    done
}

write_env() {
    if [ ! -f "$DIR/.env" ]; then
        {
            printf '# Accession settings for this install. Written by the installer; edit freely.\n'
            printf '# After a change run: ./accession restart. Every optional setting: .env.example\n'
        } >"$DIR/.env"
        chmod 0600 "$DIR/.env"
        ir_add file .env
    fi
    chmod 0600 "$DIR/.env"
    env_set COMPOSE_PROJECT_NAME "$PROJECT"
    env_set PUID "$PUID"
    env_set PGID "$PGID"
    env_set ACCESSION_BIND "$BIND"
    env_set ACCESSION_HTTP_PORT "$HTTP_PORT"
    env_set ACCESSION_HTTPS_PORT "$HTTPS_PORT"
    env_set HTTPS_HOSTS "$(https_hosts_value)"
}


# put_file SRC NAME MODE: writes NAME in the install directory (a new file renamed over the old,
# so it is never half-written) and records it.
put_file() {
    if ! { cp "$1" "$DIR/$2.new" && chmod "$3" "$DIR/$2.new" && mv "$DIR/$2.new" "$DIR/$2"; }; then
        rm -f "$DIR/$2.new" 2>/dev/null || true
        die "could not write $2 in $(tilde "$DIR") (a full disk, or permissions)." "df -h $(qp "$DIR")"
    fi
    ir_add file "$2"
}
install_files() {
    put_file "$SRC/compose.yaml" compose.yaml 0644
    if [ -f "$SRC/.env.example" ]; then put_file "$SRC/.env.example" .env.example 0644; fi
    # The helper: the release's own install.sh when it has one, else this script.
    _self=""
    if [ -f "$SRC/install.sh" ]; then _self="$SRC/install.sh"
    elif is_our_script "$SELF"; then _self="$SELF"; fi
    if [ -n "$_self" ] && [ "$_self" != "$DIR/accession" ]; then put_file "$_self" accession 0755; fi
}
# keep_compose_copy VERSION: the compose.yaml an update replaces, kept as the way back
# (compose.yaml.before-VERSION, or -2, -3 ... when that name is taken: an existing file is
# never overwritten). Sets COPY.
COPY=""
keep_compose_copy() {
    COPY="compose.yaml.before-$1"
    _kn=2
    while [ -e "$DIR/$COPY" ] || [ -h "$DIR/$COPY" ]; do
        COPY="compose.yaml.before-$1-$_kn"
        _kn=$((_kn + 1))
    done
    if ! { cp "$DIR/compose.yaml" "$DIR/$COPY.new" && chmod 0644 "$DIR/$COPY.new" && mv "$DIR/$COPY.new" "$DIR/$COPY"; }; then
        rm -f "$DIR/$COPY.new" 2>/dev/null || true
        { printf '\nAccession: could not keep a copy of compose.yaml (%s: a full disk, or permissions), so nothing more was changed.\n' "$COPY"; [ -z "$(ir_get op)" ] || op_text; } >&2
        exit 1
    fi
    ir_add copy "$COPY"
}
# drop_copy NAME: a recorded copy of compose.yaml goes (it is no longer anyone's way back).
drop_copy() {
    if [ -z "$1" ] || ! ir_has copy "$1"; then return 0; fi
    if [ -f "$DIR/$1" ] && [ ! -h "$DIR/$1" ]; then rm -f "$DIR/$1"; fi
    ir_del copy "$1"
}
is_our_script() { [ -n "$1" ] && [ -f "$1" ] && grep -q '^# ACCESSION-INSTALLER' "$1" 2>/dev/null; }

# Docker Desktop (macOS, Windows, Linux VM): a bind-mounted /data is unsafe for SQLite WAL, so a
# new install there keeps /data in a named volume (docs/deployment.md §2 step 1a), through
# compose.override.yaml.
OVERRIDE_MARK="# Written by the Accession installer: /data is a named volume on Docker Desktop."
override_is_ours() { [ -f "$DIR/compose.override.yaml" ] && grep -qF "$OVERRIDE_MARK" "$DIR/compose.override.yaml"; }
desktop_override() {
    _o="$DIR/compose.override.yaml"
    [ -f "$_o" ] && return 0
    {
        printf '%s\n' "$OVERRIDE_MARK"
        printf '# (docs/deployment.md, step 1a). Add your own changes below; the installer keeps this file.\n'
        printf 'services:\n  accession:\n    volumes:\n      - accession-data:/data\n'
        printf 'volumes:\n  accession-data: {}\n'
    } >"$_o.new"
    chmod 0644 "$_o.new"
    mv "$_o.new" "$_o"
    ir_add file compose.override.yaml
}
# vol_q NAME: Docker's answer about the volume NAME (dq): 0 there (VOL_PROJECT: its Compose
# project label), 1 not there, 2 no answer.
VOL_PROJECT=""
vol_q() {
    VOL_PROJECT=""
    _vq=0
    dq volume volume inspect -f '{{index .Labels "com.docker.compose.project"}}' "$1" || _vq=$?
    [ "$_vq" = 0 ] && VOL_PROJECT="$(printf '%s' "$DQ_OUT" | sed 's/<no value>//')"
    return "$_vq"
}
# vol_ours NAME: the volume vol_q last answered about is this install's: Compose's label says this
# project, or it has none and is the one this install adopted (--use-existing-data, its record)
# on the engine the install was made with.
vol_ours() {
    [ "$VOL_PROJECT" = "$PROJECT" ] && return 0
    [ -z "$VOL_PROJECT" ] && [ "$1" = "$(ir_get catalog_adopted)" ] && engine_id && [ "$ENGINE_ID" = "$(ir_get engine)" ]
}
# check_volume: a new install on Docker Desktop whose catalog volume already exists (an install
# of the same name whose directory was deleted or moved). Used only when the person says so.
# Docker not answering stops the install: an absent volume is only ever Docker's own answer.
ADOPT_VOLUME=""
check_volume() {
    _cv="$PROJECT"_accession-data
    _cq=0
    vol_q "$_cv" || _cq=$?
    [ "$_cq" = 1 ] && { VOLUME_ABSENT=1; return 0; }
    [ "$_cq" = 0 ] || die "Docker did not answer whether the volume $_cv exists (docker volume inspect), so nothing was installed." "docker volume inspect $_cv"
    if [ "$USE_EXISTING" = 1 ]; then
        step "Using the catalog already in the Docker volume $_cv (--use-existing-data): it is backed up and checked before anything starts"
        ADOPT_VOLUME="$_cv"
        return 0
    fi
    _cd="${ARG_DIR:+ --dir $(qp "$DIR")}"
    {
        printf '\nAccession: a Docker volume named %s already exists: it holds the catalog of an\n' "$_cv"
        printf '  earlier install named "%s" (its directory may have been deleted or moved).\n' "$PROJECT"
        printf '  Nothing was changed, and the volume is left alone. Choose one:\n'
        printf '    use that catalog here:          %s%s --name %s --use-existing-data\n' "$RERUN" "$_cd" "$PROJECT"
        if _fnv="$(free_name "$PROJECT")"; then
            printf '    a new, empty catalog instead:   %s%s --name %s\n' "$RERUN" "$_cd" "$_fnv"
        fi
        printf '    delete that catalog for good:   docker volume rm %s   (then run this again)\n' "$_cv"
    } >&2
    exit 1
}
VOLUME_ABSENT=0
# init_volume: the catalog volume this run made takes the image's /data owner (65532); it goes
# to PUID once. The only change of owner the installer makes, and only in a volume it created.
init_volume() {
    [ "$(ir_get catalog_made)" = 1 ] || return 0
    _iv="$(catalog_volume)"
    [ -n "$_iv" ] && vol_q "$_iv" && [ "$VOL_PROJECT" = "$PROJECT" ] || return 0
    docker run --rm --user 0 --entrypoint sh -v "$_iv:/data" "$NEW_IMAGE" \
        -c "[ -d /data/db ] || { mkdir -p /data/db && chown -R $PUID:$PGID /data && chmod 700 /data; }" \
        >/dev/null 2>&1 </dev/null \
        || die "could not prepare the Docker volume $_iv." "docker volume inspect $_iv"
}

# ------------------------------------------------------------------------------- start and wait
# compose_up: `docker compose up -d`; a port taken in the meantime moves to the next free one
# (unless it was given with --port/--https-port). Never --remove-orphans, never --force-recreate:
# Compose makes the container again only when its settings changed. The container it leaves is
# recorded.
compose_up() {
    _tries=0
    while :; do
        _cur=0
        _out="$(dc up -d 2>&1)" || _cur=$?
        if [ "$_cur" = 0 ]; then record_container; return 0; fi
        # Ctrl-C (or a closed terminal) stopped Compose itself: an interruption, not a failure.
        case "$_cur" in 129) interrupted HUP ;; 130) interrupted INT ;; 143) interrupted TERM ;; esac
        _tries=$((_tries + 1))
        case "$_out" in
            *"already allocated"* | *"address already in use"* | *"ports are not available"*) ;;
            *)
                dc_error_lines "$_out"
                if [ "$UNDO" = 1 ]; then die "docker compose could not start Accession (its last lines are above)." "" "Run this again once that is fixed."; fi
                die "docker compose could not start Accession." "$HELPER doctor" ;;
        esac
        if printf '%s' "$_out" | grep -Eq "[:.]$HTTP_PORT([^0-9]|\$)"; then _which=http; _taken="$HTTP_PORT"
        else _which=https; _taken="$HTTPS_PORT"; fi
        if [ "$_tries" -ge 10 ] || { [ "$_which" = http ] && [ "$PORT_FIXED" = 1 ]; } || { [ "$_which" = https ] && [ "$HTTPS_FIXED" = 1 ]; }; then
            # Within an operation, a run with other ports is refused until it is finished: say
            # how to finish it once the port is free.
            if [ -n "$(ir_get op)" ]; then
                { printf '\nAccession: port %s is already in use by another program, so Accession could not start. Stop that program (or free the port), then carry on:\n' "$_taken"; op_text; } >&2
                exit 1
            fi
            die "port $_taken is already in use by another program." "$RERUN --port $((HTTP_PORT + 10)) --https-port $((HTTPS_PORT + 10))"
        fi
        if [ "$_which" = http ]; then
            HTTP_PORT="$(pick_port $((HTTP_PORT + 1)) "$HTTPS_PORT")"; env_set ACCESSION_HTTP_PORT "$HTTP_PORT"
        else
            HTTPS_PORT="$(pick_port $((HTTPS_PORT + 1)) "$HTTP_PORT")"; env_set ACCESSION_HTTPS_PORT "$HTTPS_PORT"
        fi
        step "Port $_taken was taken; using $(if [ "$_which" = http ]; then echo "$HTTP_PORT"; else echo "$HTTPS_PORT"; fi) instead"
    done
}

# dc_error_lines OUTPUT: the last lines of a failed `docker compose` run, without its progress
# lines (" Container NAME  Creating", ...), on stderr.
dc_error_lines() { printf '%s\n' "$1" | dc_progress_out | tail -n 5 >&2; }
dc_progress_out() { grep -vE '^[[:space:]]*(Container|Network|Volume|Image) [^ ]+ +(Creating|Created|Starting|Started|Stopping|Stopped|Removing|Removed|Recreate|Recreated|Running|Waiting|Healthy|Pulling|Pulled)[[:space:]]*$' || true; }
# local_url: how this computer reaches the app's main port: https when .env gives it a certificate
# of its own (TLS_CERT_FILE), else http.
local_url() {
    _lup="${HTTP_PORT:-}"
    [ -n "$_lup" ] || _lup="$(env_get ACCESSION_HTTP_PORT)"
    if [ -n "$(env_get TLS_CERT_FILE)" ]; then printf 'https://127.0.0.1:%s\n' "${_lup:-8080}"
    else printf 'http://127.0.0.1:%s\n' "${_lup:-8080}"; fi
}
# EXIT_IN_USE: the app's exit status when another Accession server or a restore holds the catalog
# lock ($DATA_DIR/locks/catalog.lock). catalog_in_use start|restore: the app's own message, then
# stop; an unfinished operation's marker stays (its two ways out are printed).
EXIT_IN_USE=75
EXIT_REFUSED=76
EXIT_PART=77
catalog_in_use() {
    if [ "$1" = start ]; then
        _cim="$(dc logs --no-log-prefix --tail 30 accession 2>&1 </dev/null | grep -F 'using the catalog' | tail -n 1 || true)"
    else
        _cim="$(printf '%s\n' "$RP_ERR" | grep -F 'using the catalog' | tail -n 1 || true)"
    fi
    [ -z "$_cim" ] || printf '    %s\n' "$_cim" >&2
    if [ "$1" = start ]; then
        _ciw="Accession did not start: another Accession server or a restore is using this install's catalog (the app's message is above), and it keeps trying"
    else
        _ciw="nothing was restored: another Accession server or a restore is using this install's catalog (the app's message is above): wait for it to end, or stop it"
    fi
    if [ -n "$(ir_get op)" ]; then
        { printf '\nAccession: %s.\n  Find it with: docker ps   (a second container with this catalog'"'"'s volume or data/ mounted; this install'"'"'s own is %s)\n  Stop it, then:\n' "$_ciw" "$PROJECT"; op_text; } >&2
        exit 1
    fi
    die "$_ciw." "docker ps" "Find the second container with this catalog's volume or data/ mounted (this install's own is $PROJECT), stop it, then: $HELPER start"
}
# part_restored_start: the app refuses to start (77) while its restore journal says a restore of
# the catalog began and did not end.
part_restored_start() {
    _prl="$(dc logs --no-log-prefix --tail 30 accession 2>&1 </dev/null | grep -F 'Accession did not start: ' | tail -n 1 || true)"
    [ -z "$_prl" ] || printf '    %s\n' "$_prl" | pinned >&2
    _prw="$(stop_looping)"
    [ -n "$_prw" ] || _prw="Its container is not running."
    if ! journal_status; then
        { printf '\nAccession did not start: %s (the app'"'"'s line above says why and what to do). %s\n' "$J_WHY" "$_prw"
          [ -n "$_prl" ] || journal_check | sed 's/^/  /'
          [ -z "$(ir_get op)" ] || op_text; } >&2
        exit 1
    fi
    if [ -n "$(ir_get op)" ]; then
        { printf '\nAccession did not start: a restore of its catalog did not finish (the app refuses a part-restored catalog). %s\n' "$_prw"; op_text; } >&2
        exit 1
    fi
    die "Accession did not start: its catalog is part-restored (a restore began and did not finish; the app's journal says so), and the app refuses such a catalog. $_prw" \
        "$HELPER restore NAME" "NAME: a whole backup ($HELPER status lists the ones in backups/). docs/deployment.md §6, \"Restore\"."
}
wait_ready() {
    _url="$(local_url)/readyz"
    _i=0
    _show=0
    [ -t 2 ] && _show=1
    if [ "$(http_code "$_url")" = 200 ]; then
        [ "$_show" = 1 ] && printf '  - Started\n' >&2
        return 0
    fi
    [ "$_show" = 1 ] && printf '  - Starting' >&2
    while [ "$_i" -lt "$READY_TIMEOUT" ]; do
        if [ "$(http_code "$_url")" = 200 ]; then
            [ "$_show" = 1 ] && printf ' ready\n' >&2
            return 0
        fi
        _wsc="$(own_id)"
        _ws="missing"
        [ -z "$_wsc" ] || _ws="$(docker inspect -f '{{.State.Status}} {{.State.ExitCode}} {{.RestartCount}}' "$_wsc" 2>/dev/null </dev/null || echo missing)"
        case "$_ws" in
            *" $EXIT_IN_USE "*) [ "$_show" = 1 ] && printf '\n' >&2; catalog_in_use start ;;
            *" $EXIT_PART "*) [ "$_show" = 1 ] && printf '\n' >&2; part_restored_start ;;
            exited* | dead*) break ;;
        esac
        [ "$_show" = 1 ] && [ $((_i % 3)) -eq 2 ] && printf '.' >&2
        sleep 1
        _i=$((_i + 1))
    done
    [ "$_show" = 1 ] && printf '\n' >&2
    printf '\nAccession did not become ready within %s seconds. The last log lines:\n' "$READY_TIMEOUT" >&2
    dc logs --no-log-prefix --tail 15 accession 2>&1 | sed 's/^/    /' >&2 || true
    die "the app is not ready yet (see the log lines above)." "$HELPER logs" \
        "If it is still starting, check again with: $HELPER status"
}

setup_state() {
    _b="$(http_body "$(local_url)/api/v1/setup" | tr -d ' \n')"
    case "$_b" in
        *'"setup_required":true'*) echo pending ;;
        *'"setup_required":false'*) echo claimed ;;
        *) echo unknown ;;
    esac
}
# latest_code: the setup code printed by the current container start (empty if none).
latest_code() {
    _started="$(docker inspect -f '{{.State.StartedAt}}' "$(own_id)" 2>/dev/null || true)"
    _n=0
    _code=""
    while [ "$_n" -lt 15 ]; do
        _code="$(dc logs ${_started:+--since "$_started"} --no-log-prefix accession 2>/dev/null \
            | sed -n 's/.*ACCESSION SETUP CODE: \([0-9A-Z]\{4\}-[0-9A-Z]\{4\}-[0-9A-Z]\{4\}\).*/\1/p' | tail -n 1)"
        [ -n "$_code" ] && break
        sleep 1
        _n=$((_n + 1))
    done
    printf '%s\n' "$_code"
}

# ------------------------------------------------------------------------------------ tailscale
# ts_detect: TS_HOST is this node's HTTPS name when tailscale is installed, logged in and has
# HTTPS certificates (MagicDNS) enabled. Parses `tailscale status --json` without jq.
ts_detect() {
    TS_HOST=""
    have tailscale || return 1
    _json="$(tailscale status --json 2>/dev/null </dev/null)" || return 1
    _state="$(printf '%s\n' "$_json" | sed -n 's/.*"BackendState"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n 1)"
    [ "$_state" = Running ] || return 1
    TS_HOST="$(printf '%s\n' "$_json" | awk '
        /"CertDomains"[[:space:]]*:[[:space:]]*null/ { exit }
        /"CertDomains"[[:space:]]*:/ {
            if (match($0, /\[[[:space:]]*"[^"]+"/)) { s = substr($0, RSTART, RLENGTH); gsub(/[[:space:]"\[]/, "", s); print s; exit }
            grab = 1; next
        }
        grab { if (match($0, /"[^"]+"/)) { print substr($0, RSTART + 1, RLENGTH - 2); exit } if ($0 ~ /\]/) exit }')"
    case "$TS_HOST" in "" | *[!A-Za-z0-9.-]*) TS_HOST=""; return 1 ;; esac
    return 0
}
# ts_route: the https URL tailscale serve already uses for our http port (empty if none).
ts_route() {
    tailscale serve status 2>/dev/null </dev/null | awk -v p="$HTTP_PORT" '
        /^https:\/\// { url = $1 }
        url != "" && ($0 ~ ("(127\\.0\\.0\\.1|localhost):" p "([^0-9]|$)")) { print url; exit }'
}
ts_used_ports() {
    tailscale serve status 2>/dev/null </dev/null | sed -n 's|^https://[^ :/]*\(:\([0-9]*\)\)\{0,1\}.*|\2|p' | sed 's/^$/443/'
}
ts_pick_port() {
    _used=" $(ts_used_ports | tr '\n' ' ') "
    for _c in 443 10000 4443 9443 8444; do
        [ "$_c" = "$HTTP_PORT" ] || [ "$_c" = "$HTTPS_PORT" ] && continue
        case "$_used" in *" $_c "*) continue ;; esac
        echo "$_c"
        return 0
    done
    return 1
}
ts_url_for() { if [ "$1" = 443 ]; then echo "https://$TS_HOST"; else echo "https://$TS_HOST:$1"; fi; }

# limited COMMAND...: runs COMMAND for at most SLOW_TIMEOUT seconds (tailscale serve waits for
# someone to enable Serve in a browser when it is off for the tailnet).
limited() {
    if [ "$SLOW_TIMEOUT" -le 0 ]; then "$@"; return; fi
    "$@" &
    _lp=$!
    ( _s=0
      while [ "$_s" -lt "$SLOW_TIMEOUT" ]; do sleep 1; kill -0 "$_lp" 2>/dev/null || exit 0; _s=$((_s + 1)); done
      kill "$_lp" 2>/dev/null ) &
    _lw=$!
    _lrc=0
    wait "$_lp" || _lrc=$?
    kill "$_lw" 2>/dev/null || true
    wait "$_lw" 2>/dev/null || true
    return "$_lrc"
}
# find_tailscale: on macOS the Tailscale app's own command line when `tailscale` is not on PATH.
find_tailscale() {
    have tailscale && return 0
    [ "${OS:-}" = Darwin ] && [ -x "$TS_APP" ] || return 0
    # shellcheck disable=SC2032  # never run through sudo: the app's CLI talks to the app itself
    tailscale() { "$TS_APP" "$@"; }
}

# tailscale_setup MODE (offer|force|keep): returns 0 when the tailnet address is in place. Nothing
# the app reads changes, so the app needs no restart (TRUSTED_PROXIES stays yours: Profile 2).
TS_URL=""
tailscale_setup() {
    _mode="$1"
    if ! ts_detect; then
        if [ "$_mode" = force ]; then
            if ! have tailscale; then
                warn "Tailscale is not installed, so no tailnet address was set up (https://tailscale.com/download)."
            else
                warn "Tailscale is not logged in or HTTPS certificates are off for your tailnet: run 'tailscale up', turn on MagicDNS and HTTPS in the admin console, then: $HELPER https"
            fi
        fi
        return 1
    fi
    _route="$(ts_route)"
    if [ -n "$_route" ]; then
        TS_URL="$_route"
    else
        case "$_mode" in
            keep) [ "$(ir_get tailscale)" = on ] || return 1 ;;
            offer)
                # Asked once, on a terminal only: without one nothing on the tailnet changes
                # (the summary mentions `accession https`).
                [ "$INTERACTIVE" = 1 ] || { TS_HINT=1; return 1; }
                [ "$(ir_get tailscale)" = off ] && return 1
                if ! ask "Tailscale is running here. Also serve Accession on your tailnet with trusted HTTPS (needed for phone cameras)?" y; then
                    ir_set tailscale off
                    return 1
                fi ;;
        esac
        _tsp="$(ts_pick_port)" || { warn "tailscale serve has no free https port among 443, 10000, 4443, 9443, 8444."; return 1; }
        _cmd="tailscale serve --bg --https=$_tsp http://127.0.0.1:$HTTP_PORT"
        step "Asking Tailscale to publish Accession on your tailnet (tailscale serve, up to ${SLOW_TIMEOUT}s)"
        if ! limited tailscale serve --bg --https="$_tsp" "http://127.0.0.1:$HTTP_PORT" >/dev/null 2>&1 </dev/null; then
            if ! { have sudo && limited sudo -n tailscale serve --bg --https="$_tsp" "http://127.0.0.1:$HTTP_PORT" >/dev/null 2>&1 </dev/null; }; then
                say ""
                say "Tailscale did not publish Accession: it needs administrator rights, or Serve is not"
                say "enabled for your tailnet yet (the command then shows a link to enable it). Run:"
                say "    sudo $_cmd"
                say "  then: $HELPER setup-link   (it finds the new address and shows the https link)"
                ir_set tailscale on
                return 1
            fi
        fi
        TS_URL="$(ts_url_for "$_tsp")"
    fi
    ir_set tailscale on
    ir_set tailscale_url "$TS_URL"
    # Once the instance is claimed it answers only to the names it allows: register this one.
    ts_allow add "$TS_URL" || warn "could not add the tailnet name to the app's other addresses; run: $(dc_shown) exec accession accession-admin hosts add $(ts_name "$TS_URL")"
    return 0
}

tailscale_remove() {
    _route=""
    if have tailscale; then _route="$(ts_route)"; fi
    if [ -n "$_route" ]; then
        _p="$(printf '%s' "$_route" | sed -n 's|^https://[^:/]*:\([0-9]*\).*|\1|p')"
        _p="${_p:-443}"
        # shellcheck disable=SC2033  # sudo runs the tailscale on PATH (the macOS app's needs no sudo)
        if ! tailscale serve --https="$_p" off >/dev/null 2>&1 </dev/null \
            && ! { have sudo && sudo -n tailscale serve --https="$_p" off >/dev/null 2>&1 </dev/null; }; then
            say "Remove the tailnet address with:  sudo tailscale serve --https=$_p off"
        fi
    fi
    ts_allow remove "${_route:-$(ir_get tailscale_url)}" || true
    ir_set tailscale_url ""
}

# ts_allow add|remove URL: once the instance is claimed the app answers to a name only when it
# is allowed (Settings → Other addresses), so the tailnet name is registered with it. Idempotent.
ts_name() { printf '%s' "$1" | sed -n 's|^https://\([A-Za-z0-9.-]*\).*|\1|p'; }
ts_allow() {
    _h="$(ts_name "$2")"
    [ -n "$_h" ] || return 0
    admin hosts "$1" "$_h" >/dev/null 2>&1
}
# ts_refresh: a tailnet address set up by hand since (the printed sudo command): found, recorded
# and registered with the app by a command that changes the install (it holds the lock); a reading
# command only shows it.
ts_refresh() {
    [ -z "$TS_URL" ] && [ "$(ir_get tailscale)" = on ] && have tailscale || return 0
    ts_detect || return 0
    _rr="$(ts_route)"
    [ -n "$_rr" ] || return 0
    TS_URL="$_rr"
    [ -n "$LOCK" ] || return 0
    ir_set tailscale_url "$TS_URL"
    ts_allow add "$TS_URL" || true
}

# --------------------------------------------------------------------------------------- output
load_settings() {
    HTTP_PORT="$(env_get ACCESSION_HTTP_PORT)"; HTTP_PORT="${HTTP_PORT:-8080}"
    HTTPS_PORT="$(env_get ACCESSION_HTTPS_PORT)"; HTTPS_PORT="${HTTPS_PORT:-8443}"
    BIND="$(env_get ACCESSION_BIND)"; BIND="${BIND:-0.0.0.0}"
    TS_URL="$(ir_get tailscale_url)"
    # Helper commands keep the ports in .env: a port taken by another program is an error.
    PORT_FIXED=1
    HTTPS_FIXED=1
}

# addresses: sets LOCAL_URL, LAN_URL, LAN_HTTPS_URL, BEST_URL and prints them.
print_addresses() {
    LOCAL_URL="$(local_url | sed 's|127\.0\.0\.1|localhost|')"
    LAN_URL=""
    LAN_HTTPS_URL=""
    if [ "$BIND" != 127.0.0.1 ] && [ -n "$LAN_IP" ]; then LAN_URL="http://$LAN_IP:$HTTP_PORT"; fi
    if https_answers "https://127.0.0.1:$HTTPS_PORT/readyz"; then
        if [ -n "$LAN_URL" ]; then LAN_HTTPS_URL="https://$LAN_IP:$HTTPS_PORT"; else LAN_HTTPS_URL="https://localhost:$HTTPS_PORT"; fi
    fi
    say "  On this computer:    $LOCAL_URL"
    if [ -n "$LAN_URL" ]; then say "  On your network:     $LAN_URL"
    else say "  On your network:     (off: this install answers on this computer only)"; fi
    if [ -n "$TS_URL" ]; then say "  Secure (Tailscale):  $TS_URL"; fi
    if [ -n "$LAN_HTTPS_URL" ]; then
        say "  Secure (built in):   $LAN_HTTPS_URL"
        say "                       (your browser warns once: this server made its own certificate)"
    fi
    BEST_URL="${TS_URL:-${LAN_URL:-$LOCAL_URL}}"
}

# print_qr LINK: the link holds the one-time setup code, so it goes to `qr -` on stdin (printf is
# a shell builtin), never into an argument list that `ps` would show.
print_qr() {
    _qargs="--color never"
    [ -t 1 ] && _qargs="--color always"
    # shellcheck disable=SC2086
    printf '%s\n' "$1" | dc_stdin exec -T accession accession-admin qr $_qargs - 2>/dev/null || true
}

# print_setup_link: the setup link with the code of the current start, and its QR code (after
# print_addresses, which sets BEST_URL).
print_setup_link() {
    _code="$(latest_code)"
    say ""
    if [ -n "$_code" ]; then
        SETUP_LINK="$BEST_URL/setup#code=$_code"
        say "Finish setting up: open this link and create your administrator account."
        say "  $SETUP_LINK"
        if [ "$BEST_URL" != "$LOCAL_URL" ]; then
            say "Or scan it with your phone:"
            print_qr "$SETUP_LINK"
        fi
    else
        say "Setup is waiting, but no setup code was found in the log. Get a new one with:"
        say "  $HELPER restart"
    fi
}

# summary MODE: install | update | status | link
summary() {
    detect_addresses
    _state="$(setup_state)"
    _ver="$(installed_version)"
    say ""
    case "$1" in
        install) say "Accession $_ver is installed and running." ;;
        update)
            if [ "$SAME_VERSION" = 1 ]; then say "Accession $_ver is running."
            else say "Accession is now version $_ver and running."; fi ;;
    esac
    print_addresses
    # Docker Desktop: the catalog is not in a folder of the install, so say where it is.
    if [ "$1" = install ] || [ "$1" = update ]; then
        [ -n "$(catalog_volume)" ] && say "  Your catalog:        $(data_place)"
        [ -z "$ROOT_NOTE" ] || { say ""; say "Note: $ROOT_NOTE"; }
    fi
    if [ "$_state" = claimed ]; then
        [ "$1" = link ] && say "" && say "Accession is already set up: sign in at one of the addresses above."
    elif [ "$_state" = pending ]; then
        print_setup_link
    fi
    if [ "$1" = install ] || [ "$1" = update ]; then
        if [ "$TS_HINT" = 1 ] && [ -z "$TS_URL" ]; then
            say "  Tailscale runs here: for a trusted https address, run $HELPER https"
        fi
        if [ "$1" = update ] && [ -n "$OLD_VERSION" ] && [ "$SAME_VERSION" = 0 ] && [ -n "$BACKUP_NAME" ]; then
            say ""
            say "To go back to $OLD_VERSION: $HELPER rollback   (puts $OLD_VERSION back with the backup made"
            say "just before this update; it first keeps a copy of the catalog as it is then, and says how to return to it)"
        fi
        say ""
        say "Next:"
        say "  $HELPER status     health, version and addresses"
        say "  $HELPER update     install the newest release"
        say "  $HELPER backup     make a backup now (into $(tilde "$DIR")/backups)"
    fi
}

# offer_symlink: asked before the summary, so the setup link stays the last thing on screen; no
# answer (or no terminal) means no.
offer_symlink() {
    [ "$INTERACTIVE" = 1 ] || return 0
    _bin="$HOME/.local/bin"
    case ":$PATH:" in *":$_bin:"*) ;; *) return 0 ;; esac
    if [ -e "$_bin/accession" ] || [ -h "$_bin/accession" ]; then return 0; fi
    if ask "Add the 'accession' command to $(tilde "$_bin") so it works from any directory?" n; then
        if mkdir -p "$_bin" 2>/dev/null && ln -s "$DIR/accession" "$_bin/accession" 2>/dev/null; then
            ir_add link "$_bin/accession"
            HELPER=accession
            step "Added: run 'accession help' from anywhere"
        else
            warn "could not add $(tilde "$_bin")/accession; the helper is $(tilde "$DIR")/accession."
        fi
    fi
    return 0
}

# ---------------------------------------------------------------------------------------- usage
usage_install() {
    cat <<'EOF'
Install or update Accession with Docker (no sudo needed).

  curl -fsSL https://github.com/Elemental-Development-Engineering/Accession/releases/latest/download/install.sh | sh
  sh install.sh [options]

Options:
  --dir PATH         install directory (default: ~/accession, or $ACCESSION_DIR): a new or
                     empty one, or an install this installer made (it updates that one). An
                     install made by hand is left alone (docs/deployment.md §2 step 0a moves it)
  --name NAME        the install's name in Docker (its container and Compose project; default:
                     the directory's name). A second install on one computer needs its own.
  --version X        install release X, e.g. 1.0.0 (default: the latest release)
  --bundle DIR       install from a side-loaded bundle (automatic when image.tar.gz is next to
                     this script)
  --port N           http port on this computer (default: the first free one from 8080)
  --https-port N     built-in https port (default: the first free one from 8443)
  --local-only       answer on this computer only (127.0.0.1), not on your network
  --lan              answer on your network again after --local-only
  --tailscale        publish on your tailnet with `tailscale serve` without asking
  --no-tailscale     do not offer Tailscale
  --force            allow installing a release older than the one installed
  --no-backup        update without the backup made first (rollback then cannot undo it)
  --use-existing-data
                     Docker Desktop: use the catalog volume an earlier install of the same
                     name left behind (its directory was deleted or moved)
  -y, --yes          never ask; take the defaults
  -h, --help         this text

Run it again at any time to update: it backs up first (a backup the app keeps until you
remove it) and never touches your data.
EOF
}

usage_helper() {
    cat <<EOF
Manage the Accession install in $(tilde "$DIR").

Usage: $HELPER COMMAND [options]

  status                     health, version, addresses, and the setup link until setup is done
  setup-link                 show the setup link and QR code again (until setup is done)
  update [--version X | --bundle DIR] [--no-backup]
                             install a newer release: backs up first (also when the app is
                             stopped; a backup the app keeps until you remove it), keeps your data
  update --finish | --undo   finish or undo an update that did not finish (status says which)
  rollback                   undo the last update: its version and the backup made before it;
                             Accession stops, then the catalog as it is is kept first (the
                             safety copy)
  rollback --finish | --undo finish or undo a rollback that did not finish (status says which)
  restore NAME               put the catalog from a kept backup (status lists them) or one in
                             backups/ back, with the version installed now; the catalog as it
                             is then is kept first. (Also: restore --finish | --undo)
  backup                     make a full backup now, into backups/
  logs [-f] [--tail N]       show the app's log
  start | stop | restart     start, stop or restart the app
  https [on | off]           publish on your tailnet with Tailscale (trusted HTTPS), or stop
  hosts list | add NAME... | remove NAME...
                             the other addresses the app answers to (Settings → Other addresses)
  doctor                     check the host and the app for problems
  accept-engine              this install's Docker engine changed (Docker reset or reinstalled):
                             use the one docker talks to now (asks you to type accept)
  agent add NAME [--user ACCOUNT]
                             connect an AI agent (with --user: one that runs here as ACCOUNT)
                             (also: agent list | check | access | rotate | remove; see: agent help)
  uninstall [--delete-data]  stop and remove the app (keeps your data and backups unless
                             --delete-data, which asks twice and deletes only what the
                             installer made: accession.record lists it)
  help                       this text

--yes (or -y) after update, rollback, restore, uninstall or agent answers its questions (what
it replaces is still printed); uninstall --delete-data still asks both of its questions, in a
terminal. It manages the install it sits in; --dir PATH (before the command) points it at another.
EOF
}

# HELPER: how to call the helper in printed commands (`accession` when the symlink is on PATH).
# INSTALL_CMD and RERUN: how to run the installer again, the way it was started this time
# (RERUN takes options after it).
set_helper() {
    HELPER="$(qp "$DIR/accession")"
    case ":$PATH:" in *":${HOME:-/nonexistent}/.local/bin:"*)
        if [ -h "$HOME/.local/bin/accession" ] && [ "$(readlink "$HOME/.local/bin/accession")" = "$DIR/accession" ]; then HELPER=accession; fi ;;
    esac
    # FRESH_CMD: the installer itself (options after it), for a new install elsewhere.
    FRESH_CMD="curl -fsSL $REPO_URL/releases/latest/download/install.sh | sh -s --"
    if [ "$AS_HELPER" = 1 ]; then
        INSTALL_CMD="$HELPER update"
        RERUN="$HELPER update"
    elif is_our_script "$SELF"; then
        INSTALL_CMD="sh $SELF_SHOWN"
        RERUN="sh $SELF_SHOWN"
        FRESH_CMD="sh $SELF_SHOWN"
    else
        INSTALL_CMD="curl -fsSL $REPO_URL/releases/latest/download/install.sh | sh"
        RERUN="$FRESH_CMD"
    fi
}

# compose_missing: the install record is here and compose.yaml is not: the helper does nothing
# (Compose would know no app), and says how to put it back.
compose_missing() {
    # shellcheck disable=SC2012  # names only, for a message (newest first)
    _cmb="$(cd "$DIR" 2>/dev/null && ls -t compose.yaml.before-* 2>/dev/null | head -n 1 || true)"
    _cmv=""
    _cmc="$(ir_get container_id)"
    [ -z "$_cmc" ] || _cmv="$(version_of "$(docker inspect -f '{{.Config.Image}}' "$_cmc" 2>/dev/null </dev/null || true)")"
    {
        printf '\nAccession: %s/compose.yaml is missing, so the helper does nothing here (Docker Compose needs that file to know the app; this directory'"'"'s install record is there).\n' "$(tilde "$DIR")"
        printf '  Put it back, from the release of the version this install ran%s:\n' "${_cmv:+ ($_cmv, its container says)}"
        printf '    curl -fsSL %s/releases/download/v%s/compose.yaml -o %s\n' "$REPO_URL" "${_cmv:-VERSION}" "$(qp "$DIR/compose.yaml")"
        printf '    (or copy compose.yaml from that version'"'"'s bundle)\n'
        [ -z "$_cmb" ] || printf '  Or from the copy kept at the last update or rollback (it names the version it was for):\n    cp %s %s\n' "$(qp "$DIR/$_cmb")" "$(qp "$DIR/compose.yaml")"
    } >&2
    exit 1
}

# ---------------------------------------------------------------------- whose directory is it
# check_target: what the install directory is, decided from facts before anything is written.
# Sets KIND: new (missing or empty: a new install goes there) or own (this installer's record is
# there: the install it made). Anything else is refused: a directory without a record is not
# this installer's, whatever it holds (one made by a pre-release installer is named as such).
# backups_writers: of the inventory lines on stdin, the containers with DIR/backups bind-mounted
# (a function: a case inside $(...) trips some shells, macOS's sh among them).
backups_writers() {
    cut -d'|' -f2,6,7 | while IFS='|' read -r _bmn _bmt _bmm; do
        printf '%s\n' "$_bmm" | tr ';' '\n' | while IFS= read -r _bme; do
            case "$_bme" in bind:*) _bms="${_bme#bind:}"; _bms="${_bms#*:}"; [ -d "$_bms" ] && [ "$_bms" -ef "$DIR/backups" ] && printf '%s|%s\n' "${_bmn#/}" "$_bmt" ;; esac
        done
    done
}
KIND=new
check_target() {
    KIND=new
    if have_record; then KIND=own; return 0; fi
    [ -d "$DIR" ] || return 0
    # shellcheck disable=SC2010  # names only
    _ct="$(ls -A "$DIR" 2>/dev/null | grep -vxE '\.DS_Store|\.accession\.lock(\.takeover)?' || true)"
    if [ -z "$_ct" ]; then return 0; fi
    # shellcheck disable=SC2010  # names only
    if [ "$_ct" = backups ] && [ -d "$DIR/backups" ] && [ ! -h "$DIR/backups" ] \
        && [ -z "$(ls -A "$DIR/backups" 2>/dev/null | grep -vxE 'accession-backup-[0-9A-Za-z._-]*\.zip|\.DS_Store' || true)" ]; then
        _bmi="$(inventory)" || die "could not list Docker's containers, so nothing was installed." "docker ps -a"
        _bmo="$(printf '%s\n' "$_bmi" | backups_writers | head -n 1)"
        _bmw="Install into another directory: $RERUN --dir PATH"
        case "${_bmo#*|}" in "" | running | restarting | paused) ;; *) _bmw="It is not running: if you no longer need it, docker rm ${_bmo%%|*} is enough (then run this again); or: $RERUN --dir PATH" ;; esac
        [ -z "$_bmo" ] || die "$(tilde "$DIR")/backups/ is where the container ${_bmo%%|*} writes, so it is not an earlier install's backups; the installer changed nothing." \
            "docker inspect -f '{{range .Mounts}}{{.Source}} {{end}}' ${_bmo%%|*}" "$_bmw"
        step "Keeping $(tilde "$DIR")/backups/ as it is (backups of an earlier install; the installer never deletes it)"
        return 0
    fi
    prerelease_refused
    _hm=""
    for _f in compose.yaml compose.yml docker-compose.yml docker-compose.yaml data; do
        if [ -e "$DIR/$_f" ] || [ -h "$DIR/$_f" ]; then _hm="${_hm:+$_hm, }$_f"; fi
    done
    if [ -n "$_hm" ]; then
        die "$(tilde "$DIR") holds an install made by hand ($_hm), which the installer does not take over; it changed nothing there." \
            "" "Keep running it by hand (docs/deployment.md §2), or move it to an install made by the installer with a backup and a restore: docs/deployment.md §2 step 0a, \"Moving a hand-made install to the installer\"."
    fi
    # shellcheck disable=SC2010  # names only, for a message
    _others="$(ls -A "$DIR" 2>/dev/null | grep -vxE '\.DS_Store|\.accession\.lock(\.takeover)?' | head -n 3 | paste -sd, - | sed 's/,/, /g')"
    _ofd=""
    if [ "$(real_dir "$HOME/accession")" != "$(real_dir "$DIR")" ] && dir_free "$HOME/accession"; then _ofd="$HOME/accession"
    else _ofd="$(free_dir "$DIR" || true)"; fi
    if [ -n "$_ofd" ]; then
        die "$(tilde "$DIR") holds other files ($_others), so the installer leaves it alone." \
            "$RERUN --dir $(qp "$_ofd")${ARG_NAME:+ --name $ARG_NAME}" "Accession needs a directory of its own: a new or empty one."
    fi
    die "$(tilde "$DIR") holds other files ($_others), so the installer leaves it alone." "" "Accession needs a directory of its own: a new or empty one (--dir PATH)."
}
# prerelease_refused: the helper script and the installer's settings in .env, and no record: an
# install made by a pre-release installer. Recognised from those files alone (Docker is not asked,
# nothing is written) and refused, with the way to move it to a new install.
prerelease_refused() {
    have_record && return 0
    is_our_script "$DIR/accession" || return 0
    [ -n "$(env_get COMPOSE_PROJECT_NAME)" ] && [ -n "$(env_get PUID)" ] && [ -n "$(env_get ACCESSION_HTTP_PORT)" ] || return 0
    die "$(tilde "$DIR") holds an install made by a pre-release installer, or this install's record is missing (it has no install record, $RECORD_NAME); this installer and its helper do not change it, so nothing was changed." \
        "" "Move it to a new install with a backup and a restore: docs/deployment.md §2 step 0a, \"An install made by a pre-release installer, or an installer-made install that lost its record\" (it gives the backup command to run there)."
}

# choose_name: NAME, the new install's Compose project (and container) name: --name, else the
# directory's name. Whether anything holds it is refuse_others' to say.
choose_name() {
    if [ -n "$ARG_NAME" ]; then
        valid_name "$ARG_NAME" || die "--name needs a name: lowercase letters, digits, - and _ (2 to 40 of them), like accession-lab." \
            "$RERUN --name accession-lab"
        NAME="$ARG_NAME"
    else
        NAME="$(sanitize_name "$(basename "$DIR")")"
        valid_name "$NAME" || NAME=accession
    fi
    PROJECT="$NAME"
}
# check_record: the record and .env agree on the install's name (a rename is not supported).
check_record() {
    PROJECT="$(ir_get project)"
    valid_name "$PROJECT" || die "the install record $(tilde "$DIR")/$RECORD_NAME names no install, so nothing was changed." "cat $(qp "$DIR/$RECORD_NAME")"
    _en="$(env_get COMPOSE_PROJECT_NAME)"
    if [ -n "$_en" ] && [ "$_en" != "$PROJECT" ]; then
        die "this install is named \"$PROJECT\" (its record), but .env says COMPOSE_PROJECT_NAME=$_en; renaming an install is not supported, so nothing was changed." \
            "sed -i.bak 's/^\\([[:space:]]*\\(export[[:space:]][[:space:]]*\\)\\{0,1\\}\\)COMPOSE_PROJECT_NAME=.*/\\1COMPOSE_PROJECT_NAME=$PROJECT/' $(qp "$DIR/.env")"
    fi
    if [ -n "$ARG_NAME" ] && [ "$ARG_NAME" != "$PROJECT" ]; then
        die "this install is named \"$PROJECT\"; --name cannot rename it." "$RERUN" \
            "(Leave out --name to update it; a second install goes into its own directory: --dir PATH --name $ARG_NAME)"
    fi
    NAME="$PROJECT"
}

# unfinished_install: a first install here was stopped part-way (killed: its record says
# state=installing) - not an install to update. It is checked like any install first (the record,
# the Docker engine, the place, what else uses it); then what it made goes (undo_fresh, from its
# record) and this run installs anew. The backups it kept stay, listed (one whose file is gone is
# dropped); what is left in data/ (a catalog may be in it) stops it.
unfinished_install() {
    check_record
    # A record written before it said its engine lists nothing Docker made (that comes after).
    if [ -n "$(ir_get engine)" ]; then check_engine
    else engine_id || die "Docker did not answer (docker info), so nothing was changed." "docker info"; fi
    check_home write
    refuse_others "the installer"
    _ufdm="$(ir_get dir_made)"
    step "An install here did not finish (it was stopped part-way): what it made goes first, then it installs anew"
    UNDO_KEEP_LOCK=1
    undo_fresh
    UNDO_KEEP_LOCK=0
    set_traps
    if ir_has dir data; then
        die "the unfinished install left files in $(tilde "$DIR")/data (a catalog may be in it), so nothing more was changed." \
            "ls -la $(qp "$DIR/data")" "Move data/ out of $(tilde "$DIR") if you need it (or remove it if you do not), then run this again."
    fi
    [ "$_ufdm" = 1 ] && DIR_MADE=1
    KIND=new
}
unfinished_install_refused() {
    [ "$(ir_get state)" = installing ] || return 0
    die "the install in $(tilde "$DIR") did not finish (it was stopped part-way), so nothing was changed." \
        "$INSTALL_CMD --dir $(qp "$DIR")" "Run the installer again: it removes what the unfinished install made, then installs anew."
}
UNDO_KEEP_LOCK=0
# undo_fresh: a first install that fails or is interrupted before its app is ready is taken away
# again (the exit trap calls this while UNDO is 1): only what the record says this install made,
# each checked against Docker first. A network or volume goes only when Docker said before that
# it was not there, and says now that it is this project's and was created after the run began
# (made_here). Kept archives stay (only a person removes one), and so does the record while
# anything it lists is left.
undo_fresh() {
    UNDO=0
    trap '' INT TERM HUP   # the clean-up itself is not interrupted half-way
    _kept=""
    _cid="$(own_id)"
    if [ -z "$_cid" ]; then
        # Made by `compose up` before it was recorded: this project's, from this directory.
        for _ci in $(docker ps -aq --no-trunc --filter "label=com.docker.compose.project=$PROJECT" 2>/dev/null </dev/null); do
            own_ok "$_ci" && _cid="$_ci" && break
        done
    fi
    if [ -n "$_cid" ] && ! docker rm -f "$_cid" >/dev/null 2>&1 </dev/null; then
        _kept="$_kept; could not remove its container ($_cid): docker rm -f $_cid"
    fi
    _net="$(ir_get network)"
    if [ "$(ir_get network_made)" = 1 ] && [ -n "$_net" ] && made_here network "$_net"; then
        docker network rm "$_net" >/dev/null 2>&1 </dev/null || true
    fi
    _vol="$(catalog_volume)"
    if [ -n "$_vol" ]; then
        _mh=0
        if [ "$(ir_get catalog_made)" = 1 ]; then made_here volume "$_vol" || _mh=$?; else made_here volume "$_vol" || _mh=$?; [ "$_mh" != 0 ] || _mh=2; fi
        case "$_mh" in
            0) docker volume rm "$_vol" >/dev/null 2>&1 </dev/null || _kept="$_kept; could not remove the Docker volume $_vol it made: docker volume rm $_vol" ;;
            1) ;;
            *) _kept="$_kept; kept the Docker volume $_vol, which this run did not make (or Docker did not say)" ;;
        esac
    fi
    for _f in $(ir_all file) $(ir_all copy); do
        case "$_f" in */* | "" | .. | .) continue ;; esac
        rm -f "$DIR/$_f" "$DIR/$_f.new"
        ir_del file "$_f"
        ir_del copy "$_f"
    done
    rm -f "$DIR/compose.yaml.new" "$DIR/.env.example.new" "$DIR/accession.new" "$DIR/.env.tmp.$$"
    kept_prune
    _ka="$(ir_all kept | cut -d'|' -f1 | paste -sd, - | sed 's/,/, /g' || true)"
    [ -z "$_ka" ] || _kept="$_kept; the backups it kept stay in $(tilde "$DIR")/backups ($_ka), listed in the record"
    for _d in $(ir_all dir); do
        case "$_d" in data | backups | agents) rmdir "$DIR/$_d" 2>/dev/null && ir_del dir "$_d" ;; esac
    done
    if [ -z "$(ir_all kept)" ] && [ -z "$(ir_all dir)" ]; then
        rm -f "$DIR/$RECORD_NAME"
    else
        for _k in container_id network network_made catalog_made made_since; do ir_set "$_k" ""; done
    fi
    [ "$UNDO_KEEP_LOCK" = 1 ] && { printf '  The unfinished install was removed%s.\n' "${_kept:-: nothing is left behind}" >&2; return 0; }
    release_lock
    if [ "$DIR_MADE" = 1 ] && ! have_record; then rmdir "$DIR" 2>/dev/null || true; fi
    printf '  The unfinished install was removed again%s.\n' "${_kept:-: nothing is left behind}" >&2
}
# made_here KIND NAME: Docker says the volume or network NAME is there, with this project's
# label, created no earlier than this run began (made_since, by Docker's own clock). Status 1:
# Docker says it is not there; 2: anything else (another's, older, or no clear answer).
made_here() {
    if [ "$1" = volume ]; then _mhf='{{index .Labels "com.docker.compose.project"}}|{{.CreatedAt}}'
    else _mhf='{{index .Labels "com.docker.compose.project"}}|{{.Created}}'; fi
    _mhq=0
    dq "$1" "$1" inspect -f "$_mhf" "$2" || _mhq=$?
    [ "$_mhq" = 0 ] || return "$_mhq"
    _mhs="$(ir_get made_since)"
    _mhc="$(epoch_of "${DQ_OUT#*|}")" || return 2
    [ "${DQ_OUT%%|*}" = "$PROJECT" ] && [ -n "$_mhs" ] && [ "$_mhc" -ge "$_mhs" ] && return 0
    return 2
}

# version_lt A B: A is an older release than B, by semantic-version precedence: X.Y.Z by
# number; a pre-release (X.Y.Z-alpha.1 < -beta.2 < -rc.1 < -rc.10) before its release; pre-release
# identifiers compared one by one, numbers as numbers, words alphabetically, a number before a
# word, and fewer identifiers first when all before are equal (-rc < -rc.1).
version_lt() {
    awk -v a="$1" -v b="$2" '
        function parse(v, o,   n, m, p) {
            sub(/^v/, "", v); sub(/\+.*/, "", v); p = index(v, "-"); o[4] = ""
            if (p) { o[4] = substr(v, p + 1); v = substr(v, 1, p - 1) }
            n = split(v, m, "."); o[1] = m[1] + 0; o[2] = m[2] + 0; o[3] = m[3] + 0
        }
        function cmpid(s, u,   sn, un) {
            sn = (s ~ /^[0-9]+$/); un = (u ~ /^[0-9]+$/)
            if (sn && un) { if (s + 0 < u + 0) return -1; return (s + 0 > u + 0) }
            if (sn) return -1
            if (un) return 1
            if (s < u) return -1
            return (s > u)
        }
        BEGIN {
            parse(a, x); parse(b, y)
            for (i = 1; i <= 3; i++) { if (x[i] < y[i]) exit 0; if (x[i] > y[i]) exit 1 }
            if (x[4] == y[4] || x[4] == "") exit 1
            if (y[4] == "") exit 0
            n = split(x[4], p, "."); m = split(y[4], q, ".")
            for (i = 1; i <= n && i <= m; i++) { c = cmpid(p[i], q[i]); if (c < 0) exit 0; if (c > 0) exit 1 }
            exit !(n < m)
        }'
}

# ---------------------------------------------------------------------- backups the app keeps
# The helper never deletes, moves or prunes a backup archive. Its rollback points are archives
# the app keeps (`accession-admin backup --keep KIND`: named ...-kept-KIND.zip, never pruned by
# retention), recorded as kept=NAME|PATH|KIND|SIZE, PATH where the app wrote it (BACKUP_DIR, or
# the app's fallback in its data when /backups is not writable): taken from the app's answer,
# never guessed. Only the person removes one (status prints the command).
# app_run FILE ARGS: the one way the helper runs accession-admin. FILE empty: in the running app
# when it is up and ready, else in a one-off container of compose.yaml's version; FILE given: in a
# one-off container of that compose file's version. AR_OUT: its stdout (the --json answer);
# AR_ERR: its stderr (Compose's progress lines left out); the status is the app's (75: the
# catalog is in use; 76: refused, nothing changed; 77: a restore did not finish), or 125 when it
# was not run, AR_WHY saying why. A one-off container is made only when that creates nothing and
# downloads nothing (oneoff_ok).
AR_OUT=""
AR_ERR=""
AR_WHY=""
AR_MAKE=0
AR_SOFT=""
app_run() {
    AR_OUT=""
    AR_ERR=""
    AR_WHY=""
    AR_SOFT=""
    _arf="$1"
    shift
    _arx=""
    if [ -z "$_arf" ]; then
        case "$(container_state)" in
            unknown) AR_WHY="Docker did not answer whether Accession runs (docker inspect)"; return 125 ;;
            running) if app_ready; then _arx=1; fi ;;
        esac
        _arf="$DIR/compose.yaml"
    fi
    [ -n "$_arx" ] || oneoff_ok "$_arf" || return 125
    _are="$(mktemp "${TMPDIR:-/tmp}/accession-admin.XXXXXX" 2>/dev/null)" || { AR_WHY="no temporary file could be made (mktemp)"; return 125; }
    _arr=0
    if [ -n "$_arx" ]; then AR_OUT="$(dc exec -T accession accession-admin "$@" 2>"$_are")" || _arr=$?
    else AR_OUT="$(dc_with "$_arf" run --rm --no-deps accession accession-admin "$@" 2>"$_are")" || _arr=$?; fi
    AR_ERR="$(dc_progress_out <"$_are")"
    rm -f "$_are"
    return "$_arr"
}
# oneoff_ok FILE: a one-off container of FILE's version may be made: Docker answers and is the
# engine the install was made with, the catalog is there (its volume, this install's, or data/)
# and backups/ too (Compose would make an empty volume, or Docker an empty folder, in place of a
# missing one), and the image is on this computer and the network there (Compose would download
# the one and make the other). AR_MAKE=1, for a command that starts the app anyway (start,
# restart, update, rollback, restore): the image may be downloaded and the network made. Else
# AR_WHY says what is missing.
oneoff_ok() {
    [ -f "$1" ] || { AR_WHY="$(tilde "$1") is missing"; return 1; }
    engine_id || { AR_WHY="Docker did not answer (docker info)"; return 1; }
    _ooe="$(ir_get engine)"
    [ -z "$_ooe" ] || [ "$_ooe" = "$ENGINE_ID" ] || { AR_WHY="docker talks to another Docker engine ($ENGINE_ID) than this install was made with ($_ooe)"; return 1; }
    _oov="$(catalog_volume)"
    if [ -n "$_oov" ]; then
        _ooq=0
        vol_q "$_oov" || _ooq=$?
        case "$_ooq" in
            0) vol_ours "$_oov" || { AR_WHY="the Docker volume $_oov is not this install's (its Compose project label is \"$VOL_PROJECT\")"; return 1; } ;;
            1) AR_WHY="the catalog's Docker volume $_oov is missing"; return 1 ;;
            *) AR_WHY="Docker did not answer whether the catalog's Docker volume $_oov is there (docker volume inspect)"; return 1 ;;
        esac
    elif [ ! -d "$DIR/data" ]; then
        AR_WHY="$(tilde "$DIR")/data/, the catalog folder, is missing"; return 1
    fi
    [ -d "$DIR/backups" ] || { AR_WHY="$(tilde "$DIR")/backups/ is missing"; return 1; }
    [ "$AR_MAKE" = 1 ] && return 0
    _ooi="$(image_of "$1")"
    _ooq=0
    dq image image inspect "$_ooi" || _ooq=$?
    case "$_ooq" in
        0) ;;
        1) AR_WHY="the image $_ooi is not on this computer"; AR_SOFT=image; return 1 ;;
        *) AR_WHY="Docker did not answer whether the image $_ooi is on this computer (docker image inspect)"; return 1 ;;
    esac
    _oon="$(ir_get network)"
    [ -n "$_oon" ] || _oon="${PROJECT}_default"
    _ooq=0
    dq network network inspect "$_oon" || _ooq=$?
    case "$_ooq" in
        0) return 0 ;;
        1) AR_WHY="the network $_oon is missing (the next start makes it again)"; AR_SOFT=network ;;
        *) AR_WHY="Docker did not answer whether the network $_oon is there (docker network inspect)" ;;
    esac
    return 1
}
# ar_reason: the app's own words for its last answer: the reason in its JSON, else its last
# "error:" line, else its last line on stderr (never the tail of its JSON).
ar_reason() {
    _arw="$(json_str reason "$AR_OUT")"
    [ -n "$_arw" ] || _arw="$(printf '%s\n' "$AR_ERR" | sed -n 's/^error: //p' | tail -n 1)"
    [ -n "$_arw" ] || _arw="$(printf '%s\n' "$AR_ERR" | sed '/^[[:space:]]*$/d' | tail -n 1)"
    printf '%s\n' "${_arw:-it gave no reason}"
}
# journal_gate WHAT [restore]: before WHAT changes anything or asks the app, with the app not up,
# the app's journal is asked. A restore that did not finish (the app read its journal, and it
# says so): only the restore family goes on ("restore": restore NAME, --finish, --undo); all else
# stops, with the way out (never "not running, start it"). Cannot tell (the app cannot read its
# journal, or could not be asked): everything stops, with the reason and what to check.
journal_gate() {
    _jgl=0
    app_live && _jgl=1
    # A command that only asks the app (ask): a live app answers it, by its own journal.
    [ "$_jgl${2:-}" = 1ask ] && return 0
    if ! journal_status; then
        if [ "${2:-}" = ask ] && [ -n "$J_SOFT" ]; then
            { printf '\nAccession: %s needs the app, which is not running, and %s.\n' "$1" "$J_WHY"; soft_way | sed 's/^/  /'; } >&2
            exit 1
        elif [ "${2:-}" = ask ]; then
            { printf '\nAccession: %s did nothing: %s, and until it can tell whether a restore of the catalog was cut off, the app is not asked.\n' "$1" "$J_WHY"
              journal_check | sed 's/^/  /'; } >&2
            exit 1
        fi
        if [ -n "$J_LINE" ]; then _jgw="the helper changes nothing while it cannot tell whether a restore of the catalog was cut off; the way on is the app's own advice"
        else _jgw="and until it can tell whether a restore of the catalog was cut off, nothing that changes the install goes on"; fi
        { printf '\nAccession: %s changed nothing: %s; %s.\n' "$1" "$J_WHY" "$_jgw"
          journal_check | sed 's/^/  /'
          [ -z "$(ir_get op)" ] || op_text; } >&2
        exit 1
    fi
    [ -z "$J_OLD" ] || step "Accession $(installed_version) keeps no restore journal (it is older than the journal), so none was cut off"
    # A live app is not part-restored (it does not start on a catalog that is).
    [ "$_jgl" = 0 ] || return 0
    [ "$J_STATE" = started ] || return 0
    [ "${2:-}" != restore ] || return 0
    _jgs=""
    case "$LOCK_CMD" in start | restart) _jgs="$(stop_looping)" ;; esac
    if [ -n "$(ir_get op)" ]; then
        { printf '\nAccession: %s changed nothing: the catalog is part-restored (%s did not finish), so the app cannot start and runs nothing but a restore.%s ' "$1" "$(journal_who)" "${_jgs:+ $_jgs}"; op_text; } >&2
        exit 1
    fi
    { printf '\nAccession: %s changed nothing: the catalog is part-restored (%s did not finish), so the app cannot start and runs nothing but a restore.%s\n' "$1" "$(journal_who)" "${_jgs:+ $_jgs}"
      restore_way; } >&2
    exit 1
}
# stop_looping: the app's container, when it runs or restarts (a part-restored catalog: it exits
# 77 again and again), is stopped; what Docker then says, in words.
stop_looping() {
    case "$(container_state)" in running | restarting) ;; *) return 0 ;; esac
    _sls="$(own_id)"
    docker stop "$_sls" >/dev/null 2>&1 </dev/null || true
    case "$(container_state)" in
        running | restarting) printf 'Its container keeps restarting: Docker did not stop it (docker stop %s).' "$_sls" ;;
        unknown) printf 'Docker did not say whether its container stopped (docker ps -a).' ;;
        *) printf 'Its container, restarting again and again, is stopped now.' ;;
    esac
}
# journal_check [doctor]: what to do when the journal cannot be told (J_WHY): for a permission
# problem, first this install's own chown, then status; the app's own line when it says why it
# cannot read its journal (doctor shows the app's doctor instead); else what could not be asked,
# and where to look.
journal_check() {
    [ "$J_KIND" != permission ] || printf 'To fix it on this install, run: %s, then: %s status\n' "$(data_chown)" "$HELPER"
    [ -z "$J_LINE" ] || [ "${1:-}" = doctor ] || printf 'The app says: %s\n' "$J_LINE" | pinned
    [ -z "$J_LINE" ] || return 0
    case "$J_WHY" in
        *"volume"*"is missing"*) printf 'If it was removed, restore a backup into a new install: docs/deployment.md §6, "Restore".\n' ;;
        *) [ "${1:-}" = doctor ] || [ "$J_KIND" = permission ] || printf '%s doctor says more.\n' "$HELPER" ;;
    esac
}
# data_chown: the command that gives the catalog's place (data/ or the volume) back to the
# app's user, PUID:PGID from .env.
data_chown() {
    _dcu="$(env_get PUID)"; _dcg="$(env_get PGID)"; _dcu="${_dcu:-1000}:${_dcg:-1000}"
    if [ -n "$(catalog_volume)" ]; then
        printf 'docker run --rm --user 0 --entrypoint chown -v %s:/w %s -R %s /w' "$(catalog_volume)" "$(image_of "$DIR/compose.yaml")" "$_dcu"
    else printf 'sudo chown -R %s %s' "$_dcu" "$(qp "$DIR/data")"; fi
}
# soft_way: the way on when the app could not be asked only because its image or network is
# missing (J_SOFT): the start makes the network; the image, as image_way says.
soft_way() { if [ "$J_SOFT" = image ]; then image_way; else printf 'Start it with: %s start\n' "$HELPER"; fi; }
# update_to VERSION: the update that brings VERSION back, by where this install's image comes from.
update_to() { if [ "$(ir_get image_from)" = bundle ]; then printf 'update --bundle DIR (DIR: the bundle of %s)' "$1"; else printf 'update --version %s' "$1"; fi; }
# image_way: how this install gets its image back, by where it came from (the record's image_from;
# an older record does not say: both ways).
image_way() {
    case "$(ir_get image_from)" in
        registry) printf '%s start downloads it again.\n' "$HELPER" ;;
        bundle) printf 'Load it again from the bundle this version came from: %s update --bundle DIR (or run that bundle'"'"'s install.sh).\n' "$HELPER" ;;
        *) printf 'From a bundle: %s update --bundle DIR (or run that bundle'"'"'s install.sh); from the registry: docker pull %s, then %s start.\n' "$HELPER" "$(image_of "$DIR/compose.yaml")" "$HELPER" ;;
    esac
}
# need_image WHAT: the image compose.yaml names is on this computer, or the install came from the
# registry (the start downloads it). A side-loaded install's (or one whose record does not say)
# is never fetched from the network: refused, with the way back.
need_image() {
    _nii="$(image_of "$DIR/compose.yaml")"
    _niq=0
    dq image image inspect "$_nii" || _niq=$?
    [ "$_niq" = 1 ] && [ "$(ir_get image_from)" != registry ] || return 0
    { printf '\nAccession: %s changed nothing: the image %s is not on this computer (removed, for example by docker image prune), and it is not downloaded for an install that was not downloaded.\n' "$1" "$_nii"
      image_way | sed 's/^/  /'; } >&2
    exit 1
}
# pinned: the app's text, its `docker compose` commands pinned to this install (dc_shown): run
# from anywhere, they reach this install, never the project of the directory they are run in.
pinned() {
    DCS="$(dc_shown)" awk 'BEGIN { d = ENVIRON["DCS"] " " } {
        o = ""; l = $0
        while ((i = index(l, "docker compose ")) > 0) { o = o substr(l, 1, i - 1) d; l = substr(l, i + 15) }
        print o l }'
}
# app_live: the app's container runs and its server answers /readyz. Docker says "running" also
# during the pause before the app exits 75 or 77 (and restarts): never exec into that.
app_ready() { [ "$(http_code "$(local_url)/readyz")" = 200 ]; }
app_live() { [ "$(container_state)" = running ] && app_ready; }
# json_str KEY TEXT / json_num KEY TEXT: a value from the app's `--json` answer (one key a line);
# json_list KEY TEXT: the strings of a list in it, one a line.
# json_str KEY JSON: a top-level string value, unescaped (\" \\ \/; \n, \r and \t as a space, so
# that a value never breaks a line of the record).
json_str() {
    printf '%s\n' "$2" | sed -n "s/^  \"$1\": \"\\(.*\\)\",\\{0,1\\}\$/\\1/p" | head -n 1 | awk '{
        o = ""; s = $0
        while ((i = index(s, "\\")) > 0) {
            c = substr(s, i + 1, 1)
            if (c == "n" || c == "r" || c == "t") c = " "; else if (c != "\"" && c != "\\" && c != "/") c = "\\" c
            o = o substr(s, 1, i - 1) c; s = substr(s, i + 2)
        }
        print o s }'
}
json_num() { printf '%s\n' "$2" | sed -n "s/^  \"$1\": \\([0-9][0-9]*\\),\\{0,1\\}\$/\\1/p" | head -n 1; }
json_val() { printf '%s\n' "$2" | sed -n "s/^  \"$1\": \\([a-z0-9.]*\\),\\{0,1\\}\$/\\1/p" | head -n 1; }
# verify_run PATH [COMPOSE_FILE]: `restore PATH --verify-only --json` by the running app, or a
# one-off container of COMPOSE_FILE's version (or compose.yaml's): VERIFY_OUT (the answer),
# VERIFY_ERR (its words on stderr); status 0 when the archive checks out.
VERIFY_OUT=""
VERIFY_ERR=""
verify_run() {
    _vrc=0
    app_run "${2:-}" restore "$1" --verify-only --json || _vrc=$?
    VERIFY_OUT="$AR_OUT"
    VERIFY_ERR="$AR_ERR"
    [ "$_vrc" != 125 ] || VERIFY_ERR="$AR_WHY"
    [ "$_vrc" = 0 ] && [ "$(json_val verified "$VERIFY_OUT")" = true ]
}
json_list() {
    printf '%s\n' "$2" | awk -v k="  \"$1\": [" '$0 == k { on = 1; next } on && /^  \]/ { exit }
        on && /^    "/ { sub(/^    "/, ""); sub(/",?$/, ""); gsub(/\\"/, "\""); print }'
}
size_text() {
    case "$1" in "" | *[!0-9]*) return 0 ;; esac
    awk -v b="$1" 'BEGIN { if (b < 1024) printf "%d bytes", b; else if (b < 1048576) printf "%.1f KB", b / 1024;
        else if (b < 1073741824) printf "%.1f MB", b / 1048576; else printf "%.1f GB", b / 1073741824 }'
}
# kept_field NAME FIELD: a field (2 path, 3 kind, 4 size) of a recorded kept archive.
kept_field() { ir_all kept | awk -F'|' -v n="$1" -v f="$2" '$1 == n { print $f; exit }'; }
# kept_where NAME: where a kept archive is, in words: the file on this computer when /backups is
# the install's backups/, else the path in the app's container.
kept_where() {
    _kp="$(kept_field "$1" 2)"
    case "$_kp" in
        /backups/*) printf '%s/backups/%s' "$(tilde "$DIR")" "${_kp#/backups/}" ;;
        *) printf '%s (in the app'"'"'s container)' "$_kp" ;;
    esac
    _ks="$(size_text "$(kept_field "$1" 4)")"
    [ -z "$_ks" ] || printf ' (%s)' "$_ks"
    printf '\n'
}
# dc_shown: `docker compose` pinned to this install as dc pins it (project, directory, files, .env),
# for commands printed for the person to run: their shell's COMPOSE_* settings cannot redirect it.
dc_shown() {
    printf 'docker compose -p %s --project-directory %s -f %s' "$PROJECT" "$(qp "$DIR")" "$(qp "$DIR/compose.yaml")"
    for _dso in compose.override.yaml compose.override.yml; do
        if [ -f "$DIR/$_dso" ]; then printf ' -f %s' "$(qp "$DIR/$_dso")"; break; fi
    done
    [ -f "$DIR/.env" ] && printf ' --env-file %s' "$(qp "$DIR/.env")"
    return 0
}
# kept_rm NAME: the one command that removes a kept archive (the person's to run).
kept_rm() {
    _kp="$(kept_field "$1" 2)"
    case "$_kp" in
        /backups/*) printf 'rm %s\n' "$(qp "$DIR/backups/${_kp#/backups/}")" ;;
        *) printf '%s exec accession rm -- %s\n' "$(dc_shown)" "$(qp "$_kp")" ;;
    esac
}
# record_kept OUTPUT KIND: records the archive the app's --json answer names. Sets KEPT_NAME.
KEPT_NAME=""
record_kept() {
    KEPT_NAME="$(json_str name "$1")"
    _kd="$(json_str destination "$1")"
    _kz="$(json_num size_bytes "$1")"
    [ -n "$KEPT_NAME" ] && [ -n "$_kd" ] || return 1
    case "$KEPT_NAME" in *'|'* | */*) return 1 ;; *-kept-*.zip) ;; *) return 1 ;; esac
    case "$_kd" in *'|'*) return 1 ;; esac
    ir_add kept "$KEPT_NAME|$_kd/$KEPT_NAME|$2|${_kz:-0}"
}
# kept_by_op TOKEN [KIND]: records the kept archives the app lists for this operation's token that
# the record does not name (the app kept one, and a signal cut the helper off before the record
# named it, or its answer could not be read), so `status` lists them with how to remove each.
# KEPT_NAME: the one of KIND (any kind without KIND). Status 1 when the app cannot be asked.
kept_by_op() {
    KEPT_NAME=""
    [ -n "$1" ] || return 0
    app_run "" backup --list-kept --json || return 1
    _kbd="$(json_str destination "$AR_OUT")"
    case "$_kbd" in "" | *'|'*) return 1 ;; esac
    _kbl="$(printf '%s\n' "$AR_OUT" | awk -v t="$1" '
        /^    [{]/ { split("", v); next }
        /^      "/ { l = $0; sub(/^ *"/, "", l); k = l; sub(/".*/, "", k); x = l; sub(/^[^:]*: */, "", x); sub(/,$/, "", x); gsub(/^"|"$/, "", x); v[k] = x; next }
        /^    [}]/ { if (v["op"] == t && v["name"] ~ /-kept-.*[.]zip$/ && v["name"] !~ /[|\/]/ && v["kind"] !~ /[|]/) print v["name"] "|" v["kind"] "|" v["size_bytes"] }')"
    while IFS='|' read -r _kbn _kbk _kbz; do
        [ -n "$_kbn" ] || continue
        [ -n "$(kept_field "$_kbn" 1)" ] || ir_add kept "$_kbn|$_kbd/$_kbn|$_kbk|${_kbz:-0}"
    done <<EOF
$_kbl
EOF
    KEPT_NAME="$(printf '%s\n' "$_kbl" | awk -F'|' -v k="${2:-}" 'NF && (k == "" || $2 == k) { print $1; exit }')"
    return 0
}
# make_kept KIND [RUN_FILE] [TOKEN]: a kept archive of the catalog as it is, by the running app,
# or by a one-off container of RUN_FILE's version (a compose file) when given; with TOKEN the app
# returns the one it kept for KIND and TOKEN before, if any, instead of a second. Status 2: there
# is no catalog yet; else the app's exit status (75: the catalog is in use; 76: a restore of it
# did not finish), with its words in KEEP_FAIL.
KEEP_FAIL=""
make_kept() {
    KEEP_FAIL=""
    _mkr=0
    app_run "${2:-}" backup --keep "$1" ${3:+--op "$3"} --json || _mkr=$?
    if [ "$_mkr" = 0 ]; then
        record_kept "$AR_OUT" "$1" && return 0
        # An answer that cannot be read: the archive kept for this token is asked for by it.
        if [ -n "${3:-}" ] && kept_by_op "$3" "$1" && [ -n "$KEPT_NAME" ]; then return 0; fi
        KEEP_FAIL="the app did not say where it wrote the backup"
        return 1
    fi
    if [ "$_mkr" = 125 ]; then KEEP_FAIL="it could not be asked: $AR_WHY"; return 1; fi
    case "$AR_OUT$AR_ERR" in *"catalog.sqlite3 does not exist"*) return 2 ;; esac
    KEEP_FAIL="$(ar_reason)"
    [ "$_mkr" != 2 ] || _mkr=1
    return "$_mkr"
}
# kept_prune: a kept= line whose archive is gone from backups/ (removed by hand) goes; one the app
# wrote elsewhere cannot be looked at from here, and stays listed.
kept_prune() {
    ir_all kept | while IFS= read -r _kl; do
        _kp="$(printf '%s\n' "$_kl" | cut -d'|' -f2)"
        case "$_kp" in /backups/?*) [ -f "$DIR/backups/${_kp#/backups/}" ] || ir_del kept "$_kl" ;; esac
    done
}
keep_fail_lines() { printf '    the app: %s\n' "$KEEP_FAIL" >&2; }

# pre_update_backup: the rollback point, taken by the version that runs before the update, before
# anything changes, as a kept archive. A stopped app is backed up by a one-off container.
BACKUP_NAME=""
pre_update_backup() {
    BACKUP_NAME=""
    if [ "$NO_BACKUP" = 1 ]; then
        step "Updating without a backup (--no-backup): rollback cannot undo this update"
        return 0
    fi
    _pst="$(container_state)"
    if [ "$_pst" = running ] && [ "$(setup_state)" = pending ]; then
        step "No backup needed: setup is not finished, so there is no catalog yet"
        return 0
    fi
    if [ "$_pst" = running ]; then step "Backing up first (writes pause for a moment)"
    else step "Backing up first with $OLD_VERSION (Accession is stopped, so a one-off container does it)"; fi
    _mk=0
    make_kept pre-update || _mk=$?
    if [ "$_mk" = 2 ]; then step "No backup needed: there is no catalog yet"; return 0; fi
    case "$_mk" in
        0) ;;
        "$EXIT_IN_USE") die "the backup before the update was refused: another Accession server or a restore is using this install's catalog ($KEEP_FAIL), so nothing was changed." \
               "$HELPER status" "Wait for it to end (or stop it), then update again." ;;
        "$EXIT_REFUSED" | "$EXIT_PART") die "the app refused the backup before the update ($KEEP_FAIL), so nothing was changed." "$HELPER status" ;;
        *) case "$KEEP_FAIL" in "it could not be asked: "*) die "the backup before the update could not be made: $KEEP_FAIL; nothing was changed." "$HELPER doctor" ;; esac
           die "the backup before the update failed ($KEEP_FAIL), so nothing was changed." "$HELPER doctor" \
               "Fix what it reports (or free some disk space), then update again. (To update without one, knowingly: add --no-backup.)" ;;
    esac
    BACKUP_NAME="$KEPT_NAME"
    step "Backed up first: $(kept_where "$BACKUP_NAME"), kept until you remove it"
}

# adopt_backup: --use-existing-data uses a catalog this install did not make, so it is an update
# of that catalog: a one-off container backs it up first (a kept archive) and this version checks
# that it can open it. A failure stops here; nothing was started.
adopt_backup() {
    [ -n "$ADOPT_VOLUME" ] || return 0
    _same="the catalog in $ADOPT_VOLUME was not changed (the backup only adds its id file and lock directory there)"
    step "Backing up the catalog in $ADOPT_VOLUME first (a one-off container does it)"
    _mk=0
    make_kept pre-update || _mk=$?
    if [ "$_mk" = 2 ]; then step "No backup needed: $ADOPT_VOLUME holds no catalog yet"; return 0; fi
    if [ "$_mk" != 0 ]; then
        keep_fail_lines
        case "$KEEP_FAIL" in *"Permission denied"*)
            die "the catalog in $ADOPT_VOLUME belongs to another user than $PUID:$PGID, the one this install runs as, so it could not be backed up; nothing was started, and $_same." \
                "docker run --rm --user 0 --entrypoint chown -v $ADOPT_VOLUME:/w $NEW_IMAGE -R $PUID:$PGID /w" \
                "(Only if that catalog is yours to take over.) Then run this again." ;;
        esac
        die "the backup of the catalog in $ADOPT_VOLUME failed, so nothing was started, and $_same." \
            "docker volume inspect $ADOPT_VOLUME" "Fix what it reports (often disk space), then run this again."
    fi
    step "Backed up first: $(kept_where "$KEPT_NAME"), kept until you remove it"
    verify_run "$(kept_field "$KEPT_NAME" 2)" "$DIR/compose.yaml" || {
        printf '%s\n' "$VERIFY_ERR" | tail -n 3 | sed 's/^/    /' >&2
        die "the backup of the catalog in $ADOPT_VOLUME does not check out (above), so nothing was started, and $_same." \
            "docker volume inspect $ADOPT_VOLUME"
    }
    case "$(json_val schema_known "$VERIFY_OUT")" in
        true) ;;
        false)
            die "the catalog in $ADOPT_VOLUME was written by a newer Accession than $NEW_VERSION, which cannot open it, so nothing was started, and $_same." \
                "$RERUN${ARG_DIR:+ --dir $(qp "$DIR")} --name $PROJECT --use-existing-data --version VERSION" \
                "(VERSION: the one that last ran it, or newer.)" ;;
        *)
            die "Accession $NEW_VERSION did not say whether it can open the catalog in $ADOPT_VOLUME (its check gave no schema_known), so nothing was started, and $_same." \
                "docker volume inspect $ADOPT_VOLUME" ;;
    esac
    return 0
}

# --------------------------------------------------------------- the operation in progress
# An update, a rollback or a restore writes, before it changes anything, which one it is, the
# step it is at and what it needs to go either way into the record (op_*). Until it clears them
# every command that changes the install (but backup), and the installer, stop and print the two
# ways out; status and doctor show it first. A run that is stopped, killed (even with KILL), or
# cut off by Docker or the computer going down leaves exactly that:
#   update   swap      compose.yaml and .env are being replaced; the new version has not started
#            start     the new version's files are in place; it is starting (it may have migrated
#                      the catalog)
#   rollback, restore  (the one guarded restore: restore_pass; one op_token for all its passes)
#            stop      the app is being stopped (and Docker asked whether it did)
#            safety    a one-off container of the version whose catalog it is keeps a copy of
#                      it (op_safety): once per operation (asked again with the same token, the
#                      app returns the one it made)
#            swap      compose.yaml becomes the copy of the version that restores (op_copy; the one
#                      it replaces is kept as op_return)
#            restore   the app restores op_archive with --op op_token, in a one-off container
#            start     that version, with the restored catalog, is starting
# What a restore did is never guessed: the app's restore journal says it (restore --status, by
# token: none, started, completed). A rollback is a restore of the backup from before the last
# update with the version before it, without migrating (op_nomigrate=1). Undoing a rollback or
# restore that touched the catalog is a restore too (op=restore, op_undo=rollback|restore) of
# its safety copy with its first version, with a token of its own.
# op_begin OP STEP FROM TO BACKUP ARCHIVE COPY [MORE]: the marker, every field in one write (a run
# killed at any moment leaves all of it or none of it), with a fresh op_token; MORE: further
# op_KEY=VALUE lines. op_clear takes all of it away, also in one.
op_begin() {
    _obt="$(od -An -N8 -tx1 /dev/urandom 2>/dev/null | tr -d ' \n')"
    [ -n "$_obt" ] || _obt="$$$(date +%s)"
    op_write "op=$1
op_step=$2
op_since=$(date -u '+%Y-%m-%d %H:%M UTC' 2>/dev/null || echo unknown)
op_from=$3
op_to=$4
op_backup=$5
op_archive=$6
op_copy=$7
op_token=$_obt${8:+
$8}"
}
op_clear() {
    op_write ""
    STOP_NOTE="nothing is left unfinished; $HELPER status shows how Accession is."
}
op_step() { ir_set op_step "$1"; }
# op_text: what is under way, and both ways out, each with what it brings back and what is lost.
op_text() {
    _op="$(ir_get op)"
    _os="$(ir_get op_step)"
    _of="$(ir_get op_from)"
    _ot="$(ir_get op_to)"
    _ob="$(ir_get op_backup)"
    _osf="$(ir_get op_safety)"
    case "$_op:$(ir_get op_undo)" in
        restore:?*) printf 'Undoing the %s (back to %s with the safety copy from %s) did not finish here (since %s; stopped at the step "%s").\n' "$(ir_get op_undo)" "${_ot:-?}" "$(when_text "$_ob")" "$(ir_get op_since)" "$_os" ;;
        restore:*) printf 'Restoring %s into Accession %s did not finish here (since %s; stopped at the step "%s").\n' "$_ob" "${_ot:-?}" "$(ir_get op_since)" "$_os" ;;
        *) printf 'The %s from %s to %s did not finish here (since %s; stopped at the step "%s").\n' "$_op" "${_of:-?}" "${_ot:-?}" "$(ir_get op_since)" "$_os" ;;
    esac
    case "$_op:$_os" in
        update:swap)
            printf '  Finish it:  %s update --finish%s\n' "$HELPER" "$(op_source_hint)"
            printf '              (Accession %s; its files are written again; nothing is lost)\n' "$_ot"
            printf '  Undo it:    %s update --undo\n' "$HELPER"
            printf '              (Accession %s with its catalog as it is: the new version never started; nothing is lost)\n' "$_of" ;;
        update:start)
            printf '  Finish it:  %s update --finish\n' "$HELPER"
            printf '              (starts Accession %s, already in place; nothing is lost)\n' "$_ot"
            if [ -n "$_ob" ]; then
                printf '  Undo it:    %s update --undo\n' "$HELPER"
                printf '              (a rollback: Accession %s with the backup from %s; the catalog as it is then is kept first, a safety copy)\n' "$_of" "$(when_text "$_ob")"
            else
                printf '  Undo it:    not possible: this update was made without a backup (--no-backup).\n'
            fi ;;
        *)
            printf '  Finish it:  %s %s --finish\n' "$HELPER" "$_op"
            printf '              (Accession %s with the catalog from %s%s)\n' "$_ot" "$(when_text "$_ob")" "$(op_kept_note)"
            case "$_osf" in
                -) printf '  Undo it:    only if this restore never touched the catalog (%s %s --undo asks the app):\n' "$HELPER" "$_op"
                   printf '              the catalog it began with was part-restored, so there is no whole copy of it to go back to\n' ;;
                *) printf '  Undo it:    %s %s --undo\n' "$HELPER" "$_op"
                   if [ -z "$_osf" ] || [ "$_osf" = none ]; then
                       printf '              (Accession %s with its catalog as it is, when the app says this restore never touched it)\n' "$_of"
                   else
                       printf '              (Accession %s: with its catalog as it is when the app says this restore never touched it, else\n' "$_of"
                       printf '              with the safety copy from %s, %s)\n' "$(when_text "$_osf")" "$(kept_where "$_osf")"
                   fi ;;
            esac ;;
    esac
}
op_kept_note() {
    _okn="$(ir_get op_safety)"
    case "$_okn" in "" | none | -) ;; *) printf '; the catalog as it was is kept in the safety copy: %s' "$(kept_where "$_okn")" ;; esac
}
op_source_hint() { [ -n "$BUNDLE" ] && printf ' --bundle %s' "$(qp "$BUNDLE")"; return 0; }
# op_guard: a command that changes the install stops while an operation is under way.
op_guard() {
    [ -n "$(ir_get op)" ] || return 0
    { printf '\nAccession: nothing was changed. '; op_text; } >&2
    exit 1
}
# op_kind_check KIND MODE: --finish and --undo act only on an unfinished operation of their kind.
op_kind_check() {
    _ok="$(ir_get op)"
    if [ -z "$_ok" ]; then say "There is nothing unfinished here (no update, rollback or restore was cut off)."; exit 0; fi
    [ "$_ok" = "$1" ] && return 0
    { printf '\nAccession: the unfinished operation here is a %s, so %s %s changed nothing. ' "$_ok" "$1" "$2"; op_text; } >&2
    exit 1
}
# no_answer WHAT: Docker did not answer, or not clearly. That is never taken for an answer: the
# operation stays at its step, with both ways out.
no_answer() {
    { printf '\nAccession: Docker did not answer (%s), so the %s stays where it is and nothing more was changed.\n' "$1" "$(ir_get op)"; op_text; } >&2
    exit 1
}
# journal_status: the app's restore journal (`accession-admin restore --status --json`: it takes no
# lock and needs no database), by the running app or a one-off container of the version
# compose.yaml names. Three
# answers: status 0 with J_STATE none, started (the app read its journal, and it says a restore
# began and did not end) or completed, and J_OP (the token of the restore it is about), J_ARCHIVE,
# J_WARNINGS; or status 1, cannot tell (J_STATE empty), J_WHY saying why: the app cannot read its
# journal (it reports that as started, unreadable), the app could not be asked (oneoff_ok), the
# command failed, or its answer could not be read. Only status 0 with started is part-restored;
# cannot tell is never taken for any answer.
J_STATE=""
J_OP=""
J_ARCHIVE=""
J_WARNINGS=""
J_WHY=""
J_LINE=""
J_KIND=""
J_KEPT=""
J_SOFT=""
J_OLD=""
J_FILE=""
journal_status() {
    J_STATE=""
    J_OP=""
    J_ARCHIVE=""
    J_WARNINGS=""
    J_WHY=""
    J_LINE=""
    J_KIND=""
    J_KEPT=""
    J_SOFT=""
    J_OLD=""
    _jsr=0
    app_run "$J_FILE" restore --status --json || _jsr=$?
    if [ "$_jsr" = 125 ]; then J_WHY="$AR_WHY"; J_SOFT="$AR_SOFT"; return 1; fi
    if [ "$_jsr" = 2 ]; then
        # The app's own usage error: a version older than the journal, which never writes one.
        case "$AR_ERR" in *"error: unrecognized arguments"* | *"error: the following arguments are required"*) J_STATE=none; J_OLD=1; return 0 ;; esac
    fi
    if [ "$_jsr" != 0 ]; then J_WHY="the app could not be asked about its restore journal (restore --status: $(ar_reason))"; return 1; fi
    J_KEPT="$(json_list kept_aside_lines "$AR_OUT")"
    _jsu="$(json_str unreadable "$AR_OUT")"
    if [ "$(json_val readable "$AR_OUT")" = false ] || [ -n "$_jsu" ]; then
        J_WHY="the app cannot read its restore journal${_jsu:+ ($_jsu)}"
        J_KIND="$(json_str unreadable_kind "$AR_OUT")"
        ! app_run "$J_FILE" restore --status || J_LINE="$(printf '%s\n' "$AR_OUT" | awk '/^cannot read the restore journal/ { print; exit }')"
        return 1
    fi
    _jst="$(json_str state "$AR_OUT")"
    case "$_jst" in none | started | completed) ;; *) J_WHY="the app's answer about its restore journal could not be read"; return 1 ;; esac
    J_STATE="$_jst"
    J_OP="$(json_str op "$AR_OUT")"
    J_ARCHIVE="$(json_str archive "$AR_OUT")"
    J_WARNINGS="$(json_list warnings "$AR_OUT")"
    return 0
}
# speaks_contract COMPOSE_FILE: that file's version answers `accession-admin restore --status
# --json` (the restore contract the helper's restores and safety copies rely on); a version older
# than this installer does not.
speaks_contract() {
    app_run "$1" restore --status --json || return 1
    case "$(json_str state "$AR_OUT")" in none | started | completed) return 0 ;; esac
    return 1
}
NO_CONTRACT="does not have the restore steps this installer runs (it does not answer accession-admin restore --status --json: it is older than this installer, or Docker did not answer)"
# journal_who: which restore a started journal is about, in words.
journal_who() {
    if [ -n "$J_ARCHIVE" ]; then printf 'a restore of %s' "$J_ARCHIVE"; else printf 'a restore'; fi
    [ -z "$J_OP" ] || printf ', op %s' "$J_OP"
}
# journal_note: for status, with the app not up: what the app's journal says when it stands in
# the way: a restore that did not finish (not the unfinished operation's own), with the way out;
# or that it cannot be told, and why. Status 1: nothing to say.
journal_note() {
    if ! journal_status; then
        if [ -n "$J_SOFT" ]; then
            say "  Restore journal:     not asked: $J_WHY"
            [ "$J_SOFT" = image ] || return 1
            image_way | sed 's/^/                       /'
            return 0
        fi
        say "  Restore journal:     cannot tell whether a restore was cut off: $J_WHY"
        journal_check | sed 's/^/                       /'
        return 0
    fi
    kept_aside_note
    [ "$J_STATE" = started ] || return 1
    if [ -n "$(ir_get op)" ]; then
        [ "$J_OP" != "$(ir_get op_token)" ] || return 1
        say "  Also:                the app's journal says the catalog is part-restored by another restore ($(journal_who), which began and did not finish)."
        return 0
    fi
    say "  Unfinished restore:  the catalog is part-restored ($(journal_who) began and did not finish);"
    say "                       Accession will not start until a whole backup is restored."
    restore_way
    return 0
}
# kept_aside_note: the catalogs a restore that took over an unfinished one kept aside (the app's
# lines, each with the command that deletes it), from the last journal_status.
kept_aside_note() {
    [ -n "$J_KEPT" ] || return 0
    say "  Kept aside:          catalogs a restore set aside and kept (delete each once you no longer need it):"
    printf '%s\n' "$J_KEPT" | pinned | sed 's/^/                       /'
}
# restore_way: the way out of a part-restored catalog: a restore of a whole backup.
restore_way() {
    say "  Restore one with:    $HELPER restore NAME"
    # shellcheck disable=SC2012  # names only, for a message (newest first)
    _prb="$(cd "$DIR/backups" 2>/dev/null && ls -t -- *.zip 2>/dev/null | head -n 5 || true)"
    if [ -n "$_prb" ]; then printf '%s\n' "$_prb" | sed 's/^/                       NAME: /'
    else say "                       (backups/ holds none: copy an archive there first)"; fi
}

# ----------------------------------------------------------------------- the guarded restore
# restore_pass [1]: the one place that restores a catalog (a rollback, its --finish and --undo,
# update --undo, `accession restore`): the steps from images to start, each written to the marker
# first and each safe to run again (`--finish` runs them all again: the app makes the safety copy
# and the restore once per token). 1: this operation's first pass, begun on a whole catalog that
# no restore of it has touched (a signal before the restore then puts back what was changed).
# The archive was checked and the person said yes before it is called.
RP_FIRST=0
RP_WARN=""
RP_ERR=""
RP_ASIDE=""
RB_INTERRUPTED=""
RESTORE_RC=0
restore_pass() {
    RP_FIRST="${1:-0}"
    rollback_traps
    rp_images
    rp_stop
    rp_safety
    rp_swap
    rp_restore
    rp_start
}
# rp_images: the images this pass runs (the restoring version's, and the one whose catalog it is)
# are on this computer, else downloaded; asked before anything is stopped.
rp_images() {
    _rpc="$(ir_get op_copy)"
    _rpr="$(ir_get op_return)"
    for _rpf in "${_rpc:+$DIR/$_rpc}" "${_rpr:+$DIR/$_rpr}" "$DIR/compose.yaml"; do
        [ -n "$_rpf" ] && [ -f "$_rpf" ] || continue
        _rpi="$(image_of "$_rpf")"
        _rpq=0
        dq image image inspect "$_rpi" || _rpq=$?
        [ "$_rpq" = 0 ] && continue
        if [ "$_rpq" = 1 ]; then
            step "Downloading the image $(version_of "$_rpi") (it is not on this computer)"
            docker pull -q "$_rpi" >/dev/null 2>&1 </dev/null && continue
        fi
        _rpw="the image $_rpi is not on this computer and could not be downloaded"
        [ "$_rpq" = 2 ] && _rpw="Docker did not answer whether the image $_rpi is on this computer (docker image inspect)"
        if [ "$RP_FIRST" = 1 ]; then
            op_clear
            die "$_rpw, so nothing was changed." "docker pull $_rpi" "(Or load that version's bundle: docker load -i .../image.tar.gz.) Then run this again."
        fi
        { printf '\nAccession: %s, so nothing more was changed. Get it (docker pull %s, or docker load -i a bundle'"'"'s image.tar.gz), then:\n' "$_rpw" "$_rpi"; op_text; } >&2
        exit 1
    done
    [ "$RP_FIRST" = 1 ] || return 0
    # The version that restores, and the one that keeps the safety copy (this one), each answer
    # the restore contract; asked before anything is stopped.
    for _rpf in "${_rpc:+$DIR/$_rpc}" "$DIR/compose.yaml"; do
        [ -n "$_rpf" ] && [ -f "$_rpf" ] || continue
        speaks_contract "$_rpf" && continue
        op_clear
        die "Accession $(version_of "$(image_of "$_rpf")") $NO_CONTRACT, so nothing was changed: $(installed_version) keeps running." \
            "" "To restore with that version by hand: docs/deployment.md §6, \"Restore\"."
    done
}
# rp_stop: the app (the recorded container, when it is this install's) is stopped, and Docker
# must then say that no container of this install runs.
rp_stop() {
    op_step stop
    _sid="$(own_id)"
    if [ -n "$_sid" ]; then
        step "Stopping Accession"
        docker stop "$_sid" >/dev/null 2>&1 </dev/null || true
    fi
    _asi="$(inventory)" || no_answer "whether Accession has stopped: docker ps"
    _run="$(printf '%s\n' "$_asi" | awk -F'|' -v c="$(ir_get container_id)" -v p="$PROJECT" \
        '$1 != "" && ($1 == c || $3 == p) && ($6 == "running" || $6 == "restarting" || $6 == "paused") { print $2 " is " $6 }')"
    [ -z "$_run" ] && return 0
    { printf '\nAccession: Docker did not stop Accession (%s), so nothing was restored.\n' "$(printf '%s' "$_run" | head -n 1)"; op_text; } >&2
    exit 1
}
# rp_safety: with the app stopped, a one-off container of the version whose catalog it is (the
# one this operation began with: op_return once compose.yaml was swapped) keeps the catalog as it
# is, once per operation (op_safety: a kept archive's name, none when there was no catalog, - when
# the catalog was part-restored when this began: no copy of that).
rp_safety() {
    op_step safety
    _rso="$(ir_get op_safety)"
    if [ "$_rso" = - ]; then
        # No copy could be made on an earlier pass (the catalog was part-restored then). Never
        # carried forward: the journal is asked again. When no restore of this operation has
        # touched the catalog and none left it part-restored, it is whole: the copy is made now.
        if ! journal_status; then
            { printf '\nAccession: %s, so whether the catalog is whole (and a safety copy can be made) cannot be told; nothing more was changed.\n' "$J_WHY"
              journal_check | sed 's/^/  /'; op_text; } >&2
            exit 1
        fi
        case "$J_STATE:$J_OP" in started:* | *:"$(ir_get op_token)") return 0 ;; esac
        ir_set op_safety ""
        _rso=""
    fi
    [ -z "$_rso" ] || return 0
    _rt="$(ir_get op_return)"
    if [ -n "$_rt" ] && [ -f "$DIR/$_rt" ]; then _sf="$DIR/$_rt"; else _sf="$DIR/compose.yaml"; fi
    _kind=pre-rollback
    [ "$(ir_get op)" = restore ] && _kind=pre-restore
    _rsj=0
    journal_status && [ "$J_STATE" = started ] && _rsj=1
    [ "$_rsj" = 1 ] || step "Keeping a copy of the catalog as it is now (the safety copy; a one-off container makes it)"
    _mk=0
    make_kept "$_kind" "$_sf" "$(ir_get op_token)" || _mk=$?
    case "$_mk" in
        0) ir_set op_safety "$KEPT_NAME"
           step "Safety copy: $(kept_where "$KEPT_NAME"), kept until you remove it" ;;
        2) ir_set op_safety none
           step "No safety copy needed: there is no catalog yet" ;;
        "$EXIT_IN_USE")
           { printf '\nAccession: no safety copy was made: another Accession server or a restore is using this install'"'"'s catalog (wait for it to end, or stop it), so nothing was restored; Accession is stopped.\n'; op_text; } >&2
           exit 1 ;;
        "$EXIT_REFUSED")
           # Without a copy only when the app read its journal and it says a restore began and
           # did not end: the catalog is part-restored, and the restore (confirmed) makes it
           # whole. Any other refusal stops here.
           if ! journal_status; then
               { printf '\nAccession: no safety copy was made (the app refused: %s), and %s, so nothing was restored; Accession is stopped.\n' "$KEEP_FAIL" "$J_WHY"
                 journal_check | sed 's/^/  /'; op_text; } >&2
               exit 1
           fi
           if [ "$J_STATE" = started ]; then
               ir_set op_safety -
               step "No safety copy: the catalog is already part-restored ($(journal_who) did not finish), and no safety copy can be made of a part-restored catalog; whatever was set aside before that restore is kept, in the folder(s) listed after this restore"
               return 0
           fi
           keep_fail_lines
           safety_not_made "$_mk" "$_sf" ;;
        *) keep_fail_lines
           safety_not_made "$_mk" "$_sf" ;;
    esac
}
# safety_not_made STATUS COMPOSE_FILE: the safety copy could not be made. Nothing of this
# operation has changed but the stop (the swap and the restore come after it): the app starts
# again as it was, and the marker goes.
safety_not_made() {
    _snn=""
    case "$KEEP_FAIL" in *disk_full*) _snn="$(space_note "$2")" ;; esac
    _sno="$(ir_get op)"
    rp_put_back
    op_clear
    set_traps
    compose_up
    wait_ready
    {
        printf '\nAccession: nothing was changed: the safety copy of the catalog could not be made (exit status %s; the app'"'"'s words are above), so the %s did not begin. Accession %s is running again, as it was.\n' "$1" "$_sno" "$(installed_version)"
        [ -z "$_snn" ] || printf '  %s\n' "$_snn"
        printf '  Then run this again.\n'
    } >&2
    exit 1
}
# space_note COMPOSE_FILE: how much a backup of the catalog needs, and what backups/ has.
space_note() {
    _sne=""
    ! app_run "$1" backup --dry-run --json || _sne="$(json_num estimated_bytes "$AR_OUT")"
    _snf="$(df -Pk "$DIR/backups" 2>/dev/null | awk 'NR==2 {print $4}')"
    case "$_snf" in "" | *[!0-9]*) _snf="" ;; esac
    printf 'A backup of this catalog needs about %s (before compression); backups/ has %s free, and the kept backups take %s (%s status lists them, with how to remove each).' \
        "$([ -n "$_sne" ] && printf '%s MB' $(((_sne + 1048575) / 1048576)) || printf 'as much as the catalog and photos')" \
        "$([ -n "$_snf" ] && printf '%s MB' $((_snf / 1024)) || printf 'an unknown amount')" "$(kept_total)" "$HELPER"
}
# kept_kb: the KB the kept archives in backups/ take; kept_total: that in words.
kept_kb() {
    _ktk=0
    for _ktn in $(ir_all kept | cut -d'|' -f1); do
        _ktp="$(kept_field "$_ktn" 2)"
        case "$_ktp" in /backups/*) _ktp="$DIR/backups/${_ktp#/backups/}" ;; *) continue ;; esac
        [ -f "$_ktp" ] || continue
        _ktb="$(wc -c <"$_ktp" 2>/dev/null | tr -d ' ')"
        case "$_ktb" in "" | *[!0-9]*) continue ;; esac
        _ktk=$((_ktk + (_ktb + 1023) / 1024))
    done
    printf '%s\n' "$_ktk"
}
kept_total() { printf '%s MB' $((($(kept_kb) + 1023) / 1024)); }
# kept_gone NAME: a kept archive the record lists in backups/ that is not there any more.
kept_gone() {
    _kgp="$(kept_field "$1" 2)"
    case "$_kgp" in /backups/*) [ ! -f "$DIR/backups/${_kgp#/backups/}" ] ;; *) return 1 ;; esac
}
# kept_space: KEPT_SPACE, the kept archives' size next to the free space in backups/ (empty when
# there are none); KEPT_TIGHT=1 when they take more than the space left.
KEPT_SPACE=""
KEPT_TIGHT=0
kept_space() {
    KEPT_SPACE=""
    KEPT_TIGHT=0
    [ -n "$(ir_all kept)" ] || return 0
    _ksk="$(kept_kb)"
    _ksf="$(df -Pk "$DIR/backups" 2>/dev/null | awk 'NR==2 {print $4}')"
    case "$_ksf" in "" | *[!0-9]*) KEPT_SPACE="kept backups take $(((_ksk + 1023) / 1024)) MB"; return 0 ;; esac
    KEPT_SPACE="kept backups take $(((_ksk + 1023) / 1024)) MB; $((_ksf / 1024)) MB free in backups/"
    if [ "$_ksk" -ge "$_ksf" ]; then
        KEPT_TIGHT=1
        KEPT_SPACE="$KEPT_SPACE: more than the space left, so the backup before the next update may not fit (remove the kept ones you do not need; $HELPER status lists them with how)"
    fi
    return 0
}
# rp_swap: compose.yaml becomes the restoring version's (op_copy); the one it replaces is kept.
rp_swap() {
    op_step swap
    _pc="$(ir_get op_copy)"
    [ -n "$_pc" ] || return 0
    if [ -z "$(ir_get op_return)" ]; then
        keep_compose_copy "$(ir_get op_from)"
        ir_set op_return "$COPY"
    fi
    if [ ! -f "$DIR/$_pc" ]; then
        { printf '\nAccession: the copy of compose.yaml for %s (%s) is gone, so nothing was restored.\n' "$(ir_get op_to)" "$_pc"; op_text; } >&2
        exit 1
    fi
    put_compose "$_pc"
}
# put_compose COPY: compose.yaml becomes COPY's content (0644, in one rename). A failure stops
# here, the marker as it is.
put_compose() {
    if cp "$DIR/$1" "$DIR/compose.yaml.new" && chmod 0644 "$DIR/compose.yaml.new" && mv "$DIR/compose.yaml.new" "$DIR/compose.yaml"; then return 0; fi
    rm -f "$DIR/compose.yaml.new" 2>/dev/null || true
    { printf '\nAccession: could not write compose.yaml from %s (a full disk, or permissions), so nothing more was changed.\n' "$1"; [ -z "$(ir_get op)" ] || op_text; } >&2
    exit 1
}
# rp_put_back: compose.yaml as it was before this operation's swap (when the swap got that far).
rp_put_back() {
    _rbc="$(ir_get op_return)"
    if [ -n "$_rbc" ] && [ -f "$DIR/$_rbc" ]; then
        put_compose "$_rbc"
        drop_copy "$_rbc"
    fi
    return 0
}
# rp_restore: the archive, by the version compose.yaml names now, in a one-off container in the
# foreground, with the operation's token. Its exit status says what happened: 0 completed (with
# the archive's own warnings, if any), 75 the catalog is in use; anything else is the journal's to
# explain (rp_journal).
rp_restore() {
    op_step restore
    step "Restoring $(ir_get op_backup) with Accession $(ir_get op_to) (this can take a minute)"
    set -- --force --op "$(ir_get op_token)" --json
    [ "$(ir_get op_nomigrate)" = 1 ] && set -- --no-migrate "$@"
    RESTORE_RC=0
    app_run "$DIR/compose.yaml" restore "$(ir_get op_archive)" "$@" || RESTORE_RC=$?
    RP_ERR="$AR_ERR"
    [ "$RESTORE_RC" != 125 ] || RP_ERR="it could not be run: $AR_WHY"
    RP_ASIDE="$(json_list kept_aside_lines "$AR_OUT")"
    case "$RESTORE_RC" in
        0) rp_done "$(json_list warnings "$AR_OUT")" ;;
        "$EXIT_IN_USE") catalog_in_use restore ;;
        *) rp_journal ;;
    esac
}
# rp_done WARNINGS: the restore completed; what the archive itself declared missing or damaged is
# said (a warning, not a failure). A signal meanwhile stops here, at the start step.
rp_done() {
    RP_WARN="$1"
    op_step start
    [ -n "$RB_INTERRUPTED" ] || return 0
    trap - INT TERM HUP
    { printf '\nStopped once the restore had finished. '; op_text; } >&4 || true
    exit "$(signal_status "$RB_INTERRUPTED")"
}
# rp_journal: the restore did not say "completed" (76 refused, 77 incomplete, or anything else):
# what it did is the journal's to say, never guessed.
rp_journal() {
    [ -z "$RP_ERR" ] || printf '%s\n' "$RP_ERR" | tail -n 5 | sed 's/^/    /' >&2
    _rtk="$(ir_get op_token)"
    _rbe="the restore ended with exit status $RESTORE_RC"
    if ! journal_status; then
        { printf '\nAccession: %s, and what it did cannot be told (%s), so Accession was not started and nothing more was changed.\n' "$_rbe" "$J_WHY"; op_text; } >&2
        rp_exit
    fi
    # Completed, and gone before it said so: the journal keeps the archive's own warnings.
    if [ "$J_OP" = "$_rtk" ] && [ "$J_STATE" = completed ]; then RP_ASIDE="$J_KEPT"; rp_done "$J_WARNINGS"; return 0; fi
    if [ "$J_OP" = "$_rtk" ]; then
        { printf '\nAccession: %s, and the app'"'"'s journal says it began to change the catalog: the catalog is part-restored, and Accession was not started (it will not start until this restore is finished or undone).\n' "$_rbe"; op_text; } >&2
        rp_exit
    fi
    if [ "$J_STATE" = started ]; then
        # Not this operation's restore, but an earlier one (an undone operation's) left the
        # catalog part-restored: the marker stays, so that --finish can still make it whole.
        { printf '\nAccession: %s, and the app'"'"'s journal says the catalog is part-restored (%s did not finish), so Accession was not started.\n' "$_rbe" "$(journal_who)"; op_text; } >&2
        rp_exit
    fi
    # The journal says this operation's restore never touched the catalog, which is whole: the
    # version it began with starts again, as it was.
    rp_put_back
    _f="$(ir_get op_from)"
    _kn="$(op_kept_note)"
    _ksf="$(ir_get op_safety)"
    op_clear
    if [ -z "$RB_INTERRUPTED" ]; then
        set_traps
        compose_up
        wait_ready
        _rbs="running again"
    else
        _rbs="in place, stopped (start it with: $HELPER start)"
    fi
    {
        printf '\nAccession: nothing was restored and nothing was changed (%s, and the app'"'"'s journal says it never touched the catalog): Accession %s is %s, with its catalog as it was.\n' "$_rbe" "$_f" "$_rbs"
        [ -z "$_kn" ] || printf '  The safety copy made first was not needed; it stays kept: %s\n' "$(kept_where "$_ksf")"
    } >&4
    rp_exit
}
rp_exit() { [ -z "$RB_INTERRUPTED" ] || exit "$(signal_status "$RB_INTERRUPTED")"; exit 1; }
# rp_start: the restoring version starts with the restored catalog; then the record says what the
# way back is now, and the marker goes.
rp_start() {
    op_step start
    set_traps_after_rollback
    compose_up
    wait_ready
    _o="$(ir_get op)"
    _u="$(ir_get op_undo)"
    _f="$(ir_get op_from)"
    _t="$(ir_get op_to)"
    _b="$(ir_get op_backup)"
    _s="$(ir_get op_safety)"
    case "$_s" in none | -) _s="" ;; esac
    if [ "$_o" = rollback ]; then
        # The update is undone: its copies go; the way back to the catalog as it was is the safety copy.
        drop_copy "$(ir_get op_return)"
        drop_copy "$(ir_get previous_copy)"
        ir_set previous_version ""
        ir_set previous_copy ""
        ir_set previous_backup ""
        ir_set return_version "$_f"
        ir_set return_backup "$_s"
    else
        drop_copy "$(ir_get op_return)"
        [ "$(ir_get op_copy)" = "$(ir_get previous_copy)" ] || drop_copy "$(ir_get op_copy)"
    fi
    op_clear
    [ -n "$TS_URL" ] && { ts_allow add "$TS_URL" || warn "could not add $(ts_name "$TS_URL") to the app's other addresses: add it under Settings → Other addresses."; }
    say ""
    case "$_o:$_u" in
        rollback:*)
            say "Accession $_t is back, with the catalog as it was in $_b."
            if [ -n "$_s" ]; then
                say "The catalog as it was with $_f is in $(kept_where "$_s"), kept until you remove it."
                say "To return to it: $HELPER $(update_to "$_f"), then: $HELPER restore $_s"
            fi
            say "Each agent needs a new secret now: $HELPER agent rotate NAME (see: $HELPER agent list)."
            say "The helper stays the newer one ($_f): it works with $_t." ;;
        restore:?*)
            say "The $_u was undone: Accession $_t is running with the catalog from the safety copy ($(when_text "$_b"))."
            [ -z "$_s" ] || say "The catalog as it was just before (with $_f) is kept: $(kept_where "$_s"), until you remove it." ;;
        *)
            say "Accession $_t is running with the catalog from $_b ($(when_text "$_b"))."
            if [ -n "$_s" ]; then
                say "The catalog as it was just before is kept: $(kept_where "$_s"), until you remove it."
                if [ "$_f" = "$_t" ]; then say "To go back to it: $HELPER restore $_s"
                else say "To go back to it: $HELPER $(update_to "$_f"), then: $HELPER restore $_s"; fi
            fi ;;
    esac
    if [ -n "$RP_WARN" ]; then
        say "The restore declared these problems in the archive itself (the rest of the catalog is restored):"
        printf '%s\n' "$RP_WARN" | sed 's/^/  - /'
    fi
    if [ -n "$RP_ASIDE" ]; then
        say "What was set aside before the interrupted restore is kept (delete each once you no longer need it):"
        printf '%s\n' "$RP_ASIDE" | pinned | sed 's/^/  - /'
    fi
    return 0
}
# op_resume finish|undo: the two ways out of an unfinished rollback or restore. Finishing runs
# every step again. Undoing asks the app's journal: when this operation's restore never touched
# the catalog, compose.yaml goes back and that version starts; when it did, the safety copy is
# restored with the version the operation began with (a guarded restore with its own token),
# after a safety copy of the catalog as it is then only when the journal says it is whole.
op_resume() {
    op_kind_check "$CMD_NAME" "--$1"
    if [ "$1" = finish ]; then restore_pass; return 0; fi
    rollback_traps
    _ro="$(ir_get op)"
    journal_status || { { printf '\nAccession: what the restore did cannot be told (%s), so nothing was changed.\n' "$J_WHY"; journal_check | sed 's/^/  /'; op_text; } >&2; exit 1; }
    if [ "$J_STATE" = started ] && [ "$J_OP" != "$(ir_get op_token)" ]; then
        { printf '\nAccession: the app'"'"'s journal says the catalog is part-restored (%s did not finish), and that is not this %s'"'"'s restore, so undoing this %s cannot make it whole; nothing was changed. Finish it instead: that restores a whole backup. ' "$(journal_who)" "$_ro" "$_ro"; op_text; } >&2
        exit 1
    fi
    if [ "$J_OP" != "$(ir_get op_token)" ]; then
        rp_put_back
        [ -n "$(ir_get op_safety)" ] || kept_by_op "$(ir_get op_token)" || true
        _f="$(ir_get op_from)"
        _kn="$(op_kept_note)"
        op_clear
        set_traps_after_rollback
        compose_up
        wait_ready
        say "The $_ro was undone: Accession $_f is running with its catalog as it was (the app's journal says this $_ro never touched it)."
        [ -z "$_kn" ] || say "${_kn#; }."
        return 0
    fi
    _us="$(ir_get op_safety)"
    case "$_us" in
        "" | none | -)
            { printf '\nAccession: this %s began to change the catalog, and there is no copy of it from before (' "$_ro"
              [ "$_us" = none ] && printf 'there was no catalog then' || printf 'it was part-restored then'
              printf '), so it can only be finished; nothing was changed. '; op_text; } >&2
            exit 1 ;;
    esac
    _ret="$(ir_get op_return)"
    if [ -n "$(ir_get op_copy)" ] && { [ -z "$_ret" ] || [ ! -f "$DIR/$_ret" ]; }; then
        { printf '\nAccession: the copy of compose.yaml from before the %s (%s) is gone, so it cannot be undone here.\n' "$_ro" "${_ret:-not recorded}"; op_text; } >&2
        exit 1
    fi
    verify_archive "$(kept_field "$_us" 2)" "$_us" "${_ret:+$DIR/$_ret}"
    _uw=""
    [ "$J_STATE" = completed ] || _uw="
op_safety=-"
    op_begin restore stop "$(ir_get op_to)" "$(ir_get op_from)" "$_us" "$(kept_field "$_us" 2)" "$_ret" "op_undo=$_ro$_uw"
    restore_pass
}
# verify_archive PATH NAME [COMPOSE_FILE]: the archive checks out (by the running app, or a
# one-off container of COMPOSE_FILE's version), else nothing happens.
verify_archive() {
    step "Checking the backup $2"
    _vwhy="does not check out (above)"
    if [ -n "$1" ] && verify_run "$1" "${3:-}"; then
        case "$(json_val schema_known "$VERIFY_OUT")" in
            true) return 0 ;;
            false) _vwhy="was written by a newer Accession than the version that would restore it, which cannot open it" ;;
            *) _vwhy="checks out, but the version that would restore it did not say whether it can open it (no schema_known in its answer)" ;;
        esac
    fi
    printf '%s\n' "$VERIFY_ERR" | tail -n 3 | sed 's/^/    /' >&2
    if [ -n "$(ir_get op)" ]; then
        { printf '\nAccession: the backup %s %s, so nothing more was changed.\n' "$2" "$_vwhy"; op_text; } >&2
        exit 1
    fi
    _vst="Accession is as it was"
    app_live && _vst="$(installed_version) keeps running with its catalog"
    die "the backup $2 $_vwhy, so nothing was changed: $_vst." \
        "ls -l $(qp "$DIR/backups")" "To restore another backup by hand: docs/deployment.md §6, \"Restore\"."
}

# ------------------------------------------------------------------------------------ update
# update_swap: the new release's files replace the old ones (a copy of compose.yaml was kept
# first, as the way back), under the operation marker.
update_swap() {
    op_step swap
    write_env
    install_files
}
update_start() {
    op_step start
    # The way back from here on: rollback (its copy, and its backup when there is one). The way
    # back from an earlier rollback is not one any more (its kept archive stays listed).
    ir_set previous_version "$(ir_get op_from)"
    _oldcopy="$(ir_get previous_copy)"
    ir_set previous_copy "$(ir_get op_copy)"
    ir_set previous_backup "$(ir_get op_backup)"
    ir_set return_version ""
    ir_set return_backup ""
    if [ -n "$_oldcopy" ] && [ "$_oldcopy" != "$(ir_get op_copy)" ]; then drop_copy "$_oldcopy"; fi
    STOP_NOTE="the update was interrupted while Accession $(ir_get op_to) starts: $HELPER update --finish continues it ($HELPER update --undo goes back)."
    compose_up
    wait_ready
    op_clear
}
# update_undo: an unfinished update is undone: at swap the old files go back (the new version
# never ran); at start it becomes a rollback (the marker turns into it in one write).
update_undo() {
    case "$(ir_get op_step)" in
        swap)
            _uc="$(ir_get op_copy)"
            if [ -z "$_uc" ] || [ ! -f "$DIR/$_uc" ]; then
                { printf '\nAccession: the copy of compose.yaml from before the update (%s) is gone, so the update cannot be undone; nothing was changed.\n' "${_uc:-not recorded}"; op_text; } >&2
                exit 1
            fi
            put_compose "$_uc"
            _from="$(ir_get op_from)"
            op_clear
            drop_copy "$_uc"
            compose_up
            wait_ready
            say "The update was undone: Accession $_from is running with its catalog as it was." ;;
        *)
            _ubk="$(ir_get op_backup)"
            [ -n "$_ubk" ] || { { printf '\nAccession: '; op_text; } >&2; exit 1; }
            verify_archive "$(kept_field "$_ubk" 2)" "$_ubk" ""
            op_begin rollback stop "$(ir_get op_to)" "$(ir_get op_from)" "$_ubk" "$(kept_field "$_ubk" 2)" "$(ir_get op_copy)" "op_nomigrate=1"
            restore_pass ;;
    esac
}

# ---------------------------------------------------------------------------------- rollback
# rollback: undoes the last update. The version before it comes back with the backup the update
# made first, restored without migrating (an older version cannot open a newer schema, and a
# schema downgrade does not exist: docs/deployment.md §5). That backup is checked and the person
# says yes; then the app stops, the catalog as it is then is kept (the safety copy), and only
# then is anything restored (restore_pass).
when_text() {
    _ws="$(printf '%s\n' "$1" | sed -n 's/^accession-backup-\([0-9]\{8\}T[0-9]\{6\}Z\).*/\1/p')"
    [ -n "$_ws" ] || return 0
    _now="$(date -u +%Y%m%dT%H%M%SZ 2>/dev/null || true)"
    awk -v a="$_ws" -v b="$_now" '
        function days(y, m, d) { if (m <= 2) { y--; m += 12 } return 365 * y + int(y / 4) - int(y / 100) + int(y / 400) + int((153 * (m - 3) + 2) / 5) + d }
        function secs(s) { return days(substr(s, 1, 4) + 0, substr(s, 5, 2) + 0, substr(s, 7, 2) + 0) * 86400 + substr(s, 10, 2) * 3600 + substr(s, 12, 2) * 60 + substr(s, 14, 2) }
        BEGIN {
            w = substr(a, 1, 4) "-" substr(a, 5, 2) "-" substr(a, 7, 2) " " substr(a, 10, 2) ":" substr(a, 12, 2) " UTC"
            if (length(b) != 16 || b !~ /^[0-9]+T[0-9]+Z$/) { print w; exit }
            d = secs(b) - secs(a); if (d < 0) d = 0
            if (d < 120) ago = "just now"
            else if (d < 7200) ago = int(d / 60) " minutes ago"
            else if (d < 172800) ago = int(d / 3600) " hours ago"
            else ago = int(d / 86400) " days ago"
            print w " (" ago ")"
        }'
}
# rollback_signal SIGNAL: during the restore it runs on (its result, and the journal, then say
# what it did); before it, on a first pass, the version in place stays (nothing was restored);
# otherwise the marker stays, with both ways out.
rollback_signal() {
    [ "$1" = HUP ] && exec >/dev/null 2>&1 4>&1   # the terminal is gone: carry on without it
    case "$(ir_get op_step)" in
        restore)
            RB_INTERRUPTED="$1"
            printf '\nThe restore is under way: what it did is read from the app once it ends.\n' >&4 || true
            return 0 ;;
        stop | safety | swap)
            trap - INT TERM HUP
            if [ "$RP_FIRST" = 1 ]; then
                rp_put_back
                _kn="$(op_kept_note)"
                op_clear
                printf '\nStopped: nothing was restored; Accession %s is in place with its catalog as it was (stopped)%s. Start it with: %s start\n' "$(installed_version)" "$_kn" "$HELPER" >&4 || true
                exit "$(signal_status "$1")"
            fi
            { printf '\nStopped. '; op_text; } >&4 || true
            exit "$(signal_status "$1")" ;;
        *)
            trap - INT TERM HUP
            { printf '\nStopped. '; op_text; } >&4 || true
            exit "$(signal_status "$1")" ;;
    esac
}
rollback_traps() {
    trap 'rollback_signal INT' INT
    trap 'rollback_signal TERM' TERM
    trap 'rollback_signal HUP' HUP
}
set_traps_after_rollback() {
    STOP_NOTE="Accession may not be running yet: $HELPER $(ir_get op) --finish starts it."
    trap 'interrupted INT' INT
    trap 'interrupted TERM' TERM
    trap 'interrupted HUP' HUP
}
# restore_opts ARGS: --yes, --finish, --undo (RS_YES, RS_MODE); anything else is RS_ARG (one at
# most).
restore_opts() {
    RS_YES=0
    RS_MODE=""
    RS_ARG=""
    for _a in "$@"; do
        case "$_a" in
            -y | --yes) RS_YES=1 ;;
            --finish) RS_MODE=finish ;;
            --undo) RS_MODE=undo ;;
            -*) die "unknown option for $CMD_NAME: $_a" "$HELPER help" ;;
            *) [ -z "$RS_ARG" ] || die "$CMD_NAME takes one backup name." "$HELPER help"; RS_ARG="$_a" ;;
        esac
    done
}
cmd_rollback() {
    restore_opts "$@"
    [ -z "$RS_ARG" ] || die "rollback takes no backup name (it restores the one from before the last update)." "$HELPER rollback"
    load_settings
    if [ -n "$RS_MODE" ]; then op_resume "$RS_MODE"; return 0; fi
    op_guard
    _prev="$(ir_get previous_version)"
    _pcopy="$(ir_get previous_copy)"
    _bk="$(ir_get previous_backup)"
    _cur="$(installed_version)"
    { [ -n "$_prev" ] && [ -n "$_pcopy" ] && [ -f "$DIR/$_pcopy" ]; } \
        || die "there is no update to roll back (rollback undoes the last update made with this helper)." "$HELPER status"
    if [ -z "$_bk" ]; then
        die "the update to $_cur was made without a backup (--no-backup, or setup was not finished then), so rollback cannot put $_prev back: $_cur cannot open a catalog in $_prev's form, and $_prev cannot open $_cur's." \
            "$HELPER status" "With setup not finished there is nothing to lose: $HELPER uninstall --delete-data, then install $_prev with --version $_prev."
    fi
    _bkp="$(kept_field "$_bk" 2)"
    [ -n "$_bkp" ] || die "the backup from before the update ($_bk) is not in the install record, so nothing was changed." "cat $(qp "$DIR/$RECORD_NAME")"
    restore_confirm_needed
    verify_archive "$_bkp" "$_bk" ""
    say ""
    say "This puts Accession $_prev back, with the backup made just before the update to $_cur:"
    say "  $(kept_where "$_bk")"
    restore_loss_text "$_bk"
    say "Each agent then needs a new secret."
    if [ "$RS_YES" != 1 ]; then
        typed "Type rollback to continue:" rollback || die "nothing was changed (the confirmation did not match)." "$HELPER rollback"
    fi
    op_begin rollback stop "$_cur" "$_prev" "$_bk" "$_bkp" "$_pcopy" "op_nomigrate=1"
    restore_pass 1
}
# cmd_restore NAME: the catalog from a kept archive (status lists them), or from an archive in
# backups/, with the version installed now (which migrates it when it is older) - the way back
# after a rollback, among others. The same guarded restore as a rollback; nothing is written
# before the person says yes.
cmd_restore() {
    restore_opts "$@"
    load_settings
    if [ -n "$RS_MODE" ]; then op_resume "$RS_MODE"; return 0; fi
    op_guard
    [ -n "$RS_ARG" ] || die "restore needs the name of a backup (status lists the kept ones)." "$HELPER status"
    _rn="${RS_ARG##*/}"
    _rp="$(kept_field "$_rn" 2)"
    if [ -z "$_rp" ]; then
        case "$_rn" in accession-backup-*.zip) ;; *) die "$RS_ARG is not a backup archive's name (accession-backup-....zip)." "$HELPER status" ;; esac
        [ -f "$DIR/backups/$_rn" ] && [ ! -h "$DIR/backups/$_rn" ] || die "there is no backup $_rn among the kept ones or in $(tilde "$DIR")/backups." "$HELPER status"
        _rp="/backups/$_rn"
    fi
    _cur="$(installed_version)"
    restore_confirm_needed
    verify_archive "$_rp" "$_rn" ""
    say ""
    say "This restores $_rn into Accession $_cur."
    restore_loss_text "$_rn"
    if [ "$RS_YES" != 1 ]; then
        typed "Type restore to continue:" restore || die "nothing was changed (the confirmation did not match)." "$HELPER restore $_rn"
    fi
    op_begin restore stop "$_cur" "$_cur" "$_rn" "$_rp" ""
    restore_pass 1
}
restore_confirm_needed() {
    [ "$RS_YES" = 1 ] && return 0
    open_tty
    [ "$INTERACTIVE" = 1 ] || die "$CMD_NAME needs a terminal to confirm, because it replaces the catalog." "$HELPER $CMD_NAME" \
        "Run it in a terminal (over ssh too) and type the confirmation."
}
# restore_loss_text NAME: what the restore replaces. A catalog the app's journal says is
# part-restored is not a running one, and no safety copy can be made of it.
restore_loss_text() {
    if ! app_live && journal_status && [ "$J_STATE" = started ]; then
        say "The catalog now is part-restored ($(journal_who) did not finish): this replaces it with the whole backup."
        say "No safety copy can be made of a part-restored catalog; whatever was set aside before the"
        say "interrupted restore is kept, in the folder(s) listed after this restore."
        return 0
    fi
    say "Lost from the running catalog: the catalog changes and photos added since $(when_text "$1")."
    restore_safety_text
}
restore_safety_text() {
    say "First Accession stops, and the catalog as it is then is kept (the safety copy, in $(tilde "$DIR")/backups"
    say "or where the app keeps backups; never pruned, only you remove it), so the way back to it is real."
}

# ------------------------------------------------------------------------------------- commands
INSTALL_MODE=install
UPDATE_RESUME=""
cmd_install() {
    BUNDLE=""
    WANT_VERSION="${ACCESSION_VERSION:-}"
    ARG_DIR=""
    ARG_NAME=""
    ARG_PORT=""
    ARG_HTTPS_PORT=""
    ARG_BIND=""
    FORCE=0
    TS_CHOICE=offer
    while [ $# -gt 0 ]; do
        case "$1" in
            --dir) [ $# -ge 2 ] || die "--dir needs a path." "$RERUN --dir \"\$HOME/accession\""; ARG_DIR="$2"; shift ;;
            --dir=*) ARG_DIR="${1#*=}" ;;
            --name) [ $# -ge 2 ] || die "--name needs a name." "$RERUN --name accession-lab"; ARG_NAME="$2"; shift ;;
            --name=*) ARG_NAME="${1#*=}" ;;
            --version) [ $# -ge 2 ] || die "--version needs a version." "$RERUN --version 1.0.0"; WANT_VERSION="$2"; shift ;;
            --version=*) WANT_VERSION="${1#*=}" ;;
            --bundle) [ $# -ge 2 ] || die "--bundle needs a directory." "$RERUN --bundle ~/accession-1.0.0-amd64"; BUNDLE="$2"; shift ;;
            --bundle=*) BUNDLE="${1#*=}" ;;
            --port) [ $# -ge 2 ] || die "--port needs a number." "$RERUN --port 8090"; ARG_PORT="$2"; shift ;;
            --port=*) ARG_PORT="${1#*=}" ;;
            --https-port) [ $# -ge 2 ] || die "--https-port needs a number." "$RERUN --https-port 8444"; ARG_HTTPS_PORT="$2"; shift ;;
            --https-port=*) ARG_HTTPS_PORT="${1#*=}" ;;
            --local-only) ARG_BIND=127.0.0.1 ;;
            --lan) ARG_BIND=0.0.0.0 ;;
            --tailscale) TS_CHOICE=force ;;
            --no-tailscale) TS_CHOICE=skip ;;
            --force) FORCE=1 ;;
            --use-existing-data) USE_EXISTING=1 ;;
            --no-backup) NO_BACKUP=1 ;;
            --finish) [ "$INSTALL_MODE" = update ] || die "--finish is for: $HELPER update --finish" "$HELPER update --finish"; UPDATE_RESUME=finish ;;
            --undo) [ "$INSTALL_MODE" = update ] || die "--undo is for: $HELPER update --undo" "$HELPER update --undo"; UPDATE_RESUME=undo ;;
            -y | --yes) ASSUME_YES=1 ;;
            -h | --help) if [ "$INSTALL_MODE" = update ]; then usage_helper; else usage_install; fi; exit 0 ;;
            *) die "unknown option: $1" "$RERUN --help" ;;
        esac
        shift
    done
    case "$WANT_VERSION" in *[!0-9A-Za-z.+-]*) die "not a version: $WANT_VERSION" "$RERUN --version 1.0.0" ;; esac
    if [ -n "$ARG_PORT" ] && ! valid_port "$ARG_PORT"; then die "--port must be a number from 1 to 65535." "$RERUN --port 8090"; fi
    if [ -n "$ARG_HTTPS_PORT" ] && ! valid_port "$ARG_HTTPS_PORT"; then die "--https-port must be a number from 1 to 65535." "$RERUN --https-port 8444"; fi
    if [ -n "$ARG_PORT" ] && [ "$ARG_PORT" = "$ARG_HTTPS_PORT" ]; then die "--port and --https-port must differ." "$RERUN --port 8080 --https-port 8443"; fi
    [ -n "$ARG_DIR" ] && DIR="$ARG_DIR"
    case "$DIR" in /*) ;; *) DIR="$(pwd)/$DIR" ;; esac
    set_helper
    # Bundle mode is automatic when the image sits next to this script.
    if [ -z "$BUNDLE" ] && [ -z "$WANT_VERSION" ] && is_our_script "$SELF" && [ -f "$(dirname "$SELF")/image.tar.gz" ]; then
        BUNDLE="$(dirname "$SELF")"
    fi
    open_tty

    say "Accession installer"
    detect_platform
    if [ "$(id -u)" = 0 ] && [ -n "${SUDO_USER:-}" ] && [ "${SUDO_USER:-}" != root ]; then
        die "the installer was started with sudo; it needs no sudo and installs for the user who runs it." \
            "$INSTALL_CMD" \
            "Run it as $SUDO_USER (who must be able to run docker; see the usermod hint if not)."
    fi
    check_fetcher
    check_docker
    find_tailscale
    step "Docker $DOCKER_VERSION with Compose ${COMPOSE_VERSION#v} on $OS/$ARCH"
    check_disk "$DIR"

    # One run at a time; then whose directory it is, and what else uses it: decided from facts
    # before anything is written.
    LOCK_CMD="${INSTALL_MODE}"
    take_lock
    set_traps
    DIR_REAL="$(real_dir "$DIR")"
    check_target
    if [ "$KIND" = own ] && [ "$(ir_get state)" = installing ]; then unfinished_install; fi
    if [ "$KIND" = new ]; then
        [ "$INSTALL_MODE" = update ] && die "no Accession install found in $(tilde "$DIR")." "$INSTALL_CMD"
        choose_name
        [ "$DESKTOP" = 1 ] && CATALOG_VOLUME_NEW="${PROJECT}_accession-data"
        refuse_others "the installer"
        [ "$DESKTOP" = 1 ] && check_volume
        step "Installing into $(tilde "$DIR")"
    else
        # The same preamble as the helper's (the lock is taken): the record, the Docker engine,
        # the directory, an unfinished operation, what else uses the install, the catalog.
        check_record
        check_engine
        check_home write
        if [ -z "$UPDATE_RESUME" ]; then op_guard; else op_kind_check update "--$UPDATE_RESUME"; fi
        refuse_others "the installer"
        need_volume
        need_dirs
        if [ -z "$BUNDLE" ]; then need_image "$HELPER update"
        elif ! docker image inspect "$(image_of "$DIR/compose.yaml")" >/dev/null 2>&1 </dev/null; then
            # Its image is gone: the bundle's first (loading changes nothing in the catalog).
            fetch_release
            # Another version's bundle: the backup first needs the installed version's image.
            if [ "$NEW_IMAGE" != "$(image_of "$DIR/compose.yaml")" ] && [ "$NO_BACKUP" != 1 ] && [ "$(container_state)" != running ]; then
                die "the backup before the update needs the image of $(installed_version) ($(image_of "$DIR/compose.yaml")), which is not on this computer, so nothing was changed." \
                    "$HELPER update --bundle DIR" "(DIR: the bundle of $(installed_version), which loads its image; then this update again.) Or update without a backup: add --no-backup (rollback then cannot undo this update)."
            fi
            step "Release $NEW_VERSION ($SOURCE_NOTE)"
            get_image
            FETCHED=1
            docker image inspect "$(image_of "$DIR/compose.yaml")" >/dev/null 2>&1 </dev/null || J_FILE="$SRC/compose.yaml"
        fi
        AR_MAKE=1
        if [ -n "$UPDATE_RESUME" ]; then journal_gate "$HELPER update --$UPDATE_RESUME" restore; else journal_gate "$HELPER update"; fi
        step "Updating the install in $(tilde "$DIR") (your data is kept as it is)"
    fi
    if [ "$UPDATE_RESUME" = undo ]; then load_settings; update_undo; return 0; fi
    if [ "$UPDATE_RESUME" = finish ] && [ "$(ir_get op_step)" = start ]; then
        load_settings
        update_start
        summary update
        return 0
    fi
    if [ "$UPDATE_RESUME" = finish ] && [ -z "$WANT_VERSION" ] && [ -z "$BUNDLE" ]; then WANT_VERSION="$(ir_get op_to)"; fi

    if [ "$FETCHED" = 0 ]; then
        fetch_release
        step "Release $NEW_VERSION ($SOURCE_NOTE)"
    fi
    [ -n "$BUNDLE" ] && BUNDLE_REPO="$(image_repo "$NEW_IMAGE")"
    if [ "$KIND" != new ]; then
        accession_image "$NEW_IMAGE" || die "the release names the image $NEW_IMAGE, which is not Accession's ($OFFICIAL_REPO), so nothing was changed." "" \
            "(A mirror of the image: set ACCESSION_IMAGE_REPO to its repository.)"
        OLD_VERSION="$(installed_version)"
        [ "$UPDATE_RESUME" = finish ] && OLD_VERSION="$(ir_get op_from)"
        if [ "$UPDATE_RESUME" = finish ] && [ "$NEW_VERSION" != "$(ir_get op_to)" ]; then
            die "the unfinished update was to $(ir_get op_to), and this release is $NEW_VERSION." "$HELPER update --finish --version $(ir_get op_to)"
        fi
        if [ "$OLD_VERSION" = "$NEW_VERSION" ]; then
            SAME_VERSION=1
            step "Already on $NEW_VERSION: checking the install and its settings"
        elif [ -n "$OLD_VERSION" ] && version_lt "$NEW_VERSION" "$OLD_VERSION"; then
            [ "$FORCE" = 1 ] || die "release $NEW_VERSION is older than the installed $OLD_VERSION, and an older version cannot open a catalog that a newer one has upgraded." \
                "$HELPER rollback" "(rollback undoes the last update with the backup made before it. To install $NEW_VERSION anyway, add --force.)"
            warn "installing $NEW_VERSION over the newer $OLD_VERSION (--force)."
        fi
    fi
    # The image first: if it cannot be had, the running install and its files stay as they were.
    [ "$FETCHED" = 1 ] || get_image

    # Bind address and ports: flags win, then .env, then the defaults.
    PORT_FIXED=0
    HTTPS_FIXED=0
    BIND="${ARG_BIND:-$(env_get ACCESSION_BIND)}"
    [ -n "$BIND" ] || BIND=0.0.0.0
    HTTP_PORT="${ARG_PORT:-$(env_get ACCESSION_HTTP_PORT)}"
    HTTPS_PORT="${ARG_HTTPS_PORT:-$(env_get ACCESSION_HTTPS_PORT)}"
    [ -n "$ARG_PORT" ] && PORT_FIXED=1
    [ -n "$ARG_HTTPS_PORT" ] && HTTPS_FIXED=1
    if [ -z "$HTTP_PORT" ]; then
        HTTP_PORT="$(pick_port 8080 "${HTTPS_PORT:-0}")"
        [ "$HTTP_PORT" = 8080 ] || step "Port 8080 is in use; using $HTTP_PORT for http"
    fi
    if [ -z "$HTTPS_PORT" ]; then
        HTTPS_PORT="$(pick_port 8443 "$HTTP_PORT")"
        [ "$HTTPS_PORT" = 8443 ] || step "Port 8443 is in use; using $HTTPS_PORT for https"
    fi
    if [ "$PORT_FIXED" = 1 ] && [ "$KIND" = new ] && port_busy "$HTTP_PORT"; then
        die "port $HTTP_PORT is already in use by another program." "$RERUN --port $((HTTP_PORT + 10))"
    fi
    if [ "$KIND" != new ]; then
        # An update keeps its ports: one taken by another program stops it before anything
        # changes (asked while the app is stopped; a running app holds its own).
        PORT_FIXED=1
        HTTPS_FIXED=1
        if [ "$(container_state)" != running ]; then
            for _pp in "$HTTP_PORT" "$HTTPS_PORT"; do
                port_busy "$_pp" || continue
                die "port $_pp is in use by another program, and an update keeps the install's ports, so nothing was changed." \
                    "$RERUN --port $((HTTP_PORT + 10)) --https-port $((HTTPS_PORT + 10))" "(Or stop that program, then update again.)"
            done
        fi
    fi
    choose_ids
    check_data_owner
    detect_addresses

    if [ "$KIND" = new ]; then
        install_new
    else
        update_existing
    fi
    STOP_NOTE="Accession was started; check it with: $HELPER status"

    # Tailscale: publishing on the tailnet changes nothing the app reads, so no restart.
    case "$TS_CHOICE" in
        skip) ;;
        force) tailscale_setup force || true ;;
        *) if [ "$KIND" = new ]; then tailscale_setup offer || true; else tailscale_setup keep || true; fi ;;
    esac
    [ -n "$TS_URL" ] && step "Tailscale: $TS_URL"
    offer_symlink
    if [ "$KIND" = new ]; then summary install; else summary update; fi
}

# install_new: a first install. The record is written first and lists each thing as it is made;
# a failure or an interruption before the app is ready takes away exactly that (undo_fresh).
install_new() {
    # Docker's answers first: the record's first lines then say which engine, and since when
    # (Docker's own clock: what this run makes is made after it, and said absent before).
    engine_id || die "Docker did not answer (docker info), so nothing was installed." "docker info"
    _since="$(docker_now)" || die "Docker did not answer (docker info), so nothing was installed." "docker info"
    ir_set engine "$ENGINE_ID"
    ir_set made_since "$_since"
    ir_set project "$PROJECT"
    ir_set image_repo "$(image_repo "$NEW_IMAGE")"
    ir_set image_from "$([ -n "$BUNDLE" ] && echo bundle || echo registry)"
    ir_set state installing
    DIR_REAL="$(real_dir "$DIR")"
    ir_set home "$DIR_REAL"
    [ "$DIR_MADE" = 1 ] && ir_set dir_made 1
    UNDO=1
    STOP_NOTE="the unfinished install was removed again."
    if [ "$DESKTOP" = 1 ]; then
        ir_set catalog "volume:$CATALOG_VOLUME_NEW"
        [ "$VOLUME_ABSENT" = 1 ] && ir_set catalog_made 1
        [ -z "$ADOPT_VOLUME" ] || ir_set catalog_adopted "$ADOPT_VOLUME"
    else
        ir_set catalog bind:data
    fi
    _nq=0
    dq network network inspect "${PROJECT}_default" >/dev/null || _nq=$?
    [ "$_nq" = 2 ] && die "Docker did not answer whether the network ${PROJECT}_default exists (docker network inspect), so nothing was installed." "docker network inspect ${PROJECT}_default"
    ir_set network "${PROJECT}_default"
    [ "$_nq" = 1 ] && ir_set network_made 1
    make_dirs
    write_env
    install_files
    [ "$DESKTOP" = 1 ] && desktop_override
    if [ -f "$DIR/compose.override.yaml" ] && ! override_is_ours && grep -q 'ports:' "$DIR/compose.override.yaml"; then
        warn "compose.override.yaml publishes ports of its own; they are added to the ports in compose.yaml ($HTTP_PORT, $HTTPS_PORT)."
    fi
    _cerr="$(dc up --no-start 2>&1)" || { dc_error_lines "$_cerr"; die "docker compose rejected the configuration." "$HELPER doctor"; }
    record_container
    init_volume
    adopt_backup
    compose_up
    wait_ready
    UNDO=0
    ir_set state installed
}

# update_existing: an install this installer made (its record is here). A newer version gets a
# kept backup first, then the operation marker, then its files, then starts.
update_existing() {
    STOP_NOTE="nothing was changed."
    if [ "$SAME_VERSION" = 1 ] && [ -z "$UPDATE_RESUME" ]; then
        write_env
        install_files
        compose_up
        wait_ready
        return 0
    fi
    if [ "$UPDATE_RESUME" = finish ]; then
        # At swap: the files are written again; the backup and copy from the first try stay.
        update_swap
        update_start
        ir_set image_from "$([ -n "$BUNDLE" ] && echo bundle || echo registry)"
        return 0
    fi
    speaks_contract "$SRC/compose.yaml" || die "Accession $NEW_VERSION $NO_CONTRACT, so nothing was changed: a rollback or restore with it could not be done safely." \
        "" "Install a version made for this installer, or use that version's own instructions."
    pre_update_backup
    keep_compose_copy "$OLD_VERSION"
    op_begin update swap "$OLD_VERSION" "$NEW_VERSION" "$BACKUP_NAME" "" "$COPY"
    STOP_NOTE="the update stopped part-way: $HELPER status says how to finish or undo it."
    update_swap
    update_start
    ir_set image_from "$([ -n "$BUNDLE" ] && echo bundle || echo registry)"
}

cmd_status() {
    load_settings
    _sop="$(ir_get op)"
    if [ -n "$_sop" ]; then
        say "Accession in $(tilde "$DIR"): an operation did not finish."
        op_text | sed 's/^/  /'
        say ""
    fi
    _st="$(container_state)"
    _cv="$(installed_version)"
    _rv=""
    if [ "$_st" = running ] && dq container inspect -f '{{.Config.Image}}' "$(own_id)"; then _rv="$(version_of "$DQ_OUT")"; fi
    say "Accession ${_rv:-$_cv} in $(tilde "$DIR")"
    if [ -n "$_rv" ] && [ "$_rv" != "$_cv" ]; then
        say "  Note:                compose.yaml names $_cv: the next start makes its container again with that version"
    fi
    [ "$(ir_get state)" != installing ] || say "  Note:                the install did not finish (it was stopped part-way): run the installer again"
    engine_note
    place_note
    ts_refresh
    _health=""
    [ "$_st" != running ] || _health="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$(own_id)" 2>/dev/null </dev/null || true)"
    if [ -n "$MOVED_OLD" ] && [ "$_st" = missing ]; then
        say "  Container:           ${MOVED_OLD%|*} (${MOVED_OLD#*|}), made in $(tilde "$MOVED_FROM"): $HELPER start says what to do"
    else
        say "  Container:           $_st${_health:+ ($_health)}"
    fi
    show_kept
    [ -z "$ROOT_NOTE" ] || say "  Note:                $ROOT_NOTE"
    if [ "$_st" != running ]; then
        _jn=0
        [ -n "$COPY_OF$MOVED_FROM" ] || ! journal_note || _jn=1
        [ -n "$_sop$COPY_OF$MOVED_FROM" ] || [ "$_jn" = 1 ] || say "  Start it with:       $HELPER start"
        return 1
    fi
    _rb="$(http_body "$(local_url)/readyz" | tr -d '\n')"
    case "$_rb" in
        *'"status":"ready"'* | *'"status": "ready"'*) say "  Ready:               yes"
           journal_note || true ;;
        *) say "  Ready:               no ${_rb:+($_rb)}"
           journal_note || say "  See why:             $HELPER logs" ;;
    esac
    if [ -z "$(catalog_volume)" ] && [ ! -d "$DIR/data" ]; then
        say "  Note:                $(tilde "$DIR")/data/ is not there any more (moved or deleted while Accession runs): the app"
        say "                       still uses the folder it was started with; the next start stops until data/ is back"
    fi
    _setup="$(setup_state)"
    case "$_setup" in
        pending) say "  Setup:               waiting for you (the link is below)" ;;
        claimed) say "  Setup:               done" ;;
        *) say "  Setup:               unknown (the app did not answer)" ;;
    esac
    detect_addresses
    print_addresses
    [ "$_setup" = pending ] && print_setup_link
    return 0
}
# show_kept: the archives the app keeps for this install, with their sizes and the command that
# removes each (only you remove one).
show_kept() {
    _kn="$(ir_all kept | cut -d'|' -f1)"
    [ -n "$_kn" ] || return 0
    say "  Kept backups (retention never prunes them; each stays until you remove it):"
    printf '%s\n' "$_kn" | while IFS= read -r _k; do
        [ -n "$_k" ] || continue
        _role=""
        [ "$_k" = "$(ir_get previous_backup)" ] && _role=" (rollback restores it)"
        [ "$_k" = "$(ir_get return_backup)" ] && _role=" (the catalog before the last rollback)"
        # What the unfinished operation's --finish or --undo restores is never offered to delete.
        case "|$(ir_get op_safety)|$(ir_get op_backup)|" in
            *"|$_k|"*) _role=" (the unfinished $(ir_get op) needs it: keep it)" ;;
        esac
        if kept_gone "$_k"; then say "    $_k (not in backups/ any more)$_role"; continue; fi
        say "    $(kept_where "$_k")$_role"
        case "$_role" in *"needs it"*) ;; *) say "      remove: $(kept_rm "$_k")" ;; esac
    done
    kept_space
    say "  Kept backups take:   ${KEPT_SPACE#kept backups take }"
}

cmd_setup_link() {
    load_settings
    journal_gate "$HELPER setup-link" ask
    [ "$(container_state)" = running ] || die "Accession is not running." "$HELPER start"
    ts_refresh
    _st="$(setup_state)"
    if [ "$_st" = claimed ]; then
        detect_addresses
        say "Accession is already set up: sign in at one of these addresses."
        print_addresses
        return 0
    fi
    summary link
}

cmd_backup() {
    load_settings
    [ -d "$DIR/backups" ] || dir_missing backups
    journal_gate "$HELPER backup" ask
    app_live || die "Accession is not running (or not ready), and a backup needs it." "$HELPER status"
    backups_seen || die "the running Accession's /backups is not $(tilde "$DIR")/backups/ any more (it was deleted, moved or made again while Accession runs), so no backup was made: it would go to the old folder." \
        "$HELPER restart" "(A restart gives the app the folder there now.)"
    say "Making a backup (writes pause for a moment)..."
    _bkr=0
    app_run "" backup || _bkr=$?
    _out="$(printf '%s\n%s\n' "$AR_OUT" "$AR_ERR")"
    if [ "$_bkr" != 0 ]; then
        [ "$_bkr" != "$EXIT_REFUSED" ] || { admin_refused backup; exit 1; }
        [ "$_bkr" != 125 ] || die "the backup could not be made: $AR_WHY." "$HELPER status"
        die "the backup failed: $(ar_reason)." "$HELPER doctor"
    fi
    # The folder Docker mounts at /backups (backups_seen asked it): a NAS share in an override too.
    _bkd="$(tilde "${_bss:-$DIR/backups}")"
    printf '%s\n' "$_out" | sed -n "s|^backup written: /backups/|backup written: $_bkd/|; s/^backup written: \(.*\) (\([0-9]*\) bytes.*$/Backup saved: \1 (\2 bytes)/p; s/^warning: /  Note: /p"
    case "$_out" in
        *"backup written: /backups/"*) say "Copy $_bkd to another disk now and then: a backup on the same disk does not survive that disk." ;;
        *) say "That path is in the app's container (its backups/ could not be written): copy it out with $(dc_shown) cp accession:PATH ." ;;
    esac
}

# backups_seen: the running app sees this install's backups/ as its /backups: a file put there for
# a moment is there in the container. Status 1 when it is not (or cannot be told).
backups_seen() {
    _bsc="$(own_id)"
    [ -n "$_bsc" ] || return 0
    _bss="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/backups"}}{{.Source}}{{end}}{{end}}' "$_bsc" 2>/dev/null </dev/null)" || return 0
    # Another folder mounted there (a NAS share in compose.override.yaml), or no answer: not probed.
    [ "$_bss" = "$DIR/backups" ] || { [ -d "$_bss" ] && [ "$_bss" -ef "$DIR/backups" ]; } || return 0
    _bsn=".accession-probe.$$"
    : >"$DIR/backups/$_bsn" 2>/dev/null || return 0   # cannot tell from here: the app's backup says
    _bsr=0
    dc exec -T accession test -e "/backups/$_bsn" >/dev/null 2>&1 || _bsr=1
    rm -f "$DIR/backups/$_bsn"
    return "$_bsr"
}
# hosts list|add|remove: Settings → Other addresses (`accession-admin hosts` in the app).
cmd_hosts() {
    case "${1:-}" in
        list) [ $# -eq 1 ] || die "'hosts list' takes no names." "$HELPER hosts list" ;;
        add | remove) [ $# -ge 2 ] || die "'hosts $1' needs a name, like nas.lan." "$HELPER hosts $1 nas.lan" ;;
        *) die "hosts needs list, add or remove." "$HELPER hosts list" ;;
    esac
    load_settings
    journal_gate "$HELPER hosts" ask
    app_live || die "Accession is not running (or not ready)." "$HELPER status"
    if [ "$1" = list ]; then
        _hl="$(admin hosts list)" || exit 1
        if [ -n "$_hl" ]; then printf '%s\n' "$_hl"; else say "No other addresses (Settings → Other addresses): only the ones the installer set up."; fi
        return 0
    fi
    admin hosts "$@"
}

cmd_logs() {
    _ld="$(own_id)"
    if [ -z "$_ld" ]; then
        [ -z "$(ir_get op)" ] || die "Accession's container is not there, and an operation did not finish." "$HELPER status"
        die "Accession's container is not there (it is made when Accession starts)." "$HELPER start"
    fi
    docker logs --tail 100 "$@" "$_ld"
}

# after_start WORD: the addresses, and until setup is done the (new) setup link.
after_start() {
    detect_addresses
    say "Accession $1."
    print_addresses
    [ "$(setup_state)" = pending ] && print_setup_link
    return 0
}

# need_volume: the catalog's Docker volume must still be there and be this install's; Compose
# would quietly make a new, empty one in place of a missing one. Docker not answering stops too.
need_volume() {
    _nv="$(catalog_volume)"
    [ -n "$_nv" ] || return 0
    _nq=0
    vol_q "$_nv" || _nq=$?
    [ "$_nq" != 2 ] || die "Docker did not answer whether the catalog's volume $_nv is there (docker volume inspect), so nothing was changed." "docker volume inspect $_nv"
    [ "$_nq" = 0 ] || die "the catalog's Docker volume $_nv is missing, so nothing was changed (Docker would make an empty one in its place)." \
        "docker volume ls" "If it was removed, restore a backup into a new install: docs/deployment.md §6, \"Restore\"."
    vol_ours "$_nv" || die "the Docker volume $_nv is not this install's (its Compose project label is \"$VOL_PROJECT\"), so nothing was changed." "docker volume inspect $_nv"
}
# need_dirs: backups/, and data/ for a catalog kept there, are directories (or links to them):
# Docker would make an empty one in place of a missing one (an unmounted disk, a moved folder).
need_dirs() {
    _nds="backups"
    [ -n "$(catalog_volume)" ] || _nds="data backups"
    for _nd in $_nds; do
        [ -d "$DIR/$_nd" ] || dir_missing "$_nd"
    done
}
# dir_missing backups|data: what a missing directory means, and what to do.
dir_missing() {
    if [ "$1" = backups ]; then
        die "$(tilde "$DIR")/backups/ is missing (or not a directory), so nothing was changed (Docker would make an empty one in its place)." \
            "mkdir $(qp "$DIR/backups")" \
            "That is the fix if it was deleted: the backups that were in it are gone, the kept backups too ($HELPER status marks them). If it is on another disk that is not mounted now, mount it instead (or move it back). Then run this again; a running Accession keeps the folder it was started with until: $HELPER restart"
    fi
    die "$(tilde "$DIR")/data/ is missing (or not a directory): that is the catalog folder (the catalog and its photos), so nothing was changed (Docker would make an empty one in its place)." \
        "" "If it is on a disk that is not mounted, mount it; if it was moved, move it back; then run this again. If it is gone, restore a backup: mkdir -m 700 $(qp "$DIR/data"), then $HELPER restore NAME (docs/deployment.md §6, \"Restore\")."
}
cmd_start() {
    load_settings
    need_volume
    compose_up
    wait_ready
    after_start "is running"
}

cmd_restart() {
    load_settings
    need_volume
    _rid="$(own_id)"
    if [ -n "$_rid" ] && [ "$(container_state)" = running ]; then
        docker restart "$_rid" >/dev/null 2>&1 </dev/null || die "Docker could not restart Accession." "$HELPER doctor"
    fi
    compose_up
    wait_ready
    after_start restarted
}

cmd_stop() {
    _sid="$(own_id)"
    if [ -z "$_sid" ]; then
        [ "$(container_state)" != unknown ] || die "Docker did not answer about Accession's container (docker inspect), so nothing was stopped." "docker ps -a"
        say "Accession's container is not there: nothing to stop."
        return 0
    fi
    docker stop "$_sid" >/dev/null 2>&1 </dev/null || die "Docker could not stop Accession." "docker stop $_sid"
    say "Accession is stopped. Start it again with: $HELPER start"
}

cmd_https() {
    load_settings
    case "${1:-on}" in
        on)
            journal_gate "$HELPER https on" ask
            [ "$(container_state)" = running ] || die "Accession is not running." "$HELPER start"
            tailscale_setup force || true
            if [ -n "$TS_URL" ]; then say "Accession is on your tailnet at $TS_URL"; fi ;;
        off)
            tailscale_remove
            ir_set tailscale off
            say "The tailnet address is removed." ;;
        *) die "unknown option for https: $1" "$HELPER https on" ;;
    esac
}

cmd_doctor() {
    load_settings
    _fails=0
    _r() { printf '  %-5s %s\n' "$1" "$2"; [ "$1" = FAIL ] && _fails=$((_fails + 1)); return 0; }
    if [ -n "$(ir_get op)" ]; then
        say "Unfinished operation"
        op_text | sed 's/^/  /'
        _fails=$((_fails + 1))
        say ""
    fi
    say "Host checks"
    if docker info >/dev/null 2>&1; then _r ok "Docker $(docker info --format '{{.ServerVersion}}' 2>/dev/null) is reachable"
    else _r FAIL "Docker is not reachable (run the installer again for the fix)"; fi
    _r ok "Compose $(docker compose version --short 2>/dev/null || echo '?')"
    _r ok "the install record lists what the installer made ($RECORD_NAME)"
    if [ -f "$DIR/.env" ]; then
        # shellcheck disable=SC2012
        case "$(ls -ln "$DIR/.env" | awk '{print $1}')" in
            -rw-------*) _r ok ".env is private (0600)" ;;
            *) _r warn ".env is readable by others: chmod 600 $(tilde "$DIR")/.env" ;;
        esac
    else _r warn "no .env (compose.yaml defaults apply)"; fi
    _puid="$(env_get PUID)"; _pgid="$(env_get PGID)"
    if [ "$_puid" = 0 ] && [ "$(docker info --format '{{.SecurityOptions}}' 2>/dev/null | grep -c rootless)" = 0 ]; then
        _r warn "PUID=0: the app runs as root. To run it as yourself: $HELPER stop; sudo chown -R $(id -u):$(id -g) $(qp "$DIR/data") $(qp "$DIR/backups"); set PUID=$(id -u) and PGID=$(id -g) in .env; $HELPER start"
    fi
    if [ -n "$(catalog_volume)" ]; then
        _dvq=0
        vol_q "$(catalog_volume)" || _dvq=$?
        case "$_dvq" in
            0) _r ok "the catalog is in $(data_place)" ;;
            1) _r FAIL "the catalog's volume $(catalog_volume) is missing (docker volume ls)" ;;
            *) _r FAIL "Docker did not answer whether the catalog's volume $(catalog_volume) is there (docker volume inspect)" ;;
        esac
    elif [ -d "$DIR/data" ]; then
        # data/ and one level down (/data/locks owned by another UID stops the app too).
        _ownd=data/
        _owner="$(owner_of "$DIR/data" | tr ' ' ':')"
        if [ "${_owner%:*}" = "${_puid:-1000}" ]; then
            for _ode in "$DIR/data"/*; do
                _odo="$(owner_of "$_ode" | tr ' ' ':')"
                [ -z "$_odo" ] || [ "${_odo%:*}" = "${_puid:-1000}" ] || { _ownd="data/${_ode##*/}"; _owner="$_odo"; break; }
            done
        fi
        if [ "$_puid" = 0 ]; then _r ok "data/ is owned by $_owner (the app runs as root)"
        elif [ "$OS" = Linux ] && [ "${_owner%:*}" != "${_puid:-1000}" ]; then
            _r FAIL "$_ownd is owned by $_owner but the app runs as ${_puid:-1000}:${_pgid:-1000}: $(data_chown)"
        else _r ok "data/ and what is in it are owned by $_owner"; fi
    fi
    for _dd in backups data; do
        [ "$_dd" = data ] && [ -n "$(catalog_volume)" ] && continue
        [ -d "$DIR/$_dd" ] || _r FAIL "$(tilde "$DIR")/$_dd/ is missing (any command that changes the install says what to do)"
    done
    if [ -d "$DIR/backups" ] && app_live && ! backups_seen; then
        _r FAIL "the running app's /backups is not $(tilde "$DIR")/backups/ any more (made again while it runs): backups go to the old folder until $HELPER restart"
    fi
    for _dk in $(ir_all kept | cut -d'|' -f1); do
        kept_gone "$_dk" && _r warn "the kept backup $_dk is not in backups/ any more"
    done
    kept_space
    if [ -n "$KEPT_SPACE" ]; then
        if [ "$KEPT_TIGHT" = 1 ]; then _r warn "$KEPT_SPACE"; else _r ok "$KEPT_SPACE"; fi
    fi
    _kb="$(df -Pk "$DIR" 2>/dev/null | awk 'NR==2 {print $4}')"
    case "$_kb" in
        "" | *[!0-9]*) ;;
        *) if [ "$_kb" -lt "$MIN_FREE_KB" ]; then _r FAIL "only $((_kb / 1024)) MB free on the install disk"
           else _r ok "$((_kb / 1024 / 1024)) GB free on the install disk"; fi ;;
    esac
    others_using
    if [ -n "$OTHERS" ]; then _r FAIL "other containers use this install's name, directory or catalog:"; others_lines; fi
    [ -z "$ADMIN_RUNNING" ] || _r note "this install's admin command (a one-off container, $ADMIN_RUNNING) is running"
    [ -z "$LEFTOVERS" ] || _r note "a container docker compose made for this install and never started is left ($(printf '%s\n' "$LEFTOVERS" | cut -d'|' -f2 | tr '\n' ' ')): the next start, restart or update removes it"
    _st="$(container_state)"
    _lu="$(local_url)"
    _live=0
    [ "$_st" = running ] && [ "$(http_code "$_lu/readyz")" = 200 ] && _live=1
    # With the app not up, its journal is asked: a restore that did not finish (other than the
    # unfinished operation's own, which is said above), or a journal that cannot be told. Then
    # "start" is no advice, and the app's own doctor runs in a one-off container.
    _part=0
    J_KEPT=""
    J_LINE=""
    [ -z "$(ir_get op)" ] || _part=1
    if [ "$_live" = 0 ]; then
        if ! journal_status && [ "$J_SOFT" = network ]; then
            _r note "the restore journal was not asked: $J_WHY"
        elif [ "$J_SOFT" = image ]; then
            _part=1
            _r FAIL "$J_WHY"
            image_way | sed 's/^/              /'
        elif [ -n "$J_WHY" ]; then
            _part=1
            _r FAIL "cannot tell whether a restore was cut off: $J_WHY"
            journal_check doctor | sed 's/^/              /'
        elif [ "$J_STATE" = started ]; then
            if [ -z "$(ir_get op)" ] || [ "$J_OP" != "$(ir_get op_token)" ]; then
                _r FAIL "the catalog is part-restored ($(journal_who) began and did not finish), so the app cannot start (the app's own doctor, below, says the way out; $HELPER status lists the backups)"
            fi
            _part=1
        fi
    fi
    if [ "$_st" = running ]; then _r ok "the container is running"
    elif [ "$_part" = 1 ]; then _r FAIL "the container is $_st"
    else _r FAIL "the container is $_st ($HELPER start)"; fi
    if [ "$_live" = 1 ]; then _r ok "${_lu%:*}:$HTTP_PORT/readyz answers 200"
    else _r FAIL "${_lu%:*}:$HTTP_PORT/readyz does not answer 200 ($HELPER logs)"; fi
    if [ "$(ir_get tailscale)" = on ]; then
        if have tailscale && [ -n "$(ts_route)" ]; then _r ok "Tailscale serves $(ts_route)"
        else _r warn "Tailscale was set up but no route points at port $HTTP_PORT ($HELPER https)"; fi
        if [ -z "$(env_get TRUSTED_PROXIES)" ]; then
            _r note "TRUSTED_PROXIES is not set (optional): the audit log shows the proxy, not each visitor (docs/deployment.md §3, Profile 2)"
        fi
    fi
    if [ "$_live" = 0 ] && [ "$_part" = 0 ] && [ -n "$J_KEPT" ]; then
        printf '%s\n' "$J_KEPT" | pinned | while IFS= read -r _dkl; do _r warn "$_dkl"; done
    fi
    if [ "$_live" = 1 ] || [ "$_part" = 1 ]; then
        say ""
        if [ "$_live" = 1 ]; then say "App checks (accession-admin doctor)"
        else say "App checks (accession-admin doctor, in a one-off container: the app is not up)"; fi
        _adr=0
        app_run "" doctor || _adr=$?
        if [ "$_adr" = 125 ]; then
            say "  (they cannot be run: $AR_WHY)"
            [ -z "$J_LINE" ] || printf 'The app says: %s\n' "$J_LINE" | pinned | sed 's/^/  /'
        else printf '%s\n%s\n' "$AR_OUT" "$AR_ERR" | sed '/^[[:space:]]*$/d' | pinned | sed 's/^/  /'; fi
        [ "$_adr" = 0 ] || _fails=$((_fails + 1))
    fi
    [ "$_fails" -eq 0 ]
}

# ---------------------------------------------------------------------------------- uninstall
# deletable NAME: a file or directory the record says the installer made, and that may be deleted
# now: not a mount point, not a link to elsewhere (a link itself is removed, never followed), no
# mount below it, and (backups/) not mounted by another container (another install sharing it).
# mounts_path MOUNTS PATH: a bind mount among MOUNTS is PATH, lies in it, or holds it (compared
# with -ef, as mounts_install does).
mounts_path() {
    _mpr="$1"
    while [ -n "$_mpr" ]; do
        _mpe="${_mpr%%;*}"
        _mpr="${_mpr#*;}"
        [ "$_mpe" = "$_mpr" ] && _mpr=""
        [ "${_mpe%%:*}" = bind ] || continue
        _mps="${_mpe#*:}"
        _mps="${_mps#*:}"
        [ -n "$_mps" ] || continue
        if inside "$_mps" "$2" || inside "$2" "$_mps"; then return 0; fi
    done
    return 1
}
DEL_WHY=""
deletable() {
    DEL_WHY=""
    { [ -e "$DIR/$1" ] || [ -h "$DIR/$1" ]; } || return 1
    if [ -h "$DIR/$1" ]; then DEL_WHY="a link"; return 1; fi
    if [ -d "$DIR/$1" ]; then
        if mounted_or_link "$DIR/$1"; then DEL_WHY="a mount point, or a mount is below it"; return 1; fi
        _dinv="$(inventory)" || { DEL_WHY="Docker could not say what else uses it"; return 1; }
        _mine="$(own_id)"
        if printf '%s\n' "$_dinv" | while IFS='|' read -r _i _n _p _w _im _s _m _t; do
            [ -n "$_i" ] && [ "$_i" != "$_mine" ] || continue
            if mounts_path "$_m" "$DIR/$1"; then exit 3; fi
        done; then :; else DEL_WHY="another container uses it"; return 1; fi
    fi
    return 0
}
cmd_uninstall() {
    _delete=0
    while [ $# -gt 0 ]; do
        case "$1" in
            --delete-data) _delete=1 ;;
            -y | --yes) ASSUME_YES=1 ;;
            *) die "unknown option for uninstall: $1" "$HELPER uninstall" ;;
        esac
        shift
    done
    _yes="$ASSUME_YES"
    ASSUME_YES=0
    open_tty
    load_settings
    _vol="$(catalog_volume)"
    _items=""
    _alone=""
    for _f in $(ir_all dir) $(ir_all file) $(ir_all copy); do
        case "$_f" in */* | "" | . | ..) continue ;; esac
        if deletable "$_f"; then _items="$_items $_f"
        elif [ -n "$DEL_WHY" ]; then _alone="$_alone $_f/ ($DEL_WHY);"; fi
    done
    say "This stops Accession and removes its container$( [ -n "$TS_URL" ] && echo ' and its Tailscale address')."
    if [ "$_delete" = 1 ]; then
        _what=""
        [ -n "$_vol" ] && vol_q "$_vol" && [ "$VOL_PROJECT" = "$PROJECT" ] && _what="the Docker volume $_vol (the catalog and photos), "
        for _f in $_items; do
            case "$_f" in
                data) _what="${_what}data/ (the catalog and photos), " ;;
                backups) _what="${_what}backups/ (every backup in it, the kept ones too), " ;;
                agents) _what="${_what}agents/, " ;;
                *) _what="$_what$_f, " ;;
            esac
        done
        _what="${_what%, }"
        say "It then DELETES what the installer made here: ${_what:-nothing}. Nothing else is touched."
        [ -z "$_alone" ] || say "Left alone:${_alone%;} (its files are not deleted)."
    else
        say "Your data stays in $(data_place) and backups in $(tilde "$DIR")/backups."
    fi
    _ucmd="$HELPER uninstall"
    [ "$_delete" != 1 ] || _ucmd="$_ucmd --delete-data"
    if [ "$_yes" != 1 ] || [ "$_delete" = 1 ]; then
        [ "$INTERACTIVE" = 1 ] || die "uninstall needs a terminal to confirm." "$_ucmd" "(Run it in a terminal, over ssh too, and type the confirmation.)"
        typed "Type uninstall to continue:" uninstall || die "nothing was changed (the confirmation did not match)." "" "To uninstall after all: $_ucmd"
    fi
    if [ "$_delete" = 1 ]; then
        typed "To delete the data for good, type the directory path ($DIR):" "$DIR" \
            || die "nothing was changed (the path did not match)." "" "To uninstall after all: $_ucmd"
    fi
    _img="$(image_of "$DIR/compose.yaml" 2>/dev/null || true)"
    if [ -n "$TS_URL" ] || [ "$(ir_get tailscale)" = on ]; then tailscale_remove; fi
    _uid="$(own_id)"
    [ -n "$_uid" ] || [ "$(container_state)" != unknown ] \
        || die "Docker did not answer about Accession's container (docker inspect), so nothing was removed." "docker ps -a"
    if [ -n "$_uid" ]; then
        docker rm -f "$_uid" >/dev/null 2>&1 </dev/null || die "Docker could not remove the container." "docker rm -f $_uid"
    fi
    ir_set container_id ""
    _net="$(ir_get network)"
    if [ "$(ir_get network_made)" = 1 ] && [ -n "$_net" ] && dq network network inspect -f '{{index .Labels "com.docker.compose.project"}}' "$_net" \
        && [ "$DQ_OUT" = "$PROJECT" ]; then
        docker network rm "$_net" >/dev/null 2>&1 </dev/null && ir_set network_made ""
    fi
    say "Accession is stopped and its container removed."
    ir_all link | while IFS= read -r _l; do
        [ -n "$_l" ] || continue
        if [ -h "$_l" ] && [ "$(readlink "$_l")" = "$DIR/accession" ]; then rm -f "$_l"; fi
        ir_del link "$_l"
    done
    if [ "$_delete" = 1 ]; then
        _uvq=0
        [ -z "$_vol" ] || vol_q "$_vol" || _uvq=$?
        if [ -n "$_vol" ] && [ "$_uvq" = 0 ]; then
            if [ "$VOL_PROJECT" = "$PROJECT" ]; then
                docker volume rm "$_vol" >/dev/null 2>&1 </dev/null || die "could not delete the Docker volume $_vol." "docker volume rm $_vol"
            else
                say "Left alone: the Docker volume $_vol (it is not labelled as this install's)."
            fi
        elif [ -n "$_vol" ] && [ "$_uvq" = 2 ]; then
            say "Left alone: the Docker volume $_vol (Docker did not say whether it is this install's)."
        fi
        _gone=""
        _stuck=""
        # rm stays on one file system where it can (a mount that appeared since the check is left
        # alone): GNU rm's --one-file-system, BSD rm's -x (macOS); BusyBox's has neither.
        _rmx=""
        if rm --help 2>&1 | grep -q -- '--one-file-system'; then _rmx=--one-file-system
        elif rm -x -rf -- "${TMPDIR:-/tmp}/accession-rm-x.$$.none" 2>/dev/null; then _rmx=-x; fi
        for _f in $_items; do
            deletable "$_f" || continue   # checked again at the moment of use
            rm -rf ${_rmx:+"$_rmx"} -- "${DIR:?}/$_f" 2>/dev/null || true
            case "$DIR/$_f" in *[\",]*) _img_ok=0 ;; *) _img_ok=1 ;; esac   # --mount cannot spell these
            if { [ -e "$DIR/$_f" ] || [ -h "$DIR/$_f" ]; } && [ -n "$_img" ] && [ "$_img_ok" = 1 ] && [ -d "$DIR/$_f" ]; then
                # Files owned by another UID (the app's): removed as root in a throwaway container,
                # never across into another filesystem.
                # (GNU rm refuses "/w/.": the entries are named one by one, dot files too.)
                docker run --rm --user 0 --entrypoint sh --mount "type=bind,\"source=$DIR/$_f\",target=/w" "${_img%%@*}" \
                    -c 'rm -rf --one-file-system -- /w/* /w/.[!.]* /w/..?*' >/dev/null 2>&1 </dev/null || true
                rmdir "$DIR/$_f" 2>/dev/null || true
            fi
            if [ -e "$DIR/$_f" ] || [ -h "$DIR/$_f" ]; then _stuck="$_stuck $_f"; else _gone="${_gone:+$_gone, }$_f"; ir_del file "$_f"; ir_del dir "$_f"; ir_del copy "$_f"; fi
        done
        [ -z "$_gone" ] || say "Deleted: $_gone."
        if [ -n "$_stuck" ]; then
            die "some files in $DIR could not be deleted:$_stuck." "cd $(qp "$DIR") && sudo rm -rf --one-file-system --$_stuck"
        fi
        rm -f "$DIR/$RECORD_NAME"
        release_lock
        if rmdir "$DIR" 2>/dev/null; then say "Deleted $DIR."
        else
            # shellcheck disable=SC2012  # names for a message only
            _left="$(ls -A "$DIR" 2>/dev/null | head -n 5 | paste -sd, - | sed 's/,/, /g')"
            say "Left $(tilde "$DIR") in place: it also holds $_left."
        fi
    else
        ir_set state uninstalled
        say "Start it again with: $HELPER start   (or remove everything: $HELPER uninstall --delete-data)"
    fi
    [ -n "$_img" ] && say "The image stays on this computer; remove it with: docker image rm ${_img%%@*}"
    return 0
}

# --------------------------------------------------------------------------------------- agents
# `accession agent ...` connects an AI agent (docs/agent-guide.md). The token's secret travels
# only through pipes: `accession-admin tokens create|rotate --token-only` prints it on stdout into
# this script's memory, and printf (a shell builtin, so never in any process's arguments) writes
# it into a pipe read by a small writer that runs as the agent's account (sudo -H -u), or into
# agents/NAME.env (0600). It never reaches the terminal, an argument list, or a file that anyone
# but its owner can read. The scripts below run as the agent's account; they take only
# non-secret values as arguments.

# Run as the agent's account: one line per check, "ok KEY" or "FAIL KEY". $1 install dir,
# $2 the Docker socket. (docs/deployment.md §2a, "Agent tokens and accessionctl", step 2)
# shellcheck disable=SC2016  # a script for another shell: it expands there
AGENT_ISOLATION_SCRIPT='cd / 2>/dev/null || true
if id -nG 2>/dev/null | tr " " "\n" | grep -qx docker; then echo "FAIL docker-group"; else echo "ok docker-group"; fi
if { command -v docker >/dev/null 2>&1 && docker ps >/dev/null 2>&1; } || [ -w "$2" ]; then echo "FAIL docker-access"; else echo "ok docker-access"; fi
if ls "$1/data" >/dev/null 2>&1; then echo "FAIL data"; else echo "ok data"; fi
if cat "$1/.env" >/dev/null 2>&1; then echo "FAIL env"; else echo "ok env"; fi
if sudo -n true >/dev/null 2>&1; then echo "FAIL sudo"; else echo "ok sudo"; fi'

# Run as the agent's account, the token on stdin: ~/.config/accession/token and env (0600), and
# ACCESSION_TOKEN in ~/.hermes/.env (0600, its other lines kept) as the guide's 4.2 helper does.
# $1 URL, $2 hermes (auto|yes|no), $3 agent name.
# shellcheck disable=SC2016  # a script for another shell: it expands there
AGENT_WRITER_SCRIPT='set -eu
umask 077
cd "$HOME"
token=""
IFS= read -r token || true
case "$token" in acc_*) ;; *) echo "no token arrived on standard input" >&2; exit 1 ;; esac
case "$token" in *[!A-Za-z0-9_-]*) echo "the token has unexpected characters" >&2; exit 1 ;; esac
d="$HOME/.config/accession"
mkdir -p "$d"
chmod 700 "$d"
printf "%s\n" "$token" >"$d/token.new"
chmod 600 "$d/token.new"
mv -f "$d/token.new" "$d/token"
{ printf "# Accession agent %s, written by: accession agent add. The token is in %s\n" "$3" "$d/token"
  printf "ACCESSION_URL=%s\n" "$1"; } >"$d/env.new"
chmod 600 "$d/env.new"
mv -f "$d/env.new" "$d/env"
echo "token $d/token"
h="$2"
if [ "$h" = auto ]; then if [ -d "$HOME/.hermes" ]; then h=yes; else h=no; fi; fi
if [ "$h" = yes ]; then
    mkdir -p "$HOME/.hermes"
    touch "$HOME/.hermes/.env"
    grep -v "^ACCESSION_TOKEN=" "$HOME/.hermes/.env" >"$HOME/.hermes/.env.new" || true
    printf "ACCESSION_TOKEN=%s\n" "$token" >>"$HOME/.hermes/.env.new"
    chmod 600 "$HOME/.hermes/.env.new"
    mv -f "$HOME/.hermes/.env.new" "$HOME/.hermes/.env"
    echo "hermes $HOME/.hermes/.env"
fi'

# Run as the agent's account, the tar of `accession-admin clients export` on stdin: installs the
# skill and accessionctl from the image's wheels, offline. Prints "skill DIR", "cli HOW PATH
# VERSION" or "cli-none REASON". $1 skills dir (auto|no|DIR), $2 hermes (auto|yes|no), $3 cli
# (yes|no), $4 network allowed for uv to fetch Python 3.12 (0|1).
# shellcheck disable=SC2016  # a script for another shell: it expands there
AGENT_CLIENTS_SCRIPT='set -u
umask 022
cd "$HOME" || exit 1
t="$(mktemp -d "${TMPDIR:-/tmp}/accession-clients.XXXXXX")" || exit 1
done_() { rm -rf "$t"; }
trap done_ EXIT
tar -xf - -C "$t" 2>/dev/null || { echo "cli-none the client bundle could not be unpacked"; exit 0; }
h="$2"
if [ "$h" = auto ]; then if [ -d "$HOME/.hermes" ]; then h=yes; else h=no; fi; fi
s="$1"
if [ "$s" = auto ]; then if [ "$h" = yes ]; then s="$HOME/.hermes/skills"; else s=no; fi; fi
if [ "$s" != no ] && [ -d "$t/agent-skill/accession" ]; then
    if mkdir -p "$s" && rm -rf "$s/accession.new" && cp -R "$t/agent-skill/accession" "$s/accession.new" \
        && rm -rf "$s/accession" && mv "$s/accession.new" "$s/accession"; then echo "skill $s/accession"
    else echo "skill-failed $s"; fi
fi
[ "$3" = yes ] || exit 0
w=""
for f in "$t"/accessionctl-*.whl; do [ -f "$f" ] && w="$f"; done
[ -n "$w" ] || { echo "cli-none the image has no accessionctl wheel"; exit 0; }
PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
export PATH
log="$t/install.log"
: >"$log"
py=""
for c in python3.12 python3; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c "import sys; sys.exit(sys.version_info[:2] != (3, 12))" >/dev/null 2>&1; then
        py="$(command -v "$c")"; break
    fi
done
how=""
if command -v uv >/dev/null 2>&1; then
    if [ "$4" = 1 ]; then
        uv tool install --force --python 3.12 --no-index --find-links "$t/wheels" "$w" >>"$log" 2>&1 && how=uv
    else
        UV_PYTHON_DOWNLOADS=never uv tool install --force --offline --python 3.12 --no-index --find-links "$t/wheels" "$w" >>"$log" 2>&1 && how=uv
    fi
fi
if [ -z "$how" ] && [ -n "$py" ] && command -v pipx >/dev/null 2>&1; then
    PIP_NO_INDEX=1 PIP_FIND_LINKS="$t/wheels" pipx install --force --python "$py" "$w" >>"$log" 2>&1 && how=pipx
fi
if [ -z "$how" ] && [ -n "$py" ]; then
    v="$HOME/.local/share/accession/venv"
    rm -rf "$v"
    if mkdir -p "$HOME/.local/share/accession" "$HOME/.local/bin" && "$py" -m venv "$v" >>"$log" 2>&1 \
        && "$v/bin/python" -m pip install --quiet --disable-pip-version-check --no-index --find-links "$t/wheels" "$w" >>"$log" 2>&1 \
        && ln -sf "$v/bin/accessionctl" "$HOME/.local/bin/accessionctl"; then how=venv; else rm -rf "$v"; fi
fi
if [ -n "$how" ]; then
    p="$(command -v accessionctl 2>/dev/null || echo "$HOME/.local/bin/accessionctl")"
    ver="$("$p" --version 2>/dev/null | awk "{print \$NF}")"
    echo "cli $how $p ${ver:-?}"
elif ! command -v uv >/dev/null 2>&1 && [ -z "$py" ]; then
    echo "cli-none no-tool"
else
    echo "cli-none $(tail -n 1 "$log")"
fi'

# Run as the agent's account (or as you for an env file): checks the token over REST and, when
# MCP is on, over /mcp. Prints "ok rest", "ok mcp", "FAIL rest|mcp WHY" or "skip ...".
# $1 URL, $2 MCP (on|off), $3 the token file, $4 its kind (file|env), $5 the MCP initialize body.
# shellcheck disable=SC2016  # a script for another shell: it expands there
AGENT_VERIFY_SCRIPT='cd "$HOME" 2>/dev/null || cd /
PATH="$HOME/.local/bin:$PATH"
export PATH
tok=""
if [ "$4" = env ]; then tok="$(sed -n "s/^ACCESSION_TOKEN=//p" "$3" 2>/dev/null | tail -n 1)"
else IFS= read -r tok <"$3" 2>/dev/null || true; fi
[ -n "$tok" ] || { echo "FAIL rest the token file $3 is missing or empty"; exit 0; }
if [ "$4" = file ] && command -v accessionctl >/dev/null 2>&1; then
    if out="$(ACCESSION_URL="$1" accessionctl auth check --token-file "$3" 2>&1)"; then echo "ok rest accessionctl"
    else echo "FAIL rest $(printf "%s" "$out" | tail -n 1)"; exit 0; fi
    if [ "$2" = on ]; then
        ACCESSION_URL="$1" accessionctl mcp --token-file "$3" </dev/null >/dev/null 2>&1
        rc=$?
        if [ "$rc" = 0 ]; then echo "ok mcp accessionctl"; else echo "FAIL mcp accessionctl mcp exited with $rc"; fi
    else echo "skip mcp off"; fi
    exit 0
fi
command -v curl >/dev/null 2>&1 || { echo "skip rest curl is not installed"; exit 0; }
code="$(printf "header = \"Authorization: Bearer %s\"\n" "$tok" | curl -s -o /dev/null -w "%{http_code}" --max-time 10 -K - "$1/api/v1/auth/me" 2>/dev/null)"
if [ "$code" = 200 ]; then echo "ok rest curl"; else echo "FAIL rest HTTP ${code:-000} from $1/api/v1/auth/me"; exit 0; fi
if [ "$2" != on ]; then echo "skip mcp off"; exit 0; fi
code="$( { printf "header = \"Authorization: Bearer %s\"\n" "$tok"
           printf "header = \"Content-Type: application/json\"\nheader = \"Accept: application/json, text/event-stream\"\n"; } \
    | curl -s -o /dev/null -w "%{http_code}" --max-time 10 -K - --data "$5" "$1/mcp" 2>/dev/null)"
if [ "$code" = 200 ]; then echo "ok mcp curl"; else echo "FAIL mcp HTTP ${code:-000} from $1/mcp"; fi'

MCP_INIT='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"accession-agent-check","version":"1"}}}'

usage_agent() {
    cat <<EOF
Connect an AI agent to Accession (docs/agent-guide.md).

Usage: $HELPER agent COMMAND [NAME] [options]

  add NAME [options]       create the agent and its token, hand the token over, install the
                           CLI and the skill, and check the connection
      --user ACCOUNT       the agent runs on this computer as ACCOUNT (for example hermes):
                           check that ACCOUNT is isolated, then write its files (needs sudo)
      --access LEVEL       read | propose | write (default propose: it reads, and its changes
                           wait for a person to approve them in Review)
      --sponsor USERNAME   whose rights the agent borrows (default: the only administrator)
      --url URL            the address the agent uses (default: http://127.0.0.1:PORT with
                           --user, else this install's best address)
      --hermes, --no-hermes
                           set ACCESSION_TOKEN in ~ACCOUNT/.hermes/.env (default: when
                           ~ACCOUNT/.hermes exists)
      --skills-dir DIR     install the agent skill as DIR/accession (default with Hermes:
                           ~ACCOUNT/.hermes/skills)
      --no-cli             do not install accessionctl for ACCOUNT
      --skip-isolation-check
                           go on although ACCOUNT failed an isolation check (not recommended)
      --replace            ACCOUNT already holds a token for another Accession: replace it
      -y, --yes            never ask
  list                     agents, their access, when each was last used, and whether MCP is on
  check NAME               run the isolation and connection checks again
  rotate NAME              a new secret, handed over the same way (the old one stops working)
  access NAME LEVEL        change what it may do (read | propose | write); the secret stays,
                           and it prints the config block with the new tool list
  remove NAME [--purge]    revoke the token (you type NAME to confirm); --purge also deletes the
                           token file, the skill and accessionctl from the agent's account

Without --user the token goes into $(tilde "$DIR")/agents/NAME.env (mode 0600) for you to hand on.
EOF
}

# admin ARGS: the app's admin command in its container. Exit 76 (restore_unfinished: while the
# app's journal says a restore did not finish, it runs no command but a restore, doctor, qr and
# clients) is said at once, on the terminal, whatever the caller does with its output.
admin() {
    _adr=0
    { _ade="$(dc exec -T accession accession-admin "$@" 2>&1 1>&3)" || _adr=$?; } 3>&1
    if [ "$_adr" = 76 ]; then admin_refused "$1"
    elif [ -n "$_ade" ]; then printf '%s\n' "$_ade" | pinned >&2; fi
    return "$_adr"
}
# admin_refused WHAT: the app refused WHAT (76). The journal says why; on stderr as it was when
# the helper began (fd 4), so that a caller that hides the command's output cannot hide this.
admin_refused() {
    if journal_status && [ "$J_STATE" = started ]; then
        { printf '\nAccession: the app refused "%s": its catalog is part-restored (%s did not finish), and until a whole backup is restored it runs nothing else.\n' "$1" "$(journal_who)"
          if [ -n "$(ir_get op)" ]; then op_text; else printf '  Restore one with:  %s restore NAME   (%s status lists the backups)\n' "$HELPER" "$HELPER"; fi; } >&4 || true
    elif [ -n "$J_WHY" ]; then
        { printf '\nAccession: the app refused "%s" (exit status 76), and %s.\n' "$1" "$J_WHY"; journal_check | sed 's/^/  /'; } >&4 || true
    else
        printf '\nAccession: the app refused "%s" (exit status 76); %s status says how it is.\n' "$1" "$HELPER" >&4 || true
    fi
}
valid_agent_name() { case "$1" in "" | [!a-z0-9]* | *[!a-z0-9_-]*) return 1 ;; esac; [ "${#1}" -le 40 ]; }
valid_account() { case "$1" in "" | -* | *[!A-Za-z0-9._-]*) return 1 ;; esac; }
access_scopes() {
    case "$1" in
        read) echo "catalog:read" ;;
        propose) echo "catalog:read proposals:write" ;;
        write) echo "catalog:read catalog:write proposals:write" ;;
        *) return 1 ;;
    esac
}
access_text() {
    case "$1" in
        read) echo "reads the catalog" ;;
        propose) echo "reads the catalog; its changes wait for a person to approve them" ;;
        write) echo "reads and changes the catalog; changes that need review become proposals" ;;
        *) echo "scopes set by hand" ;;
    esac
}
# The access levels manage these scopes only; any other scope a token holds (activity:read, ...)
# is the person's own choice and stays as it is.
MANAGED_SCOPES='catalog:read|catalog:write|proposals:write'
# access_of "a,b,c": the --access level the managed scopes in a list match, or custom.
access_of() {
    _lvl=custom
    case ",$1," in *,catalog:write,*) _lvl="write" ;; *,proposals:write,*) _lvl="propose" ;; *,catalog:read,*) _lvl="read" ;; esac
    _want="$(access_scopes "$_lvl" 2>/dev/null | tr ' ' '\n' | sort | paste -sd, - || true)"
    _have="$(printf '%s\n' "$1" | tr ',' '\n' | grep -xE "$MANAGED_SCOPES" | sort | paste -sd, - || true)"
    if [ "$_want" = "$_have" ]; then echo "$_lvl"; else echo custom; fi
}
agent_rec() { printf '%s/agents/%s.agent\n' "$DIR" "$1"; }
rec_get() {
    _rf="$(agent_rec "$1")"
    [ -f "$_rf" ] || return 0
    sed -n "s/^$2=//p" "$_rf" | tail -n 1
}
agents_dir() {
    { mkdir -p "$DIR/agents" && chmod 0700 "$DIR/agents"; } || die "could not make $(tilde "$DIR")/agents." "ls -ld $(qp "$DIR")"
    ir_add dir agents
}
# rec_set NAME KEY VALUE: change one line of NAME's record (when there is one).
rec_set() {
    _rf="$(agent_rec "$1")"
    [ -f "$_rf" ] || return 0
    { { grep -v "^$2=" "$_rf" || true; printf '%s=%s\n' "$2" "$3"; } >"$_rf.tmp" && mv "$_rf.tmp" "$_rf"; } \
        || die "could not write $(tilde "$_rf")." "ls -l $(qp "$DIR/agents")"
}
# rec_write NAME KEY=VALUE...: where NAME's token went (no secret in it).
rec_write() {
    _rn="$1"
    shift
    agents_dir
    {
        printf '# Accession agent %s: where "accession agent" delivered its token. No secret here.\n' "$_rn"
        for _kv in "$@"; do printf '%s\n' "$_kv"; done
    } >"$(agent_rec "$_rn").tmp"
    mv "$(agent_rec "$_rn").tmp" "$(agent_rec "$_rn")"
}
as_agent() { _aa="$1"; shift; sudo -H -u "$_aa" -- "$@"; }
SUDO_READY=0
need_sudo() {
    [ "$SUDO_READY" = 1 ] && return 0
    have sudo || die "sudo is not installed, and acting as $1 needs it." "" \
        "Or leave out --user: the token then goes into an env file in $(tilde "$DIR")/agents."
    step "Using sudo to act as $1 (to check that it is isolated and to write its files)"
    if ! sudo -n -H -u "$1" -- true >/dev/null 2>&1; then
        [ "$INTERACTIVE" = 1 ] || die "sudo needs your password, and there is no terminal to ask for it." \
            "sudo -v && $HELPER agent $AGENT_CMD $AGENT_NAME --user $1"
        sudo -v || die "sudo refused (wrong password, or you may not use sudo)." "sudo -v"
    fi
    SUDO_READY=1
}
need_running() {
    load_settings
    journal_gate "$HELPER agent $AGENT_CMD" ask
    [ "$(container_state)" = running ] || die "Accession is not running." "$HELPER start"
}
need_root_free() {
    [ "$(id -u)" != 0 ] || die "run this as the user who installed Accession, not as root; it asks for sudo only for the steps that need it." \
        "$HELPER agent $AGENT_CMD${AGENT_NAME:+ $AGENT_NAME}"
}
mcp_state() {
    _ms="$(admin mcp status 2>/dev/null || true)"
    case "$_ms" in
        *"= true"*) echo on ;;
        *"= false (environment)"*) echo locked ;;
        *"= false"*) echo off ;;
        *) echo unknown ;;
    esac
}
# token_line NAME: the `tokens list` line of NAME's token that is not revoked (empty if none).
token_line() {
    admin tokens list 2>/dev/null | awk -v a="agent:$1" '$3 == a && $4 != "REVOKED" { print; exit }'
}
field() { printf '%s\n' "$1" | tr ' ' '\n' | sed -n "s/^$2=//p" | head -n 1; }

# isolation_check ACCOUNT: ISO_REPORT holds one line per check; 0 when every check passed.
isolation_check() {
    _acct="$1"
    ISO_FIX=""
    _fails=0
    _sock="${ACCESSION_DOCKER_SOCKET:-/var/run/docker.sock}"
    _res="$(as_agent "$_acct" sh -c "$AGENT_ISOLATION_SCRIPT" accession-check "$DIR" "$_sock" 2>/dev/null || true)"
    ISO_REPORT=""
    _row() {
        if [ "$1" = ok ]; then ISO_REPORT="$ISO_REPORT$(printf '      ok    %s' "$2")
"
        else
            ISO_REPORT="$ISO_REPORT$(printf '      FAIL  %s' "$2")
"
            [ -n "$3" ] && ISO_REPORT="$ISO_REPORT$(printf '            fix: %s' "$3")
"
            [ -n "$ISO_FIX" ] || ISO_FIX="$3"
            _fails=$((_fails + 1))
        fi
    }
    _st() { case "$_res" in *"ok $1"*) echo ok ;; *) echo FAIL ;; esac; }
    if [ "$(_st docker-group)" = ok ]; then _row ok "not in the docker group"
    else _row FAIL "$_acct is in the docker group, which controls Docker like root" "sudo gpasswd -d $_acct docker"; fi
    if [ "$(_st docker-access)" = ok ]; then _row ok "cannot use Docker"
    else _row FAIL "$_acct can use Docker (through $_sock)" "remove $_acct from the group that owns $_sock (see: ls -l $_sock)"; fi
    if [ "$(_st data)" = ok ]; then _row ok "cannot read $(tilde "$DIR")/data"
    else _row FAIL "$_acct can read $(tilde "$DIR")/data" "chmod 700 $DIR/data"; fi
    if [ "$(_st env)" = ok ]; then _row ok "cannot read $(tilde "$DIR")/.env"
    else _row FAIL "$_acct can read $(tilde "$DIR")/.env" "chmod 600 $DIR/.env"; fi
    if [ "$(_st sudo)" = ok ]; then _row ok "has no passwordless sudo"
    else _row FAIL "$_acct can use sudo without a password" "sudo -l -U $_acct  (then remove that rule with: sudo visudo)"; fi
    _auid="$(id -u "$_acct" 2>/dev/null || echo '?')"
    _puid="$(env_get PUID)"
    _puid="${_puid:-1000}"
    if [ "$_auid" != "$_puid" ]; then _row ok "UID $_auid is not the container's UID ($_puid)"
    else _row FAIL "$_acct has UID $_auid, the UID the container runs as, so it owns the catalog's files" \
        "use another account for the agent (sudo adduser --disabled-password --gecos '' <name>)"; fi
    [ -n "$_res" ] || _row FAIL "the checks could not run as $_acct" "sudo -H -u $_acct true"
    ISO_FAILS="$_fails"
    [ "$_fails" -eq 0 ]
}

agent_need_account() {
    valid_account "$1" || die "'$1' is not an account name." "$HELPER agent add $AGENT_NAME --user hermes"
    id -u "$1" >/dev/null 2>&1 || die "there is no account named $1 on this computer." \
        "sudo adduser --disabled-password --gecos '' $1" "(or use the account your agent already runs as)"
    [ "$1" != "$(id -un 2>/dev/null)" ] || die "$1 is your own account; the agent needs an account of its own." \
        "sudo adduser --disabled-password --gecos '' $AGENT_NAME"
}

# agent_isolation ACCOUNT SKIP: runs the checks, dies on a failure unless SKIP is 1.
agent_isolation() {
    need_sudo "$1"
    if isolation_check "$1"; then
        step "$1 is isolated from Accession (all 6 checks passed: no Docker, no data/ or .env, no sudo, own UID)"
        return 0
    fi
    say "  - $1 failed isolation checks:"
    printf '%s' "$ISO_REPORT"
    if [ "$2" = 1 ]; then
        warn "$1 failed $ISO_FAILS isolation check(s); going on because of --skip-isolation-check."
        return 0
    fi
    die "$1 is not isolated from Accession ($ISO_FAILS check(s) failed, above), so nothing was created." \
        "$ISO_FIX" "Then run this again. (To accept the risk instead, add --skip-isolation-check.)"
}

# agent_deliver NAME: hands AGENT_TOKEN to AGENT_USER's files, or to agents/NAME.env.
agent_deliver() {
    if [ -n "$AGENT_USER" ]; then
        _dout="$(printf '%s\n' "$AGENT_TOKEN" | as_agent "$AGENT_USER" sh -c "$AGENT_WRITER_SCRIPT" accession-agent \
            "$AGENT_URL" "$AGENT_HERMES" "$1" 2>"$SRC/deliver.err")" || return 1
        AGENT_TOKEN_FILE="$(printf '%s\n' "$_dout" | sed -n 's/^token //p')"
        AGENT_HERMES_ENV="$(printf '%s\n' "$_dout" | sed -n 's/^hermes //p')"
        [ -n "$AGENT_TOKEN_FILE" ]
    else
        agents_dir
        _ef="$DIR/agents/$1.env"
        {
            printf '# Accession agent %s: its address and token. Keep this file private (mode 0600);\n' "$1"
            printf '# hand it to the agent without pasting the token into a chat or a command line.\n'
            printf 'ACCESSION_URL=%s\n' "$AGENT_URL"
            printf 'ACCESSION_TOKEN=%s\n' "$AGENT_TOKEN"
        } >"$_ef.tmp" && chmod 0600 "$_ef.tmp" && mv "$_ef.tmp" "$_ef" || return 1
        AGENT_TOKEN_FILE="$_ef"
        AGENT_HERMES_ENV=""
    fi
}

# agent_verify: "ok"/"FAIL" lines from AGENT_VERIFY_SCRIPT; sets VERIFY_OK and VERIFY_TEXT.
agent_verify() {
    _mcp="$1"
    if [ -n "$AGENT_USER" ]; then
        _vout="$(as_agent "$AGENT_USER" sh -c "$AGENT_VERIFY_SCRIPT" accession-verify "$AGENT_URL" "$_mcp" \
            "$AGENT_TOKEN_FILE" file "$MCP_INIT" 2>/dev/null || true)"
        _who="$AGENT_USER"
    else
        _vout="$(sh -c "$AGENT_VERIFY_SCRIPT" accession-verify "$AGENT_URL" "$_mcp" "$AGENT_TOKEN_FILE" env "$MCP_INIT" 2>/dev/null || true)"
        _local="http://127.0.0.1:$HTTP_PORT"
        if [ "$AGENT_URL" != "$_local" ] && ! printf '%s\n' "$_vout" | grep -q '^ok rest'; then
            # The agent's address may not answer from here (a tailnet or LAN name): try loopback.
            _lout="$(sh -c "$AGENT_VERIFY_SCRIPT" accession-verify "$_local" "$_mcp" "$AGENT_TOKEN_FILE" env "$MCP_INIT" 2>/dev/null || true)"
            if printf '%s\n' "$_lout" | grep -q '^ok rest' || printf '%s\n' "$_vout" | grep -q 'HTTP 000'; then
                _vout="$_lout"
                VERIFY_NOTE=" (checked at $_local: $AGENT_URL did not answer from this computer)"
            fi
        fi
        _who="the token in $(tilde "$AGENT_TOKEN_FILE")"
    fi
    VERIFY_OK=1
    case "$_vout" in *"FAIL "* | "") VERIFY_OK=0 ;; esac
    printf '%s\n' "$_vout" | grep -q '^ok rest' || VERIFY_OK=0
    _what="REST"
    printf '%s\n' "$_vout" | grep -q '^ok mcp' && _what="REST and MCP"
    _via="$(printf '%s\n' "$_vout" | sed -n 's/^ok rest //p')"
    if [ "$VERIFY_OK" = 1 ]; then
        VERIFY_TEXT="Checked: $_who reached $AGENT_URL as agent:$AGENT_NAME ($_what answer, via $_via)${VERIFY_NOTE:-}"
    else
        VERIFY_TEXT="$(printf '%s\n' "$_vout" | sed -n 's/^FAIL [a-z]* //p' | head -n 1)"
        VERIFY_TEXT="The check failed: ${VERIFY_TEXT:-no answer}"
    fi
}

agent_clients() {
    # $1 account; sets CLIENTS_OUT (the installer's lines).
    CLIENTS_OUT=""
    if ! admin clients info >/dev/null 2>&1; then
        CLIENTS_OUT="cli-none this Accession image ships no client bundle"
        return 0
    fi
    _net=0
    while :; do
        CLIENTS_OUT="$(admin clients export 2>/dev/null | as_agent "$1" sh -c "$AGENT_CLIENTS_SCRIPT" accession-clients \
            "$AGENT_SKILLS" "$AGENT_HERMES" "$AGENT_CLI" "$_net" 2>/dev/null || true)"
        case "$CLIENTS_OUT" in *"cli-none no-tool"*) ;; *) return 0 ;; esac
        [ "$_net" = 0 ] && [ "$INTERACTIVE" = 1 ] || return 0
        ask "accessionctl needs uv or Python 3.12 for $1, and neither is there. Install uv for $1 now (it downloads and runs https://astral.sh/uv/install.sh, and Python 3.12 if needed)?" n || return 0
        # shellcheck disable=SC2016  # $HOME of the agent's account
        as_agent "$1" sh -c 'cd "$HOME" && curl -LsSf https://astral.sh/uv/install.sh | sh' >/dev/null 2>&1 </dev/null \
            || { warn "installing uv for $1 failed."; return 0; }
        _net=1
    done
}

agent_snippet() {
    admin tokens snippet "$1" --agent-url "$AGENT_URL" --format hermes-http 2>/dev/null
}

cmd_agent_add() {
    AGENT_NAME="${1:-}"
    [ -n "$AGENT_NAME" ] && shift
    valid_agent_name "$AGENT_NAME" || die "an agent needs a name: lowercase letters, digits, - and _ (up to 40), like malcador." \
        "$HELPER agent add malcador --user hermes"
    AGENT_USER=""
    _access=propose
    _sponsor=""
    _url=""
    AGENT_HERMES=auto
    AGENT_SKILLS=auto
    AGENT_CLI=yes
    _skip=0
    _replace=0
    while [ $# -gt 0 ]; do
        case "$1" in
            --replace) _replace=1 ;;
            --user) [ $# -ge 2 ] || die "--user needs an account name." "$HELPER agent add $AGENT_NAME --user hermes"; AGENT_USER="$2"; shift ;;
            --user=*) AGENT_USER="${1#*=}" ;;
            --access) [ $# -ge 2 ] || die "--access needs read, propose or write." "$HELPER agent add $AGENT_NAME --access propose"; _access="$2"; shift ;;
            --access=*) _access="${1#*=}" ;;
            --sponsor) [ $# -ge 2 ] || die "--sponsor needs a username." "$HELPER agent add $AGENT_NAME --sponsor <username>"; _sponsor="$2"; shift ;;
            --sponsor=*) _sponsor="${1#*=}" ;;
            --url) [ $# -ge 2 ] || die "--url needs an address." "$HELPER agent add $AGENT_NAME --url https://catalog.example.net"; _url="$2"; shift ;;
            --url=*) _url="${1#*=}" ;;
            --hermes) AGENT_HERMES=yes ;;
            --no-hermes) AGENT_HERMES=no ;;
            --skills-dir) [ $# -ge 2 ] || die "--skills-dir needs a directory." "$HELPER agent add $AGENT_NAME --skills-dir ~/.hermes/skills"; AGENT_SKILLS="$2"; shift ;;
            --skills-dir=*) AGENT_SKILLS="${1#*=}" ;;
            --no-cli) AGENT_CLI=no ;;
            --skip-isolation-check) _skip=1 ;;
            -y | --yes) ASSUME_YES=1 ;;
            *) die "unknown option for agent add: $1" "$HELPER agent help" ;;
        esac
        shift
    done
    _scopes="$(access_scopes "$_access")" || die "--access must be read, propose or write (not $_access)." "$HELPER agent add $AGENT_NAME --access propose"
    case "$_url" in "" | http://* | https://*) ;; *) die "--url must start with http:// or https://." "$HELPER agent add $AGENT_NAME --url https://catalog.example.net" ;; esac
    case "$_sponsor" in *[!A-Za-z0-9._-]*) die "--sponsor must be a username." "$HELPER agent add $AGENT_NAME --sponsor <username>" ;; esac
    case "$AGENT_SKILLS" in auto | /*) ;; *) die "--skills-dir must be an absolute path." "$HELPER agent add $AGENT_NAME --skills-dir /home/<account>/.hermes/skills" ;; esac
    if [ -z "$AGENT_USER" ] && { [ "$AGENT_HERMES" = yes ] || [ "$AGENT_SKILLS" != auto ]; }; then
        die "--hermes and --skills-dir need --user ACCOUNT (the account the agent runs as)." "$HELPER agent add $AGENT_NAME --user hermes"
    fi
    need_root_free
    open_tty
    need_running
    say "Connecting the agent \"$AGENT_NAME\" ($_access: $(access_text "$_access"))"

    # 1. The instance must be claimed.
    case "$(setup_state)" in
        claimed) ;;
        pending) die "Accession is not set up yet: finish setup first (create the administrator account), then run this again." "$HELPER setup-link" ;;
        *) die "Accession did not answer, so the agent was not added." "$HELPER status" ;;
    esac
    if [ -n "$(token_line "$AGENT_NAME")" ]; then
        die "an agent named $AGENT_NAME already exists." "$HELPER agent rotate $AGENT_NAME" \
            "(rotate gives it a new secret; or remove it first: $HELPER agent remove $AGENT_NAME)"
    fi
    SRC="$(mktemp -d "${TMPDIR:-/tmp}/accession-agent.XXXXXX")"
    set_traps

    # The agent's account: isolated, or nothing is created.
    if [ -n "$AGENT_USER" ]; then
        agent_need_account "$AGENT_USER"
        agent_isolation "$AGENT_USER" "$_skip"
        AGENT_URL="${_url:-http://127.0.0.1:$HTTP_PORT}"
    else
        detect_addresses
        print_addresses >/dev/null
        AGENT_URL="${_url:-$BEST_URL}"
    fi
    AGENT_URL="${AGENT_URL%/}"
    # The account may already hold a token for another Accession (a second install here): one
    # account keeps one token, so replacing it is the person's decision.
    if [ -n "$AGENT_USER" ] && [ "$_replace" != 1 ]; then
        # shellcheck disable=SC2016  # $HOME of the agent's account
        _held="$(as_agent "$AGENT_USER" sh -c 'sed -n "s/^ACCESSION_URL=//p" "$HOME/.config/accession/env" 2>/dev/null | tail -n 1' 2>/dev/null || true)"
        if [ -n "$_held" ] && [ "${_held%/}" != "$AGENT_URL" ]; then
            die "$AGENT_USER already holds a token for another Accession ($_held); one account keeps one token, so nothing was created." \
                "$HELPER agent add $AGENT_NAME --user $AGENT_USER --replace" \
                "(--replace gives $AGENT_USER this install's token instead; then remove its agent on the other Accession.)"
        fi
    fi

    # 2. The agent and its token, inside the server. The secret goes into memory only.
    _desc="added with accession agent add${AGENT_USER:+ for the account $AGENT_USER}"
    while :; do
        set -- tokens create --name "$AGENT_NAME" --description "$_desc" --token-only
        for _s in $_scopes; do set -- "$@" --scope "$_s"; done
        [ -n "$_sponsor" ] && set -- "$@" --sponsor "$_sponsor"
        if AGENT_TOKEN="$(admin "$@" 2>"$SRC/create.err")"; then break; fi
        _why="$(grep -v '^agent:' "$SRC/create.err" | tail -n 1 | sed 's/^error: //')"
        case "$_why" in
            *"pass --sponsor"*)
                if [ "$INTERACTIVE" = 1 ] && [ -z "$_sponsor" ]; then
                    printf 'There is more than one administrator. Whose rights does %s borrow (a username)? ' "$AGENT_NAME" >&2
                    read -r _sponsor <&3 || _sponsor=""
                    case "$_sponsor" in "" | *[!A-Za-z0-9._-]*) die "no username given, so the agent was not added." "$HELPER agent add $AGENT_NAME --sponsor <username>" ;; esac
                    continue
                fi
                die "there is more than one administrator, so say whose rights the agent borrows." "$HELPER agent add $AGENT_NAME --sponsor <username>" ;;
        esac
        die "the server did not create the agent: ${_why:-unknown error}" "$HELPER agent add $AGENT_NAME --access read" \
            "(see the scopes your sponsor may grant in Settings -> Agents)"
    done
    case "$AGENT_TOKEN" in
        acc_*) ;;
        *) die "the server answered without a token; nothing was handed over." "$HELPER agent remove $AGENT_NAME" ;;
    esac
    step "Created agent:$AGENT_NAME with $(printf '%s' "$_scopes" | sed 's/ /, /g')"
    STOP_NOTE="agent:$AGENT_NAME exists on the server, but its token may not have been handed over; remove it with: $HELPER agent remove $AGENT_NAME --yes"

    # 3. MCP on (unless MCP_ENABLED in .env says otherwise).
    _mcp="$(mcp_state)"
    case "$_mcp" in
        off)
            if admin mcp on >/dev/null 2>&1; then
                _mcp=on
                step "MCP was off: turned it on (Settings -> Let agents connect over MCP)"
            else warn "MCP could not be turned on; turn it on in Settings -> Let agents connect over MCP."; fi ;;
        on) step "MCP is on" ;;
        locked) warn "MCP_ENABLED=false in $(tilde "$DIR")/.env keeps MCP off; the agent can still use the REST API and accessionctl. To allow MCP, delete that line and run: $HELPER restart" ;;
        *) warn "could not tell whether MCP is on (Settings -> Let agents connect over MCP)." ;;
    esac

    # 4. Hand the token over.
    if ! agent_deliver "$AGENT_NAME"; then
        AGENT_TOKEN=""
        admin tokens revoke "$AGENT_NAME" --reason "accession agent add: hand-over failed" >/dev/null 2>&1 || true
        _why="$(tail -n 1 "$SRC/deliver.err" 2>/dev/null || true)"
        die "the token could not be stored${AGENT_USER:+ for $AGENT_USER}${_why:+: $_why}; it was revoked again." \
            "$HELPER agent add $AGENT_NAME${AGENT_USER:+ --user $AGENT_USER}"
    fi
    AGENT_TOKEN=""
    if [ -n "$AGENT_USER" ]; then
        step "Token stored for $AGENT_USER in $AGENT_TOKEN_FILE${AGENT_HERMES_ENV:+ and $AGENT_HERMES_ENV} (mode 0600)"
    else
        step "Token stored in $(tilde "$AGENT_TOKEN_FILE") (mode 0600) with ACCESSION_URL=$AGENT_URL"
    fi

    # 5. The skill and accessionctl, from the image (no PyPI, no GitHub).
    _skill=""
    _cli=""
    if [ -n "$AGENT_USER" ]; then
        agent_clients "$AGENT_USER"
        _skill="$(printf '%s\n' "$CLIENTS_OUT" | sed -n 's/^skill //p')"
        [ -n "$_skill" ] && step "Agent skill installed in $_skill"
        _cli="$(printf '%s\n' "$CLIENTS_OUT" | sed -n 's/^cli //p')"
        if [ -n "$_cli" ]; then
            # shellcheck disable=SC2086  # "HOW PATH VERSION", split on purpose
            set -- $_cli
            step "accessionctl $3 installed for $AGENT_USER ($1): $2"
        elif [ "$AGENT_CLI" = yes ]; then
            _why="$(printf '%s\n' "$CLIENTS_OUT" | sed -n 's/^cli-none //p')"
            [ "$_why" = no-tool ] && _why="it needs uv, pipx or Python 3.12 for $AGENT_USER"
            step "accessionctl was not installed (${_why:-unknown reason}); MCP over HTTP does not need it"
        fi
    fi
    rec_write "$AGENT_NAME" "ACCOUNT=$AGENT_USER" "URL=$AGENT_URL" "ACCESS=$_access" \
        "HERMES=${AGENT_HERMES_ENV:+yes}" "SKILL=$_skill" "CLI=$(printf '%s' "$_cli" | awk '{print $1" "$2}')"

    # 7. Check it, as the agent would connect.
    agent_verify "$_mcp"
    step "$VERIFY_TEXT"

    # 8. What is left for the person.
    _snip="$(agent_snippet "$AGENT_NAME" || true)"
    say ""
    if [ -n "$AGENT_HERMES_ENV" ]; then
        _cfg="$(dirname "$AGENT_HERMES_ENV")/config.yaml"
        say "One step is left for you: merge this block into $_cfg"
        say "(as $AGENT_USER: sudo -H -u $AGENT_USER \${EDITOR:-nano} $_cfg), then restart Hermes."
        say "It holds no secret: Hermes reads \${ACCESSION_TOKEN} from $AGENT_HERMES_ENV."
    elif [ -n "$AGENT_USER" ]; then
        say "One step is left for you: point the agent's MCP client at $AGENT_URL/mcp with the header"
        say "\"Authorization: Bearer <the token in $AGENT_TOKEN_FILE>\". For a Hermes-style config.yaml:"
    else
        say "One step is left for you: give the agent the two lines of $(tilde "$AGENT_TOKEN_FILE")"
        say "(copy the file; do not paste the token into a chat or a command line). For Hermes, put"
        say "ACCESSION_TOKEN into its ~/.hermes/.env and merge this block into its ~/.hermes/config.yaml:"
    fi
    if [ -n "$_snip" ]; then say ""; printf '%s\n' "$_snip"; else say "  (the block is in Settings -> Agents -> $AGENT_NAME -> Connect it)"; fi
    say ""
    say "Later: $HELPER agent check $AGENT_NAME | agent access $AGENT_NAME read|propose|write | agent remove $AGENT_NAME"
    [ "$VERIFY_OK" = 1 ] || die "the agent was added, but the connection check failed (above)." "$HELPER agent check $AGENT_NAME"
}

cmd_agent_list() {
    [ $# -eq 0 ] || die "'agent list' takes no options (got: $*)." "$HELPER agent list"
    need_running
    _tl="$(admin tokens list 2>/dev/null)" || die "could not read the agents from Accession." "$HELPER doctor"
    case "$(mcp_state)" in
        on) say "MCP (how agents connect): on" ;;
        off) say "MCP (how agents connect): off (turned on by: $HELPER agent add, or in Settings)" ;;
        locked) say "MCP (how agents connect): off (MCP_ENABLED=false in .env)" ;;
        *) say "MCP (how agents connect): unknown" ;;
    esac
    _rows="$(printf '%s\n' "$_tl" | awk '$3 ~ /^agent:/ && $4 != "REVOKED"')"
    if [ -z "$_rows" ]; then
        say "No agents yet. Add one with: $HELPER agent add <name> --user <account>"
        return 0
    fi
    printf '%-16s %-9s %-25s %s\n' AGENT ACCESS "LAST USED" "TOKEN HANDED TO"
    printf '%s\n' "$_rows" | while read -r _i _p _a _status _sp _sc _ex _lu; do
        _n="${_a#agent:}"
        _acc="$(access_of "${_sc#scopes=}")"
        [ "$_acc" = custom ] && _acc="custom (${_sc#scopes=})"
        [ "$_status" = ACTIVE ] || _acc="$_acc, $(printf '%s' "$_status" | tr '[:upper:]' '[:lower:]')"
        _acct="$(rec_get "$_n" ACCOUNT)"
        if [ -n "$_acct" ]; then _where="$_acct, on this computer"
        elif [ -f "$DIR/agents/$_n.env" ]; then _where="$(tilde "$DIR")/agents/$_n.env"
        else _where="(not by this helper)"; fi
        _lu="$(printf '%s\n' "${_lu#last_used=}" | sed 's/^\([0-9-]\{10\}\)T\([0-9]\{2\}:[0-9]\{2\}\).*/\1 \2 UTC/')"
        printf '%-16s %-9s %-25s %s\n' "$_n" "$_acc" "$_lu" "$_where"
    done
}

cmd_agent_check() {
    AGENT_NAME="${1:-}"
    valid_agent_name "$AGENT_NAME" || die "say which agent to check." "$HELPER agent check malcador"
    shift
    [ $# -eq 0 ] || die "'agent check' takes no options (got: $*)." "$HELPER agent check $AGENT_NAME"
    need_root_free
    open_tty
    need_running
    _bad=0
    say "Checking the agent \"$AGENT_NAME\""
    _line="$(token_line "$AGENT_NAME")"
    if [ -z "$_line" ]; then
        die "there is no agent named $AGENT_NAME." "$HELPER agent list"
    fi
    _status="$(printf '%s\n' "$_line" | awk '{print $4}')"
    _sc="$(field "$_line" scopes)"
    _lu="$(field "$_line" last_used | sed 's/^\([0-9-]\{10\}\)T\([0-9]\{2\}:[0-9]\{2\}\).*/\1 \2 UTC/')"
    if [ "$_status" = ACTIVE ]; then say "  ok    its token is active ($(access_of "$_sc"); last used $_lu)"
    else say "  FAIL  its token is $_status: $HELPER agent rotate $AGENT_NAME"; _bad=1; fi
    _mcp="$(mcp_state)"
    case "$_mcp" in
        on) say "  ok    MCP is on" ;;
        *) say "  FAIL  MCP is off: turn it on in Settings -> Let agents connect over MCP"; _bad=1 ;;
    esac
    AGENT_USER="$(rec_get "$AGENT_NAME" ACCOUNT)"
    AGENT_URL="$(rec_get "$AGENT_NAME" URL)"
    if [ -n "$AGENT_USER" ]; then
        agent_need_account "$AGENT_USER"
        need_sudo "$AGENT_USER"
        say "  Isolation of $AGENT_USER:"
        isolation_check "$AGENT_USER" || _bad=1
        printf '%s' "$ISO_REPORT"
        # shellcheck disable=SC2016  # $HOME of the agent's account
        AGENT_TOKEN_FILE="$(as_agent "$AGENT_USER" sh -c 'printf "%s\n" "$HOME/.config/accession/token"' 2>/dev/null || true)"
    elif [ -f "$DIR/agents/$AGENT_NAME.env" ]; then
        AGENT_TOKEN_FILE="$DIR/agents/$AGENT_NAME.env"
        [ -n "$AGENT_URL" ] || AGENT_URL="$(sed -n 's/^ACCESSION_URL=//p' "$AGENT_TOKEN_FILE" | tail -n 1)"
    else
        say "  skip  connection: this helper did not hand over its token (an agent made in Settings -> Agents, or an agent add that did not finish); to hand over a new one: $HELPER agent rotate $AGENT_NAME"
        [ "$_bad" = 0 ]
        return
    fi
    AGENT_URL="${AGENT_URL:-http://127.0.0.1:$HTTP_PORT}"
    agent_verify "$_mcp"
    if [ "$VERIFY_OK" = 1 ]; then say "  ok    ${VERIFY_TEXT#Checked: }"
    else say "  FAIL  ${VERIFY_TEXT#The check failed: }"; _bad=1; fi
    [ "$_bad" = 0 ] || die "the agent $AGENT_NAME has a problem (above)." "$HELPER agent check $AGENT_NAME"
}

cmd_agent_rotate() {
    AGENT_NAME="${1:-}"
    valid_agent_name "$AGENT_NAME" || die "say which agent gets a new secret." "$HELPER agent rotate malcador"
    shift
    AGENT_USER="$(rec_get "$AGENT_NAME" ACCOUNT)"
    AGENT_URL="$(rec_get "$AGENT_NAME" URL)"
    _skip=0
    while [ $# -gt 0 ]; do
        case "$1" in
            --user) [ $# -ge 2 ] || die "--user needs an account name." "$HELPER agent rotate $AGENT_NAME --user hermes"; AGENT_USER="$2"; shift ;;
            --user=*) AGENT_USER="${1#*=}" ;;
            --skip-isolation-check) _skip=1 ;;
            *) die "unknown option for agent rotate: $1" "$HELPER agent help" ;;
        esac
        shift
    done
    need_root_free
    open_tty
    need_running
    [ -n "$(token_line "$AGENT_NAME")" ] || die "there is no agent named $AGENT_NAME." "$HELPER agent list"
    SRC="$(mktemp -d "${TMPDIR:-/tmp}/accession-agent.XXXXXX")"
    set_traps
    AGENT_HERMES=auto
    [ "$(rec_get "$AGENT_NAME" HERMES)" = yes ] && AGENT_HERMES=yes
    if [ -n "$AGENT_USER" ]; then
        agent_need_account "$AGENT_USER"
        agent_isolation "$AGENT_USER" "$_skip"
        AGENT_URL="${AGENT_URL:-http://127.0.0.1:$HTTP_PORT}"
    else
        detect_addresses
        print_addresses >/dev/null
        [ -n "$AGENT_URL" ] || AGENT_URL="$(sed -n 's/^ACCESSION_URL=//p' "$DIR/agents/$AGENT_NAME.env" 2>/dev/null | tail -n 1)"
        AGENT_URL="${AGENT_URL:-$BEST_URL}"
    fi
    AGENT_TOKEN="$(admin tokens rotate "$AGENT_NAME" --token-only 2>"$SRC/rotate.err")" \
        || die "the server did not rotate the token: $(tail -n 1 "$SRC/rotate.err" | sed 's/^error: //')" "$HELPER agent list"
    case "$AGENT_TOKEN" in acc_*) ;; *) die "the server answered without a token." "$HELPER agent rotate $AGENT_NAME" ;; esac
    say "agent:$AGENT_NAME has a new secret; the old one no longer works."
    if ! agent_deliver "$AGENT_NAME"; then
        AGENT_TOKEN=""
        die "the new token could not be stored${AGENT_USER:+ for $AGENT_USER}: $(tail -n 1 "$SRC/deliver.err" 2>/dev/null)" \
            "$HELPER agent rotate $AGENT_NAME"
    fi
    AGENT_TOKEN=""
    if [ -n "$AGENT_USER" ]; then step "Stored for $AGENT_USER in $AGENT_TOKEN_FILE${AGENT_HERMES_ENV:+ and $AGENT_HERMES_ENV}"
    else step "Stored in $(tilde "$AGENT_TOKEN_FILE")"; fi
    if [ ! -f "$(agent_rec "$AGENT_NAME")" ]; then
        rec_write "$AGENT_NAME" "ACCOUNT=$AGENT_USER" "URL=$AGENT_URL" "ACCESS=" "HERMES=${AGENT_HERMES_ENV:+yes}" "SKILL=" "CLI="
    fi
    agent_verify "$(mcp_state)"
    step "$VERIFY_TEXT"
    [ -n "$AGENT_HERMES_ENV" ] && say "Restart Hermes so it reads the new ACCESSION_TOKEN."
    [ "$VERIFY_OK" = 1 ] || die "the connection check failed (above)." "$HELPER agent check $AGENT_NAME"
}

cmd_agent_access() {
    AGENT_NAME="${1:-}"
    valid_agent_name "$AGENT_NAME" || die "say which agent, and its new access: read, propose or write." "$HELPER agent access malcador read"
    shift
    _access="${1:-}"
    [ $# -gt 0 ] && shift
    _scopes="$(access_scopes "$_access")" || die "the access must be read, propose or write${_access:+ (not $_access)}." \
        "$HELPER agent access $AGENT_NAME propose"
    [ $# -eq 0 ] || die "'agent access' takes no options (got: $*)." "$HELPER agent access $AGENT_NAME $_access"
    need_root_free
    need_running
    _line="$(token_line "$AGENT_NAME")"
    [ -n "$_line" ] || die "there is no agent named $AGENT_NAME." "$HELPER agent list"
    _cur="$(field "$_line" scopes)"
    _was="$(access_of "$_cur")"
    _set="$( { printf '%s\n' "$_cur" | tr ',' '\n' | grep -vxE "$MANAGED_SCOPES" | grep . || true
               printf '%s\n' "$_scopes" | tr ' ' '\n'; } | paste -sd, - )"
    if [ "$_was" = "$_access" ]; then
        say "agent:$AGENT_NAME already has $_access access ($(access_text "$_access")); nothing changed."
        return 0
    fi
    _out="$(admin tokens scopes "$AGENT_NAME" --set "$_set" 2>&1)" \
        || die "the server did not change the access: $(printf '%s\n' "$_out" | tail -n 1 | sed 's/^error: //')" \
            "$HELPER agent access $AGENT_NAME read" "(see the scopes the sponsor may grant in Settings -> Agents)"
    say "agent:$AGENT_NAME: $_was -> $_access ($(access_text "$_access")). Its secret is unchanged."
    _lim="$(printf '%s\n' "$_out" | sed -n 's/^effective (limited by the sponsor): //p')"
    [ -n "$_lim" ] && warn "its sponsor does not hold all of these, so it may use only: $_lim"
    rec_set "$AGENT_NAME" ACCESS "$_access"
    AGENT_USER="$(rec_get "$AGENT_NAME" ACCOUNT)"
    AGENT_URL="$(rec_get "$AGENT_NAME" URL)"
    [ -n "$AGENT_URL" ] || AGENT_URL="$(sed -n 's/^ACCESSION_URL=//p' "$DIR/agents/$AGENT_NAME.env" 2>/dev/null | tail -n 1)"
    AGENT_URL="${AGENT_URL:-http://127.0.0.1:$HTTP_PORT}"
    _snip="$(agent_snippet "$AGENT_NAME" || true)"
    say ""
    if [ "$(rec_get "$AGENT_NAME" HERMES)" = yes ]; then
        say "The tools it may call changed: replace the accession entry under mcp_servers in"
        say "~$AGENT_USER/.hermes/config.yaml with this block, then restart Hermes so it loads the new list."
    else
        say "The tools it may call changed: replace the accession entry in the agent's MCP config with"
        say "this block (tools.include), then restart the agent runtime so it loads the new list."
    fi
    if [ -n "$_snip" ]; then say ""; printf '%s\n' "$_snip"; else say "  (the block is in Settings -> Agents -> $AGENT_NAME -> Connect it)"; fi
}

# Run as the agent's account by `agent remove --purge`. $1 skill dir, $2 how the CLI was
# installed (uv|pipx|venv), $3 hermes (yes|no).
# shellcheck disable=SC2016  # a script for another shell: it expands there
AGENT_PURGE_SCRIPT='cd "$HOME" || exit 1
PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
rm -f "$HOME/.config/accession/token" "$HOME/.config/accession/env" && echo "removed $HOME/.config/accession/token"
if [ "$3" = yes ] && [ -f "$HOME/.hermes/.env" ]; then
    grep -v "^ACCESSION_TOKEN=" "$HOME/.hermes/.env" >"$HOME/.hermes/.env.new" || true
    chmod 600 "$HOME/.hermes/.env.new" && mv -f "$HOME/.hermes/.env.new" "$HOME/.hermes/.env" && echo "removed ACCESSION_TOKEN from $HOME/.hermes/.env"
fi
case "$1" in */accession) rm -rf "$1" && echo "removed $1" ;; esac
case "$2" in
    uv) uv tool uninstall accessionctl >/dev/null 2>&1 && echo "removed accessionctl (uv)" ;;
    pipx) pipx uninstall accessionctl >/dev/null 2>&1 && echo "removed accessionctl (pipx)" ;;
    venv) rm -rf "$HOME/.local/share/accession/venv" && rm -f "$HOME/.local/bin/accessionctl" && echo "removed accessionctl" ;;
esac
exit 0'

cmd_agent_remove() {
    AGENT_NAME="${1:-}"
    valid_agent_name "$AGENT_NAME" || die "say which agent to remove." "$HELPER agent remove malcador"
    shift
    _purge=0
    _yes=0
    while [ $# -gt 0 ]; do
        case "$1" in
            --purge) _purge=1 ;;
            -y | --yes) _yes=1 ;;
            *) die "unknown option for agent remove: $1" "$HELPER agent help" ;;
        esac
        shift
    done
    need_root_free
    open_tty
    need_running
    _line="$(token_line "$AGENT_NAME")"
    [ -n "$_line" ] || die "there is no agent named $AGENT_NAME (or it is already removed)." "$HELPER agent list"
    _acct="$(rec_get "$AGENT_NAME" ACCOUNT)"
    say "This revokes agent:$AGENT_NAME's token: it stops working on its next request. Its past actions stay in the history."
    if [ "$_yes" != 1 ]; then
        [ "$INTERACTIVE" = 1 ] || die "removing an agent needs a terminal to confirm (or --yes)." "$HELPER agent remove $AGENT_NAME --yes"
        typed "Type the agent's name ($AGENT_NAME) to revoke it:" "$AGENT_NAME" \
            || die "nothing was changed (the name did not match)." "$HELPER agent remove $AGENT_NAME"
    fi
    _out="$(admin tokens revoke "$AGENT_NAME" --reason "accession agent remove" 2>&1)" \
        || die "the server did not revoke the token: $(printf '%s\n' "$_out" | tail -n 1)" "$HELPER agent list"
    say "Revoked agent:$AGENT_NAME."
    rm -f "$DIR/agents/$AGENT_NAME.env"
    if [ -n "$_acct" ]; then
        if [ "$_purge" = 1 ]; then
            need_sudo "$_acct"
            _skill="$(rec_get "$AGENT_NAME" SKILL)"
            _how="$(rec_get "$AGENT_NAME" CLI | awk '{print $1}')"
            as_agent "$_acct" sh -c "$AGENT_PURGE_SCRIPT" accession-purge "$_skill" "$_how" "$(rec_get "$AGENT_NAME" HERMES)" 2>/dev/null \
                | sed 's/^/  - /'
        else
            say "$_acct's files were left alone; the token in them no longer works. To delete them too,"
            say "use --purge next time, or as $_acct remove ~/.config/accession, the ACCESSION_TOKEN line"
            say "in ~/.hermes/.env, ~/.hermes/skills/accession and accessionctl."
        fi
    fi
    rm -f "$(agent_rec "$AGENT_NAME")"
    if [ -z "$(admin tokens list 2>/dev/null | awk '$3 ~ /^agent:/ && $4 != "REVOKED"')" ] && [ "$(mcp_state)" = on ]; then
        say "No agents are left, but MCP is still on. Turn it off in Settings -> Let agents connect over MCP,"
        say "or: $(dc_shown) exec accession accession-admin mcp off"
    fi
    return 0
}

cmd_agent() {
    AGENT_CMD="${1:-help}"
    [ $# -gt 0 ] && shift
    AGENT_NAME=""
    case "$AGENT_CMD" in
        add) cmd_agent_add "$@" ;;
        list | ls) cmd_agent_list "$@" ;;
        check) cmd_agent_check "$@" ;;
        rotate) cmd_agent_rotate "$@" ;;
        access) cmd_agent_access "$@" ;;
        remove | rm) cmd_agent_remove "$@" ;;
        help | -h | --help) usage_agent ;;
        *) die "unknown agent command: $AGENT_CMD" "$HELPER agent help" ;;
    esac
}


# ----------------------------------------------------------------------------------------- main
SELF="$0"
SELF_SHOWN="$0"
case "$SELF" in */*) ;; *) SELF="$(command -v -- "$SELF" 2>/dev/null || printf '%s' "$SELF")" ;; esac
_n=0
while [ -h "$SELF" ] && [ "$_n" -lt 20 ]; do
    _t="$(readlink "$SELF")"
    case "$_t" in /*) SELF="$_t" ;; *) SELF="$(dirname "$SELF")/$_t" ;; esac
    _n=$((_n + 1))
done
AS_HELPER=0
if is_our_script "$SELF" && [ "$(basename "$SELF")" = accession ]; then
    # The helper manages the install it sits in, decided from where it is, never from
    # ACCESSION_DIR or ~/accession (those are the installer's); --dir PATH before the command
    # points it at another.
    AS_HELPER=1
    DIR="$(cd "$(dirname "$SELF")" && pwd)"
    case "${1:-}" in
        --dir) [ $# -ge 2 ] || die "--dir needs a path." "$SELF_SHOWN --dir ~/accession status"; DIR="$2"; shift 2 ;;
        --dir=*) DIR="${1#*=}"; shift ;;
    esac
    case "$DIR" in /*) ;; *) DIR="$(pwd)/$DIR" ;; esac
else
    [ -n "${HOME:-}" ] || die "HOME is not set, so there is no default install directory." "sh install.sh --dir /path/to/accession"
    DIR="${ACCESSION_DIR:-$HOME/accession}"
fi
set_helper

_cmd="${1:-}"
case "$_cmd" in
    -h | --help) if [ "$AS_HELPER" = 1 ]; then usage_helper; else usage_install; fi ;;
    "" | -*)
        if [ "$AS_HELPER" = 1 ] && [ -z "$_cmd" ]; then usage_helper; return 0; fi
        cmd_install "$@" ;;
    install) shift; cmd_install "$@" ;;
    help) usage_helper ;;
    update)
        shift
        if have_record && [ ! -f "$DIR/compose.yaml" ]; then compose_missing; fi
        INSTALL_MODE=update; ASSUME_YES=1; cmd_install --dir "$DIR" "$@" ;;
    status | setup-link | rollback | restore | backup | logs | start | stop | restart | https | hosts | doctor | uninstall | agent | accept-engine)
        shift
        [ "$AS_HELPER" = 1 ] || die "the installer takes only installer options (and update); $_cmd is the helper's command, so nothing was done." \
            "<install directory>/accession $_cmd" "The helper sits in the install's directory (~/accession/accession by default) and manages that install."
        CMD_NAME="$_cmd"
        case "$_cmd" in
            status | setup-link | backup | start | stop | restart | doctor | accept-engine)
                [ $# -eq 0 ] || die "'$_cmd' takes no options (got: $*)." "$HELPER help" ;;
        esac
        DIR_REAL="$(real_dir "$DIR")"
        OS="$(uname -s 2>/dev/null || echo unknown)"
        DESKTOP=0; [ "$OS" = Darwin ] && DESKTOP=1
        ROOTLESS=0
        # Which install: the record's. A directory without one is not this installer's.
        if have_record; then
            check_record
            [ -f "$DIR/compose.yaml" ] || compose_missing
        elif prerelease_refused && [ -f "$DIR/compose.yaml" ]; then
            die "$(tilde "$DIR") was not made by this installer (it has no install record, $RECORD_NAME), so the helper does nothing there." \
                "" "To move it to an install made by the installer: docs/deployment.md §2 step 0a."
        else
            die "no Accession install found in $(tilde "$DIR")." "$INSTALL_CMD" "(or run the helper that sits in the install directory)"
        fi
        # Commands that change the install take its lock, check that nothing else uses it, and
        # wait for an unfinished operation. Reading commands do none of that.
        _mut=1
        case "$_cmd" in
            status | logs | doctor) _mut=0 ;;
            agent) case "${1:-help}" in list | ls | check | help | -h | --help) _mut=0 ;; esac ;;
        esac
        # How the app is asked whether it is up (its /readyz): before the preamble, which asks it.
        [ "$_cmd" = uninstall ] || check_fetcher
        if [ "$_mut" = 1 ]; then
            # The one preamble of every command that changes the install, in this order: the lock,
            # the record, the Docker engine, the directory, an unfinished operation, what else uses
            # the install, the catalog volume. Nothing is run, started or written before it.
            helper_traps
            LOCK_CMD="$_cmd"
            take_lock
            check_record
            unfinished_install_refused
            if [ "$_cmd" != accept-engine ]; then
                check_engine
                check_home write
                case "$_cmd" in
                    rollback | restore) restore_opts "$@"; [ -z "$RS_MODE" ] || op_kind_check "$_cmd" "--$RS_MODE" ;;
                    backup) ;;
                    *) op_guard ;;
                esac
                refuse_others "$HELPER $_cmd"
                case "$_cmd" in stop | uninstall | backup) ;; *) need_volume; need_dirs ;; esac
                # Then, with the app not up, its journal: a restore that did not finish lets only
                # the restore family on; one that cannot be told stops everything (journal_gate).
                # The commands that only ask the app ask it in theirs (journal_gate ... ask).
                case "$_cmd" in
                    start | restart) need_image "$HELPER $_cmd"; AR_MAKE=1; journal_gate "$HELPER $_cmd" ;;
                    restore) need_image "$HELPER $_cmd"; AR_MAKE=1; journal_gate "$HELPER $_cmd" restore ;;
                    rollback) AR_MAKE=1; if [ -n "$RS_MODE" ]; then journal_gate "$HELPER rollback --$RS_MODE" restore; else journal_gate "$HELPER rollback"; fi ;;
                esac
            fi
        else
            check_home read
            rerecord
        fi
        [ "$_cmd" = uninstall ] || find_tailscale
        choose_ids
        check_data_owner_note
        case "$_cmd" in
            status) cmd_status ;;
            setup-link) cmd_setup_link ;;
            rollback) cmd_rollback "$@" ;;
            restore) cmd_restore "$@" ;;
            accept-engine) cmd_accept_engine ;;
            backup) cmd_backup ;;
            logs) cmd_logs "$@" ;;
            start) cmd_start ;;
            stop) cmd_stop ;;
            restart) cmd_restart ;;
            https) cmd_https "$@" ;;
            hosts) cmd_hosts "$@" ;;
            doctor) cmd_doctor ;;
            uninstall) find_tailscale; cmd_uninstall "$@" ;;
            agent) cmd_agent "$@" ;;
        esac ;;
    *) die "unknown command: $_cmd" "$HELPER help" ;;
esac
}

accession_main "$@"
