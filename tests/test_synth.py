import numpy as np

from orchestra.engine import Conductor
from orchestra.signals import Signals
from orchestra.synth import SR, Streamer, render

INST = {"gw": "drums", "orders": "pluck", "pay": "bass", "db": "pad", "x": "bells"}


def notes_for(seconds, broken=False):
    c = Conductor(INST, seed=4)
    t, out = 0.0, []
    while t < seconds:
        sig = {k: Signals(40, 5, 0.9 if broken else 0, 0 if broken and k == "db" else 1) for k in INST}
        out += c.advance(t, sig)
        t += c.step_seconds()
    return out


def test_render_is_stereo_and_never_clips():
    y = render(notes_for(4), 4)
    assert y.shape == (4 * SR, 2)
    assert np.isfinite(y).all()
    assert np.abs(y).max() <= 0.9
    assert np.sqrt((y ** 2).mean()) > 0.02  # not silent


def test_broken_system_still_renders():
    y = render(notes_for(4, broken=True), 4)
    assert np.isfinite(y).all() and np.abs(y).max() <= 0.9


def test_streamer_produces_continuous_chunks():
    s = Streamer(chunk_s=0.25)
    s.add(notes_for(2))
    chunks = [s.pull() for _ in range(8)]
    assert all(c.shape == (int(0.25 * SR), 2) for c in chunks)
    y = np.concatenate(chunks)
    assert np.isfinite(y).all() and np.abs(y).max() <= 1.0 and np.abs(y).max() > 0.01
