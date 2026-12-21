"""A minimal Postgres exporter: is the database up, and how long does a real query take?

    python -m demo.dbprobe --port 9187
"""

from __future__ import annotations

import argparse
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Gauge, generate_latest

DSN = os.environ.get("PO_DSN", "host=127.0.0.1 port=5433 dbname=shop user=postgres connect_timeout=1")

registry = CollectorRegistry()
UP = Gauge("pg_up", "1 if Postgres answered the last probe", registry=registry)
LATENCY = Gauge("pg_probe_latency_seconds", "Time for a small query on the orders table", registry=registry)
WAITS = Gauge("pg_lock_waits", "Queries waiting on a lock", registry=registry)


def probe_forever(interval: float) -> None:
    import psycopg

    conn = None
    while True:
        start = time.perf_counter()
        try:
            if conn is None or conn.closed:
                conn = psycopg.connect(DSN, autocommit=True, options="-c statement_timeout=2000")
            conn.execute("SELECT 1 FROM orders LIMIT 1").fetchall()
            LATENCY.set(time.perf_counter() - start)
            WAITS.set(conn.execute("SELECT count(*) FROM pg_locks WHERE NOT granted").fetchone()[0])
            UP.set(1)
        except Exception:
            UP.set(0)
            LATENCY.set(0)
            try:
                if conn is not None:
                    conn.close()
            except Exception:
                pass
            conn = None
        time.sleep(max(0.0, interval - (time.perf_counter() - start)))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = generate_latest(registry) if self.path == "/metrics" else b"ok"
        self.send_response(200)
        self.send_header("Content-Type", CONTENT_TYPE_LATEST)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=9187)
    ap.add_argument("--interval", type=float, default=0.25)
    args = ap.parse_args()
    UP.set(0)
    threading.Thread(target=probe_forever, args=(args.interval,), daemon=True).start()
    print(f"dbprobe listening on :{args.port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
