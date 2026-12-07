#!/bin/sh
# `make lint-shell`: syntax-check the POSIX shell scripts with sh (and dash when present), then
# run shellcheck on them when it is installed (CI runners have it; skipped with a note otherwise).
#
#   sh scripts/lint_shell.sh
#   SHELLCHECK="docker run --rm -v $PWD:/mnt:ro -w /mnt koalaman/shellcheck:v0.10.0" sh scripts/lint_shell.sh
set -eu

cd "$(dirname "$0")/.."
FILES="install.sh scripts/install_e2e.sh scripts/install_smoke.sh scripts/license_reports.sh
scripts/installer_stubs/docker scripts/installer_stubs/curl scripts/installer_stubs/wget
scripts/installer_stubs/tailscale scripts/installer_stubs/_admin_tokens scripts/installer_stubs/_accessionctl
scripts/installer_stubs/uv scripts/installer_stubs/python3 scripts/installer_stubs/pipx scripts/lint_shell.sh"

for f in $FILES; do sh -n "$f"; done
if command -v dash >/dev/null 2>&1; then
    for f in $FILES; do dash -n "$f"; done
fi
echo "sh -n: ok"

SHELLCHECK="${SHELLCHECK:-shellcheck}"
# shellcheck disable=SC2086  # SHELLCHECK may be a command with arguments
set -- $SHELLCHECK
if ! command -v "$1" >/dev/null 2>&1; then
    echo "shellcheck is not installed: skipped (CI runs it; or set SHELLCHECK, see this file)"
    exit 0
fi
# shellcheck disable=SC2086
$SHELLCHECK -s sh $FILES
echo "shellcheck: ok"
