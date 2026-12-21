"""The conductor: turns signals into notes.

The rules, in one place:

* Traffic sets the tempo and how busy each part plays.
* Latency bends the pitch. A service running twice as slow as its usual
  plays about a semitone flat, so the band sounds out of tune before
  anything has failed.
* Errors push notes off-key and make them drop out.
* A voice that is down stops playing, and a low dissonant drone takes its
  place, so you hear what is missing.

When everything is healthy every note comes from one pentatonic scale over
a four-chord loop, so a healthy system always sounds pleasant.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from .signals import Signals

# MIDI note numbers. Progression: Cmaj7 - Am7 - Fmaj7 - G6 (one bar each).
CHORDS = [
    (48, (0, 4, 7, 11)),   # C
    (45, (0, 3, 7, 10)),   # Am
    (41, (0, 4, 7, 11)),   # F
    (43, (0, 4, 7, 9)),    # G6
]
PENTATONIC = (0, 2, 4, 7, 9)  # C major pentatonic, as pitch classes
STEPS_PER_BAR = 16


def midi_to_hz(m: float) -> float:
    return 440.0 * 2.0 ** ((m - 69.0) / 12.0)


@dataclass
class Note:
    t: float              # start time, seconds
    voice: str            # which service played it
    inst: str             # drums | bass | pluck | pad | bells | drone | glitch
    freq: float = 0.0     # Hz (0 for unpitched)
    dur: float = 0.2      # seconds
    vel: float = 0.8      # 0..1
    cents: float = 0.0    # pitch bend applied by latency and errors
    grit: float = 0.0     # 0..1, how broken it should sound
    off_key: bool = False
    drum: str = ""        # kick | snare | hat for drums


@dataclass
class VoiceState:
    base_rps: float = 0.0
    base_lat: float = 0.0
    calib_n: int = 0
    slow: float = 0.0
    err: float = 0.0
    busy: float = 1.0
    down: float = 0.0
    melody_idx: int = 2


@dataclass
class Mood:
    """What the listener should be hearing, for captions and visuals."""

    tempo: float = 100.0
    stress: dict[str, dict] = field(default_factory=dict)


class Conductor:
    def __init__(self, instruments: dict[str, str], seed: int = 7, calibrate_s: float = 8.0,
                 base_tempo: float = 100.0, cents_per_doubling: float = 90.0, latency_floor_ms: float = 5.0):
        self.instruments = dict(instruments)
        self.rng = random.Random(seed)
        self.calibrate_s = calibrate_s
        self.base_tempo = base_tempo
        self.cents_per_doubling = cents_per_doubling
        self.latency_floor_ms = latency_floor_ms
        self.state = {name: VoiceState() for name in instruments}
        self.tempo = base_tempo
        self.step = 0
        self.started_at: float | None = None

    # ---------------------------------------------------------------- timing
    def step_seconds(self) -> float:
        return 60.0 / self.tempo / 4.0

    # --------------------------------------------------------------- signals
    def _listen(self, t: float, signals: dict[str, Signals]) -> None:
        if self.started_at is None:
            self.started_at = t
        calibrating = t - self.started_at < self.calibrate_s
        busies = []
        for name, st in self.state.items():
            s = signals.get(name, Signals()).clean()
            healthy = s.up >= 1 and s.errors < 0.02
            if healthy and (calibrating or st.calib_n == 0):
                st.calib_n += 1
                k = 1.0 / st.calib_n
                st.base_rps += (s.rps - st.base_rps) * k
                if s.latency_ms > 0:
                    st.base_lat = s.latency_ms if st.base_lat == 0 else st.base_lat + (s.latency_ms - st.base_lat) * k
            elif healthy and st.base_lat > 0 and s.latency_ms < st.base_lat * 1.3:
                # drift slowly with a healthy system so a new normal stops sounding wrong
                st.base_lat += (s.latency_ms - st.base_lat) * 0.002
            slow = 0.0
            if st.calib_n > 0 and s.latency_ms > 0:
                floor = self.latency_floor_ms  # ignore jitter on very fast calls
                ratio = (s.latency_ms + floor) / (st.base_lat + floor)
                slow = min(3.0, max(0.0, math.log2(ratio) - 0.15))
            busy = 1.0 if st.base_rps <= 0 else min(2.0, s.rps / st.base_rps)
            a = 0.35
            st.slow += (slow - st.slow) * a
            st.err += (s.errors - st.err) * a
            st.busy += (busy - st.busy) * a
            st.down = 1.0 - s.up
            if self.instruments[name] != "pad":
                busies.append(st.busy)
        avg_busy = sum(busies) / len(busies) if busies else 1.0
        target = self.base_tempo * (0.85 + 0.15 * avg_busy)
        self.tempo += (min(128.0, max(78.0, target)) - self.tempo) * 0.1

    def mood(self) -> Mood:
        return Mood(tempo=self.tempo, stress={
            n: {"slow": st.slow, "err": st.err, "down": st.down, "busy": st.busy} for n, st in self.state.items()})

    # ----------------------------------------------------------------- notes
    def advance(self, t: float, signals: dict[str, Signals]) -> list[Note]:
        """Read the signals at time t and return the notes for this 16th step."""
        self._listen(t, signals)
        step = self.step % STEPS_PER_BAR
        bar = self.step // STEPS_PER_BAR
        root, chord = CHORDS[bar % len(CHORDS)]
        notes: list[Note] = []
        for name, inst in self.instruments.items():
            st = self.state[name]
            if st.down >= 1:
                if step == 0:
                    notes.append(self._drone(t, name, root))
                continue
            maker = getattr(self, f"_play_{inst}", None)
            if maker:
                notes.extend(maker(t, name, st, step, bar, root, chord))
        self.step += 1
        return notes

    def _bend(self, st: VoiceState) -> tuple[float, bool]:
        cents = -self.cents_per_doubling * st.slow
        if st.slow > 0.3:
            cents += self.rng.uniform(-12, 12) * st.slow  # wobble: unsteady, like a tired singer
        off = self.rng.random() < min(0.95, st.err * 1.6)
        if off:
            cents += 100.0 * self.rng.choice((1, -1, 6, 1)) + self.rng.uniform(-50, 50) * st.err
        return cents, off

    def _drops(self, st: VoiceState) -> bool:
        # errors make notes drop out; so does traffic that never arrives
        quiet = max(0.0, 0.35 - st.busy) / 0.35 if st.base_rps > 0 else 0.0
        return self.rng.random() < max(st.err * 0.55, quiet)

    def _pitched(self, t, name, inst, st, midi, dur, vel) -> Note:
        cents, off = self._bend(st)
        lag = 0.025 * st.slow  # slow services also play late, like they are dragging
        return Note(t=t + lag, voice=name, inst=inst, freq=midi_to_hz(midi), dur=dur, vel=vel,
                    cents=cents, grit=st.err, off_key=off)

    def _play_drums(self, t, name, st, step, bar, root, chord):
        out = []
        busy = st.busy
        hits = []
        if step in (0, 8) or (step == 10 and busy > 1.15):
            hits.append(("kick", 0.95))
        if step in (4, 12):
            hits.append(("snare", 0.7))
        if step % 2 == 0 or (busy > 1.25 and self.rng.random() < 0.6):
            hits.append(("hat", 0.35 + 0.15 * (step % 4 == 0)))
        for drum, vel in hits:
            if self._drops(st):
                continue
            if self.rng.random() < st.err * 0.8:
                out.append(Note(t=t, voice=name, inst="glitch", dur=0.12, vel=0.6, grit=st.err))
                continue
            out.append(Note(t=t + 0.02 * st.slow * (drum == "hat"), voice=name, inst="drums", drum=drum,
                            dur=0.3, vel=vel, grit=st.err))
        return out

    def _play_bass(self, t, name, st, step, bar, root, chord):
        if step not in (0, 6, 10) and not (step == 14 and st.busy > 1.1):
            return []
        if self._drops(st):
            return []
        midi = root - 12 + (7 if step == 10 and bar % 2 else 0)
        dur = self.step_seconds() * (5 if step == 0 else 3)
        return [self._pitched(t, name, "bass", st, midi, dur, 0.85)]

    def _play_pluck(self, t, name, st, step, bar, root, chord):
        if step % 2:
            return []
        if self.rng.random() > 0.5 + 0.3 * min(1.5, st.busy):
            return []
        if self._drops(st):
            return []
        # walk over the scale, leaning on chord tones
        tones = sorted({(root + c) % 12 for c in chord} | set(PENTATONIC))
        st.melody_idx = max(0, min(len(tones) * 2 - 1, st.melody_idx + self.rng.choice((-1, -1, 1, 1, 2, -2, 0))))
        octave, idx = divmod(st.melody_idx, len(tones))
        midi = 72 + 12 * octave - 12 + tones[idx]
        return [self._pitched(t, name, "pluck", st, midi, self.step_seconds() * 3, 0.6)]

    def _play_bells(self, t, name, st, step, bar, root, chord):
        if step % 4 or self.rng.random() > 0.35 + 0.2 * min(1.0, st.busy):
            return []
        if self._drops(st):
            return []
        pc = self.rng.choice(PENTATONIC)
        return [self._pitched(t, name, "bells", st, 84 + pc, 1.2, 0.4)]

    def _play_pad(self, t, name, st, step, bar, root, chord):
        if step != 0:
            return []
        bar_s = self.step_seconds() * STEPS_PER_BAR
        notes = []
        for c in chord:
            midi = root + 12 + c
            n = self._pitched(t, name, "pad", st, midi, bar_s * 1.08, 0.5)
            notes.append(n)
        return notes

    def _drone(self, t, name, root):
        bar_s = self.step_seconds() * STEPS_PER_BAR
        return Note(t=t, voice=name, inst="drone", freq=midi_to_hz(root - 12), dur=bar_s * 1.1, vel=0.9, grit=1.0)
