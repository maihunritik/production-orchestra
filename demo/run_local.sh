#!/usr/bin/env bash
# Start (or stop) the demo shop on this machine: Postgres on :5433, three
# services and a Postgres exporter. Needs Postgres 14+ binaries on PATH
# (or PG_BIN set) and the Python packages in requirements.txt.
#
#   demo/run_local.sh up
#   demo/run_local.sh down
set -euo pipefail

cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"
PG_BIN="${PG_BIN:-$(dirname "$(command -v pg_ctl 2>/dev/null || echo /usr/lib/postgresql/16/bin/pg_ctl)")}"
export PGDATA="${PGDATA:-/tmp/po-pgdata}"
export PO_PG_LOG="${PO_PG_LOG:-/tmp/po-pg.log}"
RUN_DIR="${RUN_DIR:-/tmp/po-run}"
mkdir -p "$RUN_DIR"

# Postgres refuses to run as root; inside a container we run it as the postgres user.
as_pg() { if [ "$(id -u)" = "0" ]; then runuser -u postgres -- "$@"; else "$@"; fi; }

up() {
  if [ ! -f "$PGDATA/PG_VERSION" ]; then
    mkdir -p "$PGDATA"; [ "$(id -u)" = "0" ] && chown postgres "$PGDATA"
    as_pg "$PG_BIN/initdb" -D "$PGDATA" -U postgres --auth=trust >/dev/null
    echo "port = 5433" >> "$PGDATA/postgresql.conf"
    echo "listen_addresses = '127.0.0.1'" >> "$PGDATA/postgresql.conf"
  fi
  [ "$(id -u)" = "0" ] && touch "$PO_PG_LOG" && chown postgres "$PO_PG_LOG"
  as_pg "$PG_BIN/pg_ctl" -D "$PGDATA" -l "$PO_PG_LOG" -w start >/dev/null || true
  as_pg "$PG_BIN/psql" -h 127.0.0.1 -p 5433 -U postgres -tc "SELECT 1 FROM pg_database WHERE datname='shop'" | grep -q 1 \
    || as_pg "$PG_BIN/createdb" -h 127.0.0.1 -p 5433 -U postgres shop
  as_pg "$PG_BIN/psql" -q -h 127.0.0.1 -p 5433 -U postgres -d shop -f demo/schema.sql >/dev/null

  for svc in "gateway 8080" "orders 8081" "payments 8082"; do
    set -- $svc
    nohup "$PY" -m demo.service "$1" --port "$2" >"$RUN_DIR/$1.log" 2>&1 & echo $! >"$RUN_DIR/$1.pid"
  done
  nohup "$PY" -m demo.dbprobe --port 9187 >"$RUN_DIR/dbprobe.log" 2>&1 & echo $! >"$RUN_DIR/dbprobe.pid"
  sleep 1.5
  curl -fsS -o /dev/null http://127.0.0.1:8080/checkout && echo "demo shop is up: http://127.0.0.1:8080/checkout"
}

down() {
  for f in "$RUN_DIR"/*.pid; do [ -f "$f" ] && kill "$(cat "$f")" 2>/dev/null || true; rm -f "$f"; done
  as_pg "$PG_BIN/pg_ctl" -D "$PGDATA" -m fast stop >/dev/null 2>&1 || true
  echo "demo shop stopped"
}

"${1:-up}"
