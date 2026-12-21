"""The four signals every voice in the orchestra listens to."""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
import math


@dataclass
class Signals:
    """A point-in-time reading for one voice (usually one service).

    rps        requests per second (sets how busy the part is)
    latency_ms typical response time (moves the pitch)
    errors     share of failed requests, 0..1 (pushes notes off-key)
    up         1 if the thing is reachable, 0 if it is down
    """

    rps: float = 0.0
    latency_ms: float = 0.0
    errors: float = 0.0
    up: float = 1.0

    def clean(self) -> "Signals":
        def ok(v, default):
            return default if v is None or isinstance(v, float) and (math.isnan(v) or math.isinf(v)) else float(v)

        return Signals(
            rps=max(0.0, ok(self.rps, 0.0)),
            latency_ms=max(0.0, ok(self.latency_ms, 0.0)),
            errors=min(1.0, max(0.0, ok(self.errors, 0.0))),
            up=1.0 if ok(self.up, 1.0) >= 0.5 else 0.0,
        )

    def to_dict(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_dict(d: dict) -> "Signals":
        return Signals(**{k: d.get(k, v) for k, v in asdict(Signals()).items()}).clean()

    @staticmethod
    def lerp(a: "Signals", b: "Signals", t: float) -> "Signals":
        t = min(1.0, max(0.0, t))
        return Signals(
            rps=a.rps + (b.rps - a.rps) * t,
            latency_ms=a.latency_ms + (b.latency_ms - a.latency_ms) * t,
            errors=a.errors + (b.errors - a.errors) * t,
            up=b.up if t >= 0.5 else a.up,
        )


@dataclass
class Frame:
    """All voices' signals at one moment, plus an optional scene label."""

    t: float
    voices: dict[str, Signals] = field(default_factory=dict)
    label: str = ""

    def to_dict(self) -> dict:
        return {"t": round(self.t, 3), "label": self.label,
                "voices": {k: v.to_dict() for k, v in self.voices.items()}}

    @staticmethod
    def from_dict(d: dict) -> "Frame":
        return Frame(t=float(d["t"]), label=d.get("label", ""),
                     voices={k: Signals.from_dict(v) for k, v in d.get("voices", {}).items()})
