"""A tiny shop: gateway -> orders + payments -> Postgres.

Each service exposes Prometheus metrics on /metrics, the way most real
services do, so Production Orchestra can listen to it like any other system.

    python -m demo.service gateway   --port 8080
    python -m demo.service orders    --port 8081
    python -m demo.service payments  --port 8082
"""

from __future__ import annotations

import argparse
import json
import os
import random
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Histogram, generate_latest

DSN = os.environ.get("PO_DSN", "host=127.0.0.1 port=5433 dbname=shop user=postgres connect_timeout=1")
ORDERS_URL = os.environ.get("PO_ORDERS_URL", "http://127.0.0.1:8081")
PAYMENTS_URL = os.environ.get("PO_PAYMENTS_URL", "http://127.0.0.1:8082")

registry = CollectorRegistry()
REQUESTS = Counter("http_requests_total", "HTTP requests handled", ["route", "code"], registry=registry)
DURATION = Histogram("http_request_duration_seconds", "HTTP request duration", ["route"], registry=registry,
                     buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5))

_local = threading.local()


def db():
    import psycopg

    conn = getattr(_local, "conn", None)
    if conn is None or conn.closed:
        conn = psycopg.connect(DSN, autocommit=True, options="-c statement_timeout=2000")
        _local.conn = conn
    return conn


def db_drop():
    conn = getattr(_local, "conn", None)
    _local.conn = None
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass


def handle_orders(body: dict) -> tuple[int, dict]:
    try:
        row = db().execute("INSERT INTO orders (item, qty) VALUES (%s, %s) RETURNING id",
                           (body.get("item", "coffee"), int(body.get("qty", 1)))).fetchone()
        return 201, {"order_id": row[0]}
    except Exception as exc:  # database gone or too slow
        db_drop()
        return 503, {"error": type(exc).__name__}


def handle_payments(body: dict) -> tuple[int, dict]:
    try:
        row = db().execute("INSERT INTO payments (order_ref, amount) VALUES (%s, %s) RETURNING id",
                           (str(body.get("order_id", "")), float(body.get("amount", 4.5)))).fetchone()
        return 201, {"payment_id": row[0]}
    except Exception as exc:
        db_drop()
        return 503, {"error": type(exc).__name__}


def _post(url: str, payload: dict) -> tuple[int, dict]:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=2.5) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, {}
    except Exception:
        return 504, {}


def handle_checkout(_: dict) -> tuple[int, dict]:
    time.sleep(random.uniform(0.001, 0.004))  # a little real work: auth, validation
    code, order = _post(f"{ORDERS_URL}/orders", {"item": random.choice(["coffee", "tea", "bagel"]), "qty": 1})
    if code >= 300:
        return 502, {"error": "orders failed"}
    code, pay = _post(f"{PAYMENTS_URL}/payments", {"order_id": order.get("order_id"), "amount": 4.5})
    if code >= 300:
        return 502, {"error": "payments failed"}
    return 200, {"ok": True, **order, **pay}


ROUTES = {
    "gateway": ("GET", "/checkout", handle_checkout),
    "orders": ("POST", "/orders", handle_orders),
    "payments": ("POST", "/payments", handle_payments),
}


def make_handler(role: str):
    method, path, fn = ROUTES[role]

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):  # keep the terminal quiet
            pass

        def _send(self, code: int, body: bytes, ctype: str = "application/json"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _route(self, verb: str):
            if verb == "GET" and self.path == "/metrics":
                return self._send(200, generate_latest(registry), CONTENT_TYPE_LATEST)
            if verb == "GET" and self.path == "/healthz":
                return self._send(200, b'{"ok":true}')
            if verb != method or self.path.split("?")[0] != path:
                return self._send(404, b"{}")
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}") if length else {}
            start = time.perf_counter()
            code, out = fn(body)
            DURATION.labels(path).observe(time.perf_counter() - start)
            REQUESTS.labels(path, str(code)).inc()
            self._send(code, json.dumps(out).encode())

        def do_GET(self):
            self._route("GET")

        def do_POST(self):
            self._route("POST")

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("role", choices=sorted(ROUTES))
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--host", default="0.0.0.0")
    args = ap.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), make_handler(args.role))
    server.daemon_threads = True
    print(f"{args.role} listening on :{args.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
