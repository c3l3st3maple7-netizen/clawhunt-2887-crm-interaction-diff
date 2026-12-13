#!/bin/sh
# Start / initialise the local PostgreSQL 16 cluster this ticket's gate runs against.
#
#   sh scripts/pg_start.sh            # initdb on first run, then listen on 127.0.0.1:55432
#   PG_PORT=55806 PGDATA=/tmp/pg sh scripts/pg_start.sh
#
# The DSN, the port and the password are configuration: nothing here is stored in
# the repository except the throw-away local default. Requires PostgreSQL 16
# binaries (`initdb`, `pg_ctl`) on PATH, or PG_BIN=/path/to/postgres/bin.
set -eu
cd "$(dirname "$0")/.."

PGDATA=${PGDATA:-.pgdata}
PORT=${PG_PORT:-55432}
DB=${PG_DB:-qa_2887}
DB_USER=${PG_USER:-postgres}
PASS=${PG_PASSWORD:-poc_local_pw}
SOCK=${PG_SOCK:-$PGDATA/sock}
BIN=${PG_BIN:-}
[ -n "$BIN" ] && BIN="$BIN/"

mkdir -p "$SOCK"
if [ ! -s "$PGDATA/PG_VERSION" ]; then
  mkdir -p "$PGDATA"
  "${BIN}initdb" -D "$PGDATA" -U "$DB_USER" \
    --auth-local=trust --auth-host=scram-sha-256 \
    --encoding=UTF8 --locale=C >/dev/null
fi

if "${BIN}pg_ctl" -D "$PGDATA" status >/dev/null 2>&1; then
  echo "postgres: already running on port $PORT"
else
  # A cluster killed with its shell can leave a stale pid file behind.
  rm -f "$PGDATA/postmaster.pid"
  "${BIN}pg_ctl" -D "$PGDATA" \
    -o "-p $PORT -k $SOCK -c listen_addresses=127.0.0.1 -c fsync=off -c max_connections=100" \
    -l "$PGDATA/server.log" -w -t 60 start >/dev/null
fi

# Role password and database over the unix socket (trust for local connections),
# then prove a password-authenticated TCP connection works.
PGDATA="$PGDATA" SOCK="$SOCK" PORT="$PORT" DB="$DB" DB_USER="$DB_USER" PASS="$PASS" python3 - <<'PY'
import os

import psycopg
from psycopg import sql

sock, port = os.environ["SOCK"], os.environ["PORT"]
user, password, db = os.environ["DB_USER"], os.environ["PASS"], os.environ["DB"]
with psycopg.connect(host=sock, port=port, user=user, dbname="postgres", autocommit=True) as conn:
    conn.execute(sql.SQL("ALTER ROLE {} WITH PASSWORD {}").format(sql.Identifier(user), sql.Literal(password)))
    if not conn.execute("select 1 from pg_database where datname = %s", (db,)).fetchone():
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db)))
with psycopg.connect(host="127.0.0.1", port=port, user=user, password=password, dbname=db) as conn:
    print("postgres:", conn.execute("select version()").fetchone()[0])
PY
