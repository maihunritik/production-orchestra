"""A small software synthesizer: numpy only, no samples, no sound card needed.

Each instrument is a function that returns a mono buffer for one note.
``render`` mixes a list of notes into a stereo track with a little reverb.
``Streamer`` does the same in chunks, for live listening.
"""

from __future__ import annotations

import numpy as np

from .engine import Note

SR = 44100

PAN = {"drums": 0.0, "bass": 0.0, "pluck": -0.35, "pad": 0.25, "bells": 0.45, "drone": 0.0, "glitch": 0.2}
GAIN = {"drums": 0.8, "bass": 0.75, "pluck": 0.6, "pad": 0.5, "bells": 0.75, "drone": 0.55, "glitch": 0.9}


def _t(n: int) -> np.ndarray:
    return np.arange(n, dtype=np.float64) / SR


def _env(n: int, attack: float, release: float, sustain_until: int | None = None) -> np.ndarray:
    a = max(1, int(attack * SR))
    env = np.ones(n)
    env[:a] = np.linspace(0, 1, min(a, n))[: min(a, n)] if n else env[:a]
    r = max(1, int(release * SR))
    start = n - r if sustain_until is None else min(n - 1, sustain_until)
    start = max(0, start)
    env[start:] *= np.linspace(1, 0, n - start)
    return env


def _crush(x: np.ndarray, grit: float, rng: np.random.Generator) -> np.ndarray:
    """Errors make a note sound broken: saturation, then bit and sample-rate reduction."""
    if grit <= 0.05:
        return x
    drive = 1 + 6 * grit
    y = np.tanh(x * drive) / np.tanh(drive)
    bits = max(3, int(12 - 9 * grit))
    q = 2 ** (bits - 1)
    y = np.round(y * q) / q
    hold = 1 + int(10 * grit)
    if hold > 1:
        y = np.repeat(y[::hold], hold)[: len(x)]
    return y


def kick(n_dur: float, vel: float) -> np.ndarray:
    n = int(0.38 * SR)
    t = _t(n)
    f = 45 + 95 * np.exp(-t * 28)
    phase = 2 * np.pi * np.cumsum(f) / SR
    body = np.sin(phase) * np.exp(-t * 7.5)
    click = np.sin(2 * np.pi * 2800 * t) * np.exp(-t * 300) * 0.12
    return (body + click) * vel


def snare(rng, vel: float) -> np.ndarray:
    n = int(0.22 * SR)
    t = _t(n)
    noise = rng.standard_normal(n)
    noise = noise - np.concatenate(([0], noise[:-1])) * 0.6  # brighten
    tone = np.sin(2 * np.pi * 185 * t) * np.exp(-t * 30)
    return (noise * 0.2 * np.exp(-t * 18) + tone * 0.6) * vel


def hat(rng, vel: float) -> np.ndarray:
    n = int(0.06 * SR)
    t = _t(n)
    x = rng.standard_normal(n)
    x = np.diff(np.diff(x, prepend=0), prepend=0)  # crude high-pass
    return x * 0.12 * np.exp(-t * 70) * vel


def pluck(freq: float, dur: float, vel: float) -> np.ndarray:
    n = int((dur + 0.6) * SR)
    t = _t(n)
    out = np.zeros(n)
    for h in range(1, 9):
        if freq * h > 12000:
            break
        decay = 3.0 + 1.6 * h
        out += np.sin(2 * np.pi * freq * h * t + h) * np.exp(-t * decay) / h ** 1.1
    out *= _env(n, 0.004, 0.08)
    return out * vel * 0.7


def bells(freq: float, dur: float, vel: float) -> np.ndarray:
    n = int((dur + 1.0) * SR)
    t = _t(n)
    mod = np.sin(2 * np.pi * freq * 3.5 * t) * 2.2 * np.exp(-t * 3)
    car = np.sin(2 * np.pi * freq * t + mod)
    return car * np.exp(-t * 2.2) * _env(n, 0.002, 0.05) * vel * 0.6


def bass(freq: float, dur: float, vel: float) -> np.ndarray:
    n = int((dur + 0.12) * SR)
    t = _t(n)
    x = np.sin(2 * np.pi * freq * t) + 0.35 * np.sin(2 * np.pi * 2 * freq * t) + 0.12 * np.sin(2 * np.pi * 3 * freq * t)
    x *= 1 + 0.4 * np.exp(-t * 14)  # pluck at the start
    return x * _env(n, 0.006, 0.1) * vel * 0.55


def pad(freq: float, dur: float, vel: float, rng) -> np.ndarray:
    n = int((dur + 0.9) * SR)
    t = _t(n)
    out = np.zeros(n)
    for detune in (-0.08, 0.0, 0.07):
        f = freq * 2 ** (detune / 12)
        lfo = 1 + 0.002 * np.sin(2 * np.pi * (0.2 + rng.random() * 0.2) * t)
        for h in range(1, 7):
            out += np.sin(2 * np.pi * f * h * t * lfo + rng.random() * 6.28) / h ** 1.6
    out /= 6
    return out * _env(n, 0.7, 0.9) * vel


def drone(freq: float, dur: float, vel: float, rng) -> np.ndarray:
    """The sound of something missing: a beating low cluster with a tritone in it."""
    n = int((dur + 0.6) * SR)
    t = _t(n)
    out = np.zeros(n)
    for ratio, amp in ((1.0, 1.0), (2 ** (6 / 12), 0.7), (2 ** (1 / 12), 0.6), (2.0, 0.4)):
        f = freq * ratio
        out += amp * (np.sin(2 * np.pi * f * t) + 0.5 * np.sin(2 * np.pi * (f * 1.006) * t))
    rumble = rng.standard_normal(n)
    rumble = np.convolve(rumble, np.ones(200) / 200, mode="same") * 3
    swell = 0.6 + 0.4 * np.sin(2 * np.pi * 0.5 * t)
    return (out * 0.35 + rumble) * swell * _env(n, 0.25, 0.6) * vel


