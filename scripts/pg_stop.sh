#!/bin/sh
# Stop the local cluster started by scripts/pg_start.sh and prove no postmaster survives.
set -eu
cd "$(dirname "$0")/.."

PGDATA=${PGDATA:-.pgdata}
BIN=${PG_BIN:-}
[ -n "$BIN" ] && BIN="$BIN/"

"${BIN}pg_ctl" -D "$PGDATA" -m fast stop >/dev/null 2>&1 || true
if [ -f "$PGDATA/postmaster.pid" ]; then
  echo "postgres: postmaster.pid still present" >&2
  exit 1
fi
echo "postgres: stopped"
