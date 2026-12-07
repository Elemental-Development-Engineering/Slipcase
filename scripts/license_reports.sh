#!/bin/sh
# Collect production-dependency license reports for backend/, clients/accessionctl and frontend/
# from their lockfiles, then run scripts/licenses.py (R1-15).
#
#   sh scripts/license_reports.sh check              # fail on a disallowed license
#   sh scripts/license_reports.sh notices            # rewrite THIRD_PARTY_NOTICES.md
#   sh scripts/license_reports.sh notices --verify   # fail if the committed file is stale
set -eu

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
MODE="${1:-check}"
VERIFY="${2:-}"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/accession-licenses.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

for proj in backend clients/accessionctl; do
    name="$(basename "$proj")"
    UV_PROJECT_ENVIRONMENT="$WORK/venv-$name" uv sync --frozen --no-dev --project "$ROOT/$proj" -q
    uvx pip-licenses==5.5.5 --python "$WORK/venv-$name/bin/python" --format=json --with-urls \
        >"$WORK/py-$name.json"
done
(cd "$ROOT/frontend" && pnpm install --frozen-lockfile -s \
    && pnpm licenses list --prod --json >"$WORK/node.json")

ARGS="--python $WORK/py-backend.json --python $WORK/py-accessionctl.json --node $WORK/node.json"
case "$MODE" in
check)
    # shellcheck disable=SC2086
    python3 "$ROOT/scripts/licenses.py" check $ARGS
    ;;
notices)
    OUT="$ROOT/THIRD_PARTY_NOTICES.md"
    [ "$VERIFY" = "--verify" ] && OUT="$WORK/THIRD_PARTY_NOTICES.md"
    # shellcheck disable=SC2086
    python3 "$ROOT/scripts/licenses.py" notices $ARGS --out "$OUT"
    if [ "$VERIFY" = "--verify" ]; then
        diff -u "$ROOT/THIRD_PARTY_NOTICES.md" "$OUT" \
            || { echo "THIRD_PARTY_NOTICES.md is stale: run 'make notices' and commit" >&2; exit 1; }
    fi
    ;;
*)
    echo "usage: $0 check | notices [--verify]" >&2
    exit 2
    ;;
esac