def glitch(rng, vel: float) -> np.ndarray:
    n = int(0.1 * SR)
    t = _t(n)
    f = rng.uniform(700, 2400)
    x = np.sign(np.sin(2 * np.pi * f * t)) * np.exp(-t * 35)
    return x * 0.25 * vel


def voice_buffer(note: Note, rng: np.random.Generator) -> np.ndarray:
    freq = note.freq * 2 ** (note.cents / 1200.0) if note.freq else 0.0
    if note.inst == "drums":
        x = {"kick": lambda: kick(note.dur, note.vel), "snare": lambda: snare(rng, note.vel),
             "hat": lambda: hat(rng, note.vel)}[note.drum or "hat"]()
    elif note.inst == "pluck":
        x = pluck(freq, note.dur, note.vel)
    elif note.inst == "bells":
        x = bells(freq, note.dur, note.vel)
    elif note.inst == "bass":
        x = bass(freq, note.dur, note.vel)
    elif note.inst == "pad":
        x = pad(freq, note.dur, note.vel, rng)
    elif note.inst == "drone":
        x = drone(freq, note.dur, note.vel, rng)
    elif note.inst == "glitch":
        x = glitch(rng, note.vel)
    else:
        return np.zeros(1)
    return _crush(x, note.grit if note.inst not in ("drone",) else 0.0, rng) * GAIN.get(note.inst, 0.5)


def _place(buf: np.ndarray, x: np.ndarray, start: int, pan: float) -> None:
    if start >= buf.shape[1] or start + len(x) <= 0:
        return
    lo = max(0, start)
    hi = min(buf.shape[1], start + len(x))
    seg = x[lo - start: hi - start]
    left = np.cos((pan + 1) * np.pi / 4)
    right = np.sin((pan + 1) * np.pi / 4)
    buf[0, lo:hi] += seg * left
    buf[1, lo:hi] += seg * right


def reverb_ir(seconds: float = 1.8, seed: int = 3) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    t = _t(n)
    ir = rng.standard_normal((2, n)) * np.exp(-t * 3.2)
    ir = np.apply_along_axis(lambda r: np.convolve(r, np.ones(8) / 8, mode="same"), 1, ir)  # darker tail
    ir[:, : int(0.012 * SR)] = 0  # pre-delay
    return ir / np.sqrt((ir ** 2).sum(axis=1, keepdims=True))


def _fft_convolve(x: np.ndarray, h: np.ndarray) -> np.ndarray:
    n = len(x) + len(h) - 1
    size = 1 << (n - 1).bit_length()
    return np.fft.irfft(np.fft.rfft(x, size) * np.fft.rfft(h, size), size)[:n]


def master(dry: np.ndarray, wet: np.ndarray, mix: float = 0.22) -> np.ndarray:
    y = dry * (1 - mix * 0.5) + wet * mix
    return np.tanh(y * 1.1) / np.tanh(1.1)


def render(notes: list[Note], seconds: float, seed: int = 11, reverb: float = 0.22) -> np.ndarray:
    """Mix notes into a stereo float32 array shaped (n, 2), peaks at about -1 dBFS."""
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    buf = np.zeros((2, n + SR * 3))
    for note in notes:
        x = voice_buffer(note, rng)
        _place(buf, x, int(note.t * SR), PAN.get(note.inst, 0.0))
    ir = reverb_ir()
    wet = np.stack([_fft_convolve(buf[c], ir[c])[: buf.shape[1]] for c in range(2)])
    y = master(buf, wet, reverb)[:, :n]
    peak = np.max(np.abs(y)) or 1.0
    y = y / peak * 0.89
    return y.T.astype(np.float32)


class Streamer:
    """Chunked version of ``render`` for live listening: same sound, bounded memory."""

    def __init__(self, chunk_s: float = 0.25, seed: int = 11, reverb: float = 0.22, gain: float = 0.35):
        self.chunk = int(chunk_s * SR)
        self.rng = np.random.default_rng(seed)
        self.reverb = reverb
        self.gain = gain
        self.ir = reverb_ir()
        self.pos = 0  # samples already emitted
        self.dry = np.zeros((2, self.chunk * 4 + SR * 4))
        self.tail = np.zeros((2, len(self.ir[0]) - 1))

    def add(self, notes: list[Note], t0: float = 0.0) -> None:
        for note in notes:
            start = int((note.t - t0) * SR) - self.pos
            x = voice_buffer(note, self.rng)
            need = max(0, start + len(x))
            if need > self.dry.shape[1]:
                self.dry = np.concatenate([self.dry, np.zeros((2, need - self.dry.shape[1]))], axis=1)
            _place(self.dry, x, max(0, start), PAN.get(note.inst, 0.0))

    def pull(self) -> np.ndarray:
        """Return the next chunk as (chunk, 2) float32."""
        block = self.dry[:, : self.chunk].copy()
        self.dry = np.concatenate([self.dry[:, self.chunk:], np.zeros((2, self.chunk))], axis=1)
        wet = np.stack([_fft_convolve(block[c], self.ir[c]) for c in range(2)])
        wet[:, : self.tail.shape[1]] += self.tail
        out_wet = wet[:, : self.chunk]
        self.tail = wet[:, self.chunk:]
        self.pos += self.chunk
        y = master(block * self.gain, out_wet * self.gain, self.reverb)
        return y.T.astype(np.float32)


def write_wav(path: str, stereo: np.ndarray) -> None:
    import wave

    pcm = (np.clip(stereo, -1, 1) * 32767).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())
