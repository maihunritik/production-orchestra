"""Steady, gently breathing traffic against the gateway.

    python -m demo.loadgen --rps 40 --seconds 120
"""

from __future__ import annotations

import argparse
import math
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor


def hit(url: str) -> None:
    try:
        with urllib.request.urlopen(url, timeout=3) as r:
            r.read()
    except urllib.error.HTTPError:
        pass
    except Exception:
        pass


def run(url: str, rps: float, seconds: float, stop: threading.Event | None = None, swing: float = 0.2) -> None:
    stop = stop or threading.Event()
    start = time.monotonic()
    nxt = start
    with ThreadPoolExecutor(max_workers=64) as pool:
        while not stop.is_set():
            now = time.monotonic()
            if seconds and now - start > seconds:
                break
            rate = rps * (1 + swing * math.sin(2 * math.pi * (now - start) / 24.0))
            pool.submit(hit, url)
            nxt += 1.0 / max(0.1, rate)
            time.sleep(max(0.0, nxt - time.monotonic()))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8080/checkout")
    ap.add_argument("--rps", type=float, default=40)
    ap.add_argument("--seconds", type=float, default=0, help="0 = run until stopped")
    args = ap.parse_args()
    run(args.url, args.rps, args.seconds)


if __name__ == "__main__":
    main()
