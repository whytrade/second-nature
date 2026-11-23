#!/usr/bin/env bash
# Local Postgres 16 cluster without docker.
#
#   scripts/pg-local.sh start|stop|status [dev|test]
#
#   dev  -> port 5432, database second_nature
#   test -> port 5433, database second_nature_test
#   (a port in DATABASE_URL / TEST_DATABASE_URL, from the environment or .env, wins —
#   use it when another Postgres already owns 5432)
#   superuser sn / password sn (scram over TCP on localhost only)
#
# Data lives in .pgdata/<name> inside the repo. initdb refuses to run as root,
# so when uid is 0 every server command runs as the `postgres` OS user and the
# data dir is chown'd to it. If that user cannot traverse the repo directory
# (e.g. it sits under a 0700 home), the cluster goes to
# /var/tmp/second-nature-pgdata/<name> instead. Override with PGDATA_ROOT.
set -euo pipefail

CMD="${1:-status}"
NAME="${2:-dev}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# Server binaries: $PGBIN, else the Debian path, else whatever pg_config / Homebrew offers.
if [ -z "${PGBIN:-}" ]; then
  for d in /usr/lib/postgresql/16/bin "$(pg_config --bindir 2>/dev/null || true)" \
           /opt/homebrew/opt/postgresql@17/bin /opt/homebrew/opt/postgresql@16/bin \
           /usr/local/opt/postgresql@17/bin /usr/local/opt/postgresql@16/bin; do
    if [ -n "$d" ] && [ -x "$d/initdb" ]; then PGBIN="$d"; break; fi
  done
fi
[ -x "${PGBIN:-}/initdb" ] || { echo "no Postgres server binaries found; set PGBIN" >&2; exit 1; }

# Port of a postgres URL set in the environment or .env ($1 = variable name), else empty.
url_port() {
  local url="${!1:-}"
  [ -n "$url" ] || url="$(sed -n "s/^$1=//p" "$REPO/.env" 2>/dev/null | tail -1)"
  printf '%s' "$url" | sed -n 's|.*@[^/:]*:\([0-9][0-9]*\)/.*|\1|p'
}

# macOS: the postmaster refuses to start without a valid locale in the environment.
if [ "$(uname -s)" = "Darwin" ]; then export LC_ALL="${LC_ALL:-en_US.UTF-8}"; fi

case "$NAME" in
  dev)  PORT="$(url_port DATABASE_URL)"; PORT="${PORT:-5432}"; DB=second_nature ;;
  test) PORT="$(url_port TEST_DATABASE_URL)"; PORT="${PORT:-5433}"; DB=second_nature_test ;;
  *) echo "unknown cluster '$NAME' (dev|test)" >&2; exit 2 ;;
esac

as_pg() {
  if [ "$(id -u)" = "0" ]; then
    runuser -u postgres -- "$@"
  else
    "$@"
  fi
}

if [ -z "${PGDATA_ROOT:-}" ]; then
  PGDATA_ROOT="$REPO/.pgdata"
  if [ "$(id -u)" = "0" ] && ! runuser -u postgres -- test -x "$REPO"; then
    PGDATA_ROOT="/var/tmp/second-nature-pgdata"
  fi
fi
DATA="$PGDATA_ROOT/$NAME"
LOG="$DATA/server.log"

psql_sn() {
  PGPASSWORD=sn "$PGBIN/psql" -h localhost -p "$PORT" -U sn -v ON_ERROR_STOP=1 -qtA "$@"
}

ensure_db() {
  if [ "$(psql_sn -d postgres -c "SELECT 1 FROM pg_database WHERE datname = '$DB'")" != "1" ]; then
    psql_sn -d postgres -c "CREATE DATABASE $DB OWNER sn"
    echo "created database $DB"
  fi
}

init_cluster() {
  mkdir -p "$DATA"
  chmod 700 "$DATA"
  local pwfile="$PGDATA_ROOT/.pw-$NAME"
  echo sn > "$pwfile"
  if [ "$(id -u)" = "0" ]; then
    chown -R postgres:postgres "$PGDATA_ROOT"
  fi
  as_pg "$PGBIN/initdb" -D "$DATA" -U sn --pwfile="$pwfile" \
    --auth-local=trust --auth-host=scram-sha-256 -E UTF8 --locale=C.UTF-8 >/dev/null
  rm -f "$pwfile"
  echo "initialised cluster at $DATA"
}

case "$CMD" in
  start)
    [ -f "$DATA/PG_VERSION" ] || init_cluster
    if as_pg "$PGBIN/pg_ctl" -D "$DATA" status >/dev/null 2>&1; then
      echo "$NAME cluster already running on :$PORT"
    else
      as_pg "$PGBIN/pg_ctl" -D "$DATA" -l "$LOG" -w \
        -o "-p $PORT -c listen_addresses=localhost -k $DATA" start >/dev/null
      echo "$NAME cluster started on :$PORT ($DATA)"
    fi
    ensure_db
    ;;
  stop)
    if [ -f "$DATA/PG_VERSION" ]; then
      as_pg "$PGBIN/pg_ctl" -D "$DATA" -m fast stop >/dev/null 2>&1 || true
    fi
    echo "$NAME cluster stopped"
    ;;
  status)
    if [ -f "$DATA/PG_VERSION" ] && as_pg "$PGBIN/pg_ctl" -D "$DATA" status >/dev/null 2>&1; then
      echo "$NAME cluster running on :$PORT ($DATA)"
    else
      echo "$NAME cluster not running"
      exit 3
    fi
    ;;
  *)
    echo "usage: $0 start|stop|status [dev|test]" >&2
    exit 2
    ;;
esac
