#!/bin/sh
# QA gate: real PostgreSQL 16 + from-scratch Alembic migration + ruff + mypy + pytest.
#
#   sh scripts/test.sh              # start the cluster, migrate an empty schema, run everything
#   SKIP_PG=1 sh scripts/test.sh    # point DATABASE_URL at an already running server
set -eu
cd "$(dirname "$0")/.."
PY=${PYTHON:-python3}
export PG_DB=${PG_DB:-qa_2887}
export DATABASE_URL=${DATABASE_URL:-postgresql+psycopg://postgres:poc_local_pw@127.0.0.1:55432/qa_2887}

if [ "${SKIP_PG:-0}" != "1" ] && [ -x scripts/pg_start.sh ]; then
  sh scripts/pg_start.sh
  trap 'sh scripts/pg_stop.sh >/dev/null 2>&1 || true' EXIT INT TERM
fi

# Start from an empty schema so the gate proves a from-scratch installation.
"$PY" - "$DATABASE_URL" <<'RESET'
import sys

import psycopg

dsn = sys.argv[1].replace("postgresql+psycopg", "postgresql")
with psycopg.connect(dsn, autocommit=True) as conn:
    conn.execute("DROP SCHEMA IF EXISTS public CASCADE")
    conn.execute("CREATE SCHEMA public")
RESET

"$PY" -m alembic upgrade head
"$PY" -m alembic check
"$PY" -m ruff check --force-exclude app tests
"$PY" -m mypy app tests
"$PY" -m pytest "$@"
