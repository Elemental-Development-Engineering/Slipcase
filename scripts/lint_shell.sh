#!/bin/sh
# Syntax-check scripts using their declared shells, then run ShellCheck when available.
#
#   sh scripts/lint_shell.sh
#   SHELLCHECK="docker run --rm -v $PWD:/mnt:ro -w /mnt koalaman/shellcheck:v0.10.0" sh scripts/lint_shell.sh
set -eu

cd "$(dirname "$0")/.."
set -- install.sh scripts/install_e2e.sh scripts/install_smoke.sh scripts/license_reports.sh \
    scripts/lint_shell.sh scripts/installer_stubs/*
for file in "$@" scripts/restore_drill.sh; do sh -n "$file"; done
echo "sh -n: ok"
if command -v dash >/dev/null 2>&1; then
    for file in "$@" scripts/restore_drill.sh; do dash -n "$file"; done
    echo "dash -n: ok"
fi
bash -n scripts/m1_gate_demo.sh
echo "bash -n: ok"

SHELLCHECK=${SHELLCHECK:-shellcheck}
# shellcheck disable=SC2086  # SHELLCHECK may be a command with arguments
if ! command -v ${SHELLCHECK%% *} >/dev/null 2>&1; then
    echo "shellcheck is not installed: skipped (CI runs it; or set SHELLCHECK, see this file)"
    exit 0
fi
# shellcheck disable=SC2086
$SHELLCHECK "$@"
# Restore archives have sortable, application-generated filenames. The Bash demo
# intentionally uses its OR handler when either of two audit checks fails.
# shellcheck disable=SC2086
$SHELLCHECK -e SC2012 scripts/restore_drill.sh
# shellcheck disable=SC2086
$SHELLCHECK -e SC2015 scripts/m1_gate_demo.sh
echo "shellcheck: ok"
