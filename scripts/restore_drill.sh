#!/bin/sh
# Restore drill (M8-03; docs/deployment.md section 6): restore a backup archive into a disposable
# data directory, check it, and remove it again. The live data directory is never touched.
#
#   scripts/restore_drill.sh [ARCHIVE]
#
# Without ARCHIVE, the newest accession-backup-*.zip in $BACKUP_DIR (default .dev-data/backups)
# is used. Run from the repository root (`make restore-test`). Exit 0 only when the archive
# verifies, restores, passes the integrity, count and image checks, and the restored database
# opens at the current schema.
set -eu

ROOT=$(cd "$(dirname "$0")/.." && pwd)
BACKUP_DIR=${BACKUP_DIR:-$ROOT/.dev-data/backups}
ARCHIVE=${1:-}
if [ -z "$ARCHIVE" ]; then
    ARCHIVE=$(ls -1 "$BACKUP_DIR"/accession-backup-*.zip 2>/dev/null | sort | tail -n 1 || true)
fi
if [ -z "$ARCHIVE" ] || [ ! -f "$ARCHIVE" ]; then
    echo "restore drill: no archive (run 'make backup' first, or pass a path)" >&2
    exit 1
fi

SCRATCH=$(mktemp -d "${TMPDIR:-/tmp}/accession-restore-drill.XXXXXX")
trap 'rm -rf "$SCRATCH"' EXIT INT TERM

cd "$ROOT/backend"
echo "restore drill: $ARCHIVE -> $SCRATCH"
DATA_DIR=$SCRATCH uv run accession-admin restore "$ARCHIVE" --verify-only
DATA_DIR=$SCRATCH uv run accession-admin restore "$ARCHIVE" --json > "$SCRATCH/report.json"
uv run python -I - "$SCRATCH/report.json" <<'PY'
import json, sys

report = json.load(open(sys.argv[1], encoding="utf-8"))
assert report["integrity_check"] == "ok", report["integrity_check"]
assert report["foreign_key_check"] == "ok", report["foreign_key_check"]
assert report["counts_match_manifest"] is True
assert report["image_problems"] == [], report["image_problems"]
counts = report["counts"]
print(
    "restore drill: OK -",
    f"schema {report['schema_revision']} (archive {report['archive_schema_revision']}),",
    f"{counts.get('works', 0)} works, {counts.get('holdings', 0)} holdings,",
    f"{report['image_files_checked']} image files checked,",
    f"search index {report['search_index_rebuilt']} documents,",
    f"{report['agent_tokens_to_rotate']} agent token(s) to rotate",
)
PY
