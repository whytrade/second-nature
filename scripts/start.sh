#!/usr/bin/env bash
# make start: run it on this computer, from a fresh clone, with nothing to set.
#   Checks what this computer has (and says what is missing, and where to get it),
#   brings the database up, migrates, builds the screens when they changed, and runs
#   the server. Prints one line: the address to open. Ctrl-C stops it.
#   Safe to run again: when it is already running, it only prints the address.
#   No demo data: the first person to open it starts their own workspace.
#
#   Only this computer opens it until its owner picks This network in the app
#   (Settings -> Where it runs). The server listens on every address
#   (scripts/serve.py) and refuses everyone but this computer before any page or
#   file (backend/reach.py).
#
#   For developers: PORT (8000), DATABASE_URL and WEB_DIST work as anywhere else.
#   `make dev` is the developer stack (hot reload, demo seed); this is not.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

PORT="${PORT:-8000}"
OPEN="http://localhost:$PORT"
log="${TMPDIR:-/tmp}/second-self-start.log"

# Already running here: say where, and stop.
if command -v curl >/dev/null 2>&1 \
  && curl -fsS --max-time 2 "http://127.0.0.1:$PORT/api/health" 2>/dev/null | grep -q '"status"'; then
  echo "Open $OPEN"
  exit 0
fi

# --- what this computer needs --------------------------------------------------------
missing=()
command -v uv >/dev/null 2>&1 \
  || missing+=("uv, which runs the server: https://docs.astral.sh/uv/getting-started/installation/")

dist="${WEB_DIST:-web/dist}"
case "$dist" in /*) ;; *) dist="$PWD/$dist" ;; esac
screens_stale() {  # no build yet, or the screens' sources are newer than it
  [ -f "$dist/index.html" ] || return 0
  [ -n "$(find web/src web/index.html web/package.json web/public -newer "$dist/index.html" -print -quit 2>/dev/null)" ]
}
need_node=0
if screens_stale; then
  need_node=1
  if ! command -v npm >/dev/null 2>&1; then
    missing+=("Node.js 20 or newer, which builds the screens once: https://nodejs.org/en/download")
  fi
fi

has_docker() { command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; }
has_pg() {
  for d in "${PGBIN:-}" /usr/lib/postgresql/16/bin "$(pg_config --bindir 2>/dev/null || true)" \
           /opt/homebrew/opt/postgresql@17/bin /opt/homebrew/opt/postgresql@16/bin \
           /usr/local/opt/postgresql@17/bin /usr/local/opt/postgresql@16/bin; do
    if [ -n "$d" ] && [ -x "$d/initdb" ]; then return 0; fi
  done
  return 1
}

# 0: the database answers (made if the server has no such database yet); 3: no server.
db_ready() {
  uv run --frozen --quiet python - <<'PY'
import sys
from urllib.parse import urlsplit, urlunsplit

import psycopg
from psycopg import sql

from backend.config import settings

url = settings.database_url
try:
    psycopg.connect(url, connect_timeout=3).close()
    sys.exit(0)
except psycopg.OperationalError as e:
    if "does not exist" not in str(e):
        sys.exit(3)
name = urlsplit(url).path.lstrip("/")
with psycopg.connect(urlunsplit(urlsplit(url)._replace(path="/postgres")), autocommit=True) as c:
    c.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
PY
}

if [ ${#missing[@]} -eq 0 ] && ! db_ready 2>/dev/null; then
  if has_docker; then
    echo "Starting the database..."
    docker compose up -d --wait postgres >/dev/null
  elif has_pg; then
    echo "Starting the database..."
    scripts/pg-local.sh start dev >/dev/null
  else
    missing+=("a database: Docker (https://docs.docker.com/get-started/get-docker/) or Postgres 16 (https://www.postgresql.org/download/)")
  fi
fi

if [ ${#missing[@]} -gt 0 ]; then
  echo "This computer needs:"
  for m in "${missing[@]}"; do echo "  - $m"; done
  echo "Then run this again."
  exit 1
fi

for _ in 1 2 3 4 5 6 7 8 9 10; do db_ready 2>/dev/null && break; sleep 1; done
db_ready >/dev/null 2>&1 || { echo "The database did not answer. Run this again in a minute." >&2; exit 1; }

# --- up to date ----------------------------------------------------------------------
uv run --frozen --quiet alembic upgrade head >"$log" 2>&1 \
  || { echo "Could not update the database. Details: $log" >&2; exit 1; }

if [ "$need_node" = "1" ]; then
  echo "Building the screens (once; a minute or two)..."
  (
    cd web
    [ -d node_modules ] || npm ci --no-audit --no-fund >>"$log" 2>&1
    npm run build -- --outDir "$dist" --emptyOutDir >>"$log" 2>&1
  ) || { echo "Could not build the screens. Details: $log" >&2; exit 1; }
fi

# --- run -----------------------------------------------------------------------------
# Every address, IPv6 and IPv4 on one socket (scripts/serve.py); backend/reach.py
# decides who is served. A person's own install: APP_ENV=local (no dev shortcuts).
export APP_ENV=local PORT WEB_DIST="$dist" WORKER_INLINE=1
mkdir -p workspace
[ -n "${WORKSPACE_ROOTS:-}" ] || grep -qs '^WORKSPACE_ROOTS=.' .env || export WORKSPACE_ROOTS="$PWD/workspace"

uv run --frozen --quiet python scripts/serve.py >>"$log" 2>&1 &
pid=$!
trap 'kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true' INT TERM EXIT

for _ in $(seq 1 60); do
  if ! kill -0 "$pid" 2>/dev/null; then
    if grep -qi "address already in use" "$log"; then
      echo "Another program is using port $PORT. Close it, or start with PORT=8010." >&2
    else
      echo "It stopped while starting. Details: $log" >&2
    fi
    exit 1
  fi
  if curl -fsS --max-time 1 "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1; then break; fi
  sleep 0.5
done

echo "Open $OPEN"
wait "$pid"
