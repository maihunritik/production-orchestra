"""Play a recorded timeline of frames through the conductor (offline)."""

from __future__ import annotations

import json
from bisect import bisect_right

from .engine import Conductor, Note
from .signals import Frame, Signals


def load_timeline(path: str) -> tuple[dict, list[Frame]]:
    meta: dict = {}
    frames: list[Frame] = []
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            d = json.loads(line)
            if "meta" in d:
                meta = d["meta"]
            else:
                frames.append(Frame.from_dict(d))
    frames.sort(key=lambda f: f.t)
    return meta, frames


def signals_at(frames: list[Frame], t: float) -> dict[str, Signals]:
    """Signals at time t, interpolated between the two nearest frames."""
    if not frames:
        return {}
    times = [f.t for f in frames]
    i = bisect_right(times, t)
    if i <= 0:
        return frames[0].voices
    if i >= len(frames):
        return frames[-1].voices
    a, b = frames[i - 1], frames[i]
    k = (t - a.t) / max(1e-9, b.t - a.t)
    return {name: Signals.lerp(a.voices.get(name, Signals()), b.voices.get(name, Signals()), k)
            for name in set(a.voices) | set(b.voices)}


def compose(frames: list[Frame], instruments: dict[str, str], seed: int = 7, **conductor_kw):
    """Return (notes, moods) where moods is a list of (t, Mood) for visuals."""
    c = Conductor(instruments, seed=seed, **conductor_kw)
    t0 = frames[0].t
    end = frames[-1].t
    t = t0
    notes: list[Note] = []
    moods = []
    while t < end:
        step_notes = c.advance(t, signals_at(frames, t))
        for n in step_notes:
            n.t -= t0
        notes.extend(step_notes)
        moods.append((t - t0, c.mood()))
        t += c.step_seconds()
    return notes, moods
