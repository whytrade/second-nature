#!/usr/bin/env bash
# make dev:  the developer stack: db up (docker compose if usable, else
#            scripts/pg-local.sh) -> migrate -> demo seed -> api (:8000) + web (:5173)
#            with hot reload. Ctrl-C stops both. A person's own install is
#            `make start` (scripts/start.sh), with nothing to set.
#   LAN=1 make dev    also let other devices on this network open the web app
#                     (phone, second laptop): the web server listens on the
#                     network (IPv4 and IPv6) and links are built with this
#                     machine's network name (<name>.local), else its address.
#                     The API itself stays on 127.0.0.1 behind the web server.
#   The API restarts when a file under backend/ changes, and only then (files
#   kept under DATA_DIR or ./workspace never restart it); runs cut off by a
#   restart start again once on their own.
#   scripts/dev.sh db        only bring the dev database up
#   scripts/dev.sh db-test   only bring the test database up
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

db_up() {  # $1 = dev|test
  local name="$1"
  if docker info >/dev/null 2>&1; then
    if [ "$name" = "test" ]; then
      docker compose --profile test up -d --wait postgres_test
    else
      docker compose up -d --wait postgres
    fi
  else
    scripts/pg-local.sh start "$name"
  fi
}

case "${1:-all}" in
  db) db_up dev; exit 0 ;;
  db-test) db_up test; exit 0 ;;
  all) ;;
  *) echo "usage: $0 [db|db-test]" >&2; exit 2 ;;
esac

# The app defaults to APP_ENV=prod (fail closed); this script is the dev stack.
if [ -z "${APP_ENV:-}" ] && ! grep -qs '^APP_ENV=' .env; then export APP_ENV=dev; fi
# "Point at a folder" may read under ./workspace (created empty) unless set elsewhere.
if [ -z "${WORKSPACE_ROOTS:-}" ] && ! grep -qs '^WORKSPACE_ROOTS=.' .env; then
  mkdir -p workspace
  export WORKSPACE_ROOTS="$PWD/workspace"
fi

lan_ip() {  # this machine's address on the local network, or nothing
  local ip="" dev=""
  if command -v ipconfig >/dev/null 2>&1; then  # macOS
    dev="$(route -n get default 2>/dev/null | awk '/interface:/{print $2}')"
    ip="$(ipconfig getifaddr "${dev:-en0}" 2>/dev/null || true)"
  fi
  if [ -z "$ip" ] && command -v ip >/dev/null 2>&1; then  # Linux
    ip="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "src") print $(i + 1)}')"
  fi
  printf '%s' "$ip"
}

lan_name() {  # this machine's name on the local network (<name>.local), or nothing
  local n=""
  if command -v scutil >/dev/null 2>&1; then  # macOS: always announced
    n="$(scutil --get LocalHostName 2>/dev/null || true)"
  elif [ -S /run/avahi-daemon/socket ] || [ -S /var/run/avahi-daemon/socket ]; then  # Linux
    n="$(hostname -s 2>/dev/null || hostname)"
  fi
  if [ -n "$n" ]; then printf '%s.local' "$(printf '%s' "$n" | tr '[:upper:]' '[:lower:]')"; fi
}

# Off unless asked for: by default nothing listens beyond loopback.
web_args=()
web_url="http://localhost:5173"
also_url=""
if [ "${LAN:-0}" = "1" ]; then
  name="$(lan_name)"
  ip="$(lan_ip)"
  if [ -z "$name" ] && [ -z "$ip" ]; then
    echo "LAN=1: could not find this machine's network name or address" >&2; exit 1
  fi
  # "::" takes IPv6 and IPv4 alike: a .local name may resolve to either.
  web_args=(-- --host ::)
  web_url="http://${name:-$ip}:5173"
  if [ -n "$name" ] && [ -n "$ip" ]; then also_url="http://$ip:5173"; fi
  # Sign-in, device and linked-folder links must name an address the other
  # device can open; the network name stays the same when the address changes.
  if [ -z "${PUBLIC_URL:-}" ] && ! grep -qs '^PUBLIC_URL=.' .env; then
    export PUBLIC_URL="$web_url"
    # Join links go by number: not every device can look up a .local name.
    if [ -n "$also_url" ] && [ -z "${PUBLIC_URL_ADDRESS:-}" ]; then
      export PUBLIC_URL_ADDRESS="$also_url"
    fi
  fi
fi

db_up dev
uv run alembic upgrade head
uv run python -m backend.seed

if [ -f web/package.json ] && [ ! -d web/node_modules ]; then
  (cd web && npm install)
fi

# Background jobs share this script's process group; signalling the group
# (kill 0) also reaches grandchildren such as vite under npm.
trap 'trap - INT TERM EXIT; kill 0 2>/dev/null || true' INT TERM EXIT

data_dir="$(uv run python -c 'from backend.config import settings; print(settings.data_dir)')"

pids=()
# Only backend/ restarts the API: files under data/ or workspace/ never do.
uv run uvicorn backend.main:app --host "${BIND_HOST:-127.0.0.1}" --port 8000 \
  --reload --reload-dir backend &
pids+=($!)
if [ -f web/package.json ]; then
  (cd web && exec npm run dev ${web_args[@]+"${web_args[@]}"}) &
  pids+=($!)
fi
echo "web   $web_url${also_url:+   (also $also_url)}"
echo "api   http://127.0.0.1:8000   (dev login: demo@example.com)"
echo "files $data_dir"
# Exit (and stop the other) as soon as either process dies. (`wait -n` needs bash 4.3;
# macOS ships 3.2, so poll.)
while :; do
  for pid in "${pids[@]}"; do kill -0 "$pid" 2>/dev/null || exit 1; done
  sleep 1
done
