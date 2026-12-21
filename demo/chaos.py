"""Break the demo on purpose.

    python -m demo.chaos slow --seconds 10      # lock contention: queries queue up, latency climbs
    python -m demo.chaos kill                   # stop Postgres hard
    python -m demo.chaos start                  # bring it back

``kill`` and ``start`` use docker compose when PO_DB_CONTAINER is set (the
compose setup sets it), otherwise pg_ctl with PGDATA.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import time

DSN = os.environ.get("PO_DSN", "host=127.0.0.1 port=5433 dbname=shop user=postgres connect_timeout=1")


def slow(seconds: float, start_hold: float = 0.04, end_hold: float = 0.45) -> None:
    """Hold an exclusive lock on the hot tables in short bursts that get longer.

    Every insert has to wait its turn, the way it does during a bad migration
    or a long-running batch job. Nothing fails yet: it only gets slower.
    """
    import psycopg

    try:
        _slow(psycopg, seconds, start_hold, end_hold)
    except psycopg.Error:
        pass  # the database went away underneath us; that is someone else's chaos


def _slow(psycopg, seconds, start_hold, end_hold) -> None:
    with psycopg.connect(DSN, autocommit=False) as conn:
        t0 = time.monotonic()
        while (elapsed := time.monotonic() - t0) < seconds:
            hold = start_hold + (end_hold - start_hold) * min(1.0, elapsed / max(0.1, seconds * 0.8))
            with conn.transaction():
                conn.execute("LOCK TABLE orders, payments IN ACCESS EXCLUSIVE MODE")
                time.sleep(hold)
            time.sleep(0.03)


def _pg_ctl(*args: str) -> None:
    pg_ctl = os.environ.get("PO_PG_CTL") or shutil.which("pg_ctl") or "/usr/lib/postgresql/16/bin/pg_ctl"
    pgdata = os.environ.get("PGDATA", "/tmp/po-pgdata")
    cmd = [pg_ctl, "-D", pgdata, *args]
    if hasattr(os, "geteuid") and os.geteuid() == 0:  # Postgres will not run as root
        cmd = ["runuser", "-u", "postgres", "--", *cmd]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def kill() -> None:
    container = os.environ.get("PO_DB_CONTAINER")
    if container:
        subprocess.run(["docker", "kill", container], check=True)
    else:
        _pg_ctl("stop", "-m", "immediate")


def start() -> None:
    container = os.environ.get("PO_DB_CONTAINER")
    if container:
        subprocess.run(["docker", "start", container], check=True)
    else:
        _pg_ctl("start", "-w", "-l", os.environ.get("PO_PG_LOG", "/tmp/po-pg.log"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["slow", "kill", "start"])
    ap.add_argument("--seconds", type=float, default=10)
    args = ap.parse_args()
    {"slow": lambda: slow(args.seconds), "kill": kill, "start": start}[args.action]()


if __name__ == "__main__":
    main()
