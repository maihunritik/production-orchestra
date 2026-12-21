from orchestra.engine import CHORDS, PENTATONIC, Conductor, midi_to_hz
from orchestra.signals import Signals
import math

INST = {"gw": "drums", "orders": "pluck", "pay": "bass", "db": "pad"}


def healthy():
    return {"gw": Signals(40, 12, 0, 1), "orders": Signals(40, 4, 0, 1), "pay": Signals(40, 4, 0, 1),
            "db": Signals(0, 0.4, 0, 1)}


def run(conductor, signals_fn, seconds, t=0.0):
    notes = []
    while t < seconds:
        notes += conductor.advance(t, signals_fn(t))
        t += conductor.step_seconds()
    return notes, t


def in_scale(freq):
    pc = round(69 + 12 * math.log2(freq / 440)) % 12
    allowed = set(PENTATONIC)
    for root, chord in CHORDS:
        allowed |= {(root + c) % 12 for c in chord}
    return pc in allowed


def test_healthy_system_plays_in_tune():
    c = Conductor(INST, seed=1)
    notes, _ = run(c, lambda t: healthy(), 20)
    pitched = [n for n in notes if n.freq]
    assert pitched, "should play something"
    assert all(abs(n.cents) < 1 and not n.off_key for n in pitched)
    assert all(in_scale(n.freq) for n in pitched)
    assert {n.inst for n in notes} >= {"drums", "pluck", "bass", "pad"}


def test_latency_makes_the_part_go_flat():
    c = Conductor(INST, seed=2)
    _, t = run(c, lambda t: healthy(), 10)
    slow = healthy()
    slow["orders"] = Signals(40, 120, 0, 1)
    notes, _ = run(c, lambda _: slow, t + 6, t)
    orders = [n for n in notes if n.voice == "orders"]
    assert orders and sum(n.cents for n in orders) / len(orders) < -150
    others = [n for n in notes if n.voice == "pay"]
    assert all(abs(n.cents) < 1 for n in others)  # only the slow service is out of tune


def test_errors_push_notes_off_key_and_down_voice_drones():
    c = Conductor(INST, seed=3)
    _, t = run(c, lambda t: healthy(), 10)
    broken = healthy()
    broken["orders"] = Signals(40, 1, 1.0, 1)
    broken["db"] = Signals(0, 0, 0, 0)
    notes, _ = run(c, lambda _: broken, t + 8, t)
    orders = [n for n in notes if n.voice == "orders"]
    assert all(n.off_key for n in orders[2:])
    db = [n for n in notes if n.voice == "db"]
    assert db and all(n.inst == "drone" for n in db)


def test_same_seed_same_music():
    a, _ = run(Conductor(INST, seed=9), lambda t: healthy(), 8)
    b, _ = run(Conductor(INST, seed=9), lambda t: healthy(), 8)
    assert [(n.t, n.inst, n.freq) for n in a] == [(n.t, n.inst, n.freq) for n in b]


def test_midi_to_hz():
    assert midi_to_hz(69) == 440
    assert round(midi_to_hz(60), 2) == 261.63
