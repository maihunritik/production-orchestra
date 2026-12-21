"""The Week 2 video, as a script: healthy, then the database slows, then it dies, then it comes back.

Start the shop first (demo/run_local.sh up, or docker compose up), then:

    python -m demo.scenario --out run.jsonl
    python -m orchestra render run.jsonl --out production-orchestra.mp4
"""

from __future__ import annotations

import argparse
import json
import threading
import time

from demo import chaos, loadgen
from orchestra.cli import Recorder
from orchestra.signals import Frame
from orchestra.sources import load_config

SCENES = [
    # (start second, caption, action)
    (0, "Healthy: every service in tune", None),
    (16, "Database slowing: the music goes flat. Dashboard: still green.", "slow"),
    (27, "Database killed: off-key, falling apart", "kill"),
    (41, "Database back: back in tune", "start"),
]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="examples/demo.toml")
    ap.add_argument("--out", default="run.jsonl")
    ap.add_argument("--seconds", type=float, default=52)
    ap.add_argument("--rps", type=float, default=40)
    ap.add_argument("--warmup", type=float, default=6)
    args = ap.parse_args()

    source, music = load_config(args.config)
    stop = threading.Event()
    threading.Thread(target=loadgen.run, args=("http://127.0.0.1:8080/checkout", args.rps, 0, stop),
                     daemon=True).start()
    print(f"warming up for {args.warmup:.0f}s...", flush=True)
    time.sleep(args.warmup)

    rec = Recorder(source, interval=0.25)
    with open(args.out, "w") as fh:
        fh.write(json.dumps({"meta": {"instruments": source.instruments(), "music": music,
                                      "scenes": [[s, c] for s, c, _ in SCENES]}}) + "\n")
        t0 = time.monotonic()
        rec.on_frame(lambda f: fh.write(json.dumps(Frame(f.t - t0, f.voices, f.label).to_dict()) + "\n"))
        rec.start()
        for i, (at, caption, action) in enumerate(SCENES):
            time.sleep(max(0.0, t0 + at - time.monotonic()))
            rec.label = caption
            print(f"[{time.monotonic() - t0:5.1f}s] {caption}", flush=True)
            if action == "slow":
                end = SCENES[i + 1][0]
                threading.Thread(target=chaos.slow, args=(end - at - 0.5,), daemon=True).start()
            elif action == "kill":
                chaos.kill()
            elif action == "start":
                chaos.start()
        time.sleep(max(0.0, t0 + args.seconds - time.monotonic()))
        rec.stop()
        time.sleep(0.4)
    stop.set()
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
