"""Where the orchestra reads its signals from.

Two kinds of source, so it can sit on top of almost any setup:

* ``scrape``: read Prometheus-format ``/metrics`` endpoints directly.
  No Prometheus server needed.
* ``prometheus``: run PromQL against a Prometheus-compatible HTTP API.
  That covers Prometheus itself, Thanos, Mimir, VictoriaMetrics, and a
  Grafana data source through Grafana's proxy URL.

``discover_prometheus`` builds a whole orchestra from a Prometheus URL by
looking at which jobs exist and which common HTTP metrics they export.
"""

from __future__ import annotations

import base64
import json
import os
import re
import time
import urllib.parse
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Iterable

from prometheus_client.parser import text_string_to_metric_families

from .signals import Signals

INSTRUMENTS = ("drums", "bass", "pluck", "pad", "bells")
DB_HINTS = ("postgres", "pg", "mysql", "maria", "redis", "mongo", "db", "database", "kafka", "cassandra", "elastic")


def _expand(value: str) -> str:
    """Expand ${ENV_VAR} so tokens stay out of config files."""
    return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", lambda m: os.environ.get(m.group(1), ""), value)


def _http_get(url: str, headers: dict[str, str] | None = None, timeout: float = 2.0) -> bytes:
    req = urllib.request.Request(url, headers={k: _expand(v) for k, v in (headers or {}).items()})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - user-configured URL
        return resp.read()


# --------------------------------------------------------------------------- scrape


@dataclass
class ScrapeVoice:
    name: str
    url: str
    instrument: str = "pluck"
    requests: str | None = "http_requests_total"
    duration: str | None = "http_request_duration_seconds"
    error_label: str | None = None          # "code" or "status"; auto-detected if None
    error_pattern: str = r"5..|error|ERROR"
    labels: dict[str, str] = field(default_factory=dict)
    up_gauge: str | None = None              # e.g. pg_up
    latency_gauge: str | None = None         # gauge in seconds, e.g. pg_probe_latency_seconds
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class _Sample:
    t: float
    requests: float
    errors: float
    dur_sum: float
    dur_count: float


def parse_scrape(text: str, v: ScrapeVoice) -> dict:
    """Pull the totals one voice needs out of a /metrics page."""
    out = {"requests": 0.0, "errors": 0.0, "dur_sum": 0.0, "dur_count": 0.0,
           "up_gauge": None, "latency_gauge": None, "found_requests": False}
    label_res = {k: re.compile(p) for k, p in v.labels.items()}
    err_re = re.compile(v.error_pattern)

    def labels_ok(labels: dict) -> bool:
        return all(k in labels and r.fullmatch(labels[k]) for k, r in label_res.items())

    for fam in text_string_to_metric_families(text):
        for s in fam.samples:
            if not labels_ok(s.labels):
                continue
            if v.requests and s.name == v.requests:
                out["requests"] += s.value
                out["found_requests"] = True
                key = v.error_label or ("code" if "code" in s.labels else "status" if "status" in s.labels else None)
                if key and key in s.labels and err_re.fullmatch(s.labels[key]):
                    out["errors"] += s.value
            elif v.duration and s.name == v.duration + "_sum":
                out["dur_sum"] += s.value
            elif v.duration and s.name == v.duration + "_count":
                out["dur_count"] += s.value
            elif v.up_gauge and s.name == v.up_gauge:
                out["up_gauge"] = s.value if out["up_gauge"] is None else min(out["up_gauge"], s.value)
            elif v.latency_gauge and s.name == v.latency_gauge:
                out["latency_gauge"] = s.value if out["latency_gauge"] is None else max(out["latency_gauge"], s.value)
    if not out["found_requests"] and v.duration:
        # Histograms carry their own request count; use it when there is no counter.
        out["requests"] = out["dur_count"]
    return out


class ScrapeSource:
    """Scrapes /metrics endpoints and turns counters into rates over a short window."""

    def __init__(self, voices: list[ScrapeVoice], window_s: float = 2.0,
                 fetch: Callable[[str, dict], str] | None = None, clock: Callable[[], float] = time.monotonic):
        self.voices = voices
        self.window_s = window_s
        self._fetch = fetch or (lambda url, headers: _http_get(url, headers).decode("utf-8", "replace"))
        self._clock = clock
        self._hist: dict[str, deque[_Sample]] = {v.name: deque() for v in voices}
        self._last: dict[str, Signals] = {}

    def instruments(self) -> dict[str, str]:
        return {v.name: v.instrument for v in self.voices}

    def read(self) -> dict[str, Signals]:
        now = self._clock()
        result: dict[str, Signals] = {}
        for v in self.voices:
            try:
                parsed = parse_scrape(self._fetch(v.url, v.headers), v)
            except Exception:  # endpoint down or unreachable: that voice is "down"
                self._hist[v.name].clear()
                result[v.name] = Signals(rps=0.0, latency_ms=0.0, errors=1.0, up=0.0)
                continue
            result[v.name] = self._update(v, now, parsed)
        self._last = result
        return result

    def _update(self, v: ScrapeVoice, now: float, p: dict) -> Signals:
        hist = self._hist[v.name]
        sample = _Sample(now, p["requests"], p["errors"], p["dur_sum"], p["dur_count"])
        if hist and sample.requests < hist[-1].requests:  # counter reset (process restarted)
            hist.clear()
        hist.append(sample)
        while len(hist) > 2 and now - hist[1].t >= self.window_s:
            hist.popleft()
        up = 1.0 if p["up_gauge"] is None else float(p["up_gauge"])
        lat_gauge = p["latency_gauge"]
        if len(hist) < 2:
            lat = lat_gauge * 1000.0 if lat_gauge is not None else 0.0
            return Signals(rps=0.0, latency_ms=lat, errors=0.0, up=up).clean()
        a, b = hist[0], hist[-1]
        dt = max(1e-6, b.t - a.t)
        d_req = max(0.0, b.requests - a.requests)
        d_err = max(0.0, b.errors - a.errors)
        d_sum = max(0.0, b.dur_sum - a.dur_sum)
        d_cnt = max(0.0, b.dur_count - a.dur_count)
        if lat_gauge is not None:
            lat = lat_gauge * 1000.0
        elif d_cnt > 0:
            lat = d_sum / d_cnt * 1000.0
        else:
            lat = self._last.get(v.name, Signals()).latency_ms
        return Signals(rps=d_req / dt, latency_ms=lat, errors=(d_err / d_req) if d_req > 0 else 0.0, up=up).clean()


# ----------------------------------------------------------------------- prometheus


@dataclass
class PromVoice:
    name: str
    instrument: str = "pluck"
    rps: str | None = None
    latency_ms: str | None = None
    errors: str | None = None
    up: str | None = None


class PrometheusSource:
    """Runs one PromQL instant query per signal per voice."""

    def __init__(self, url: str, voices: list[PromVoice], headers: dict[str, str] | None = None,
                 username: str | None = None, password: str | None = None, timeout: float = 3.0,
                 get: Callable[[str, dict], bytes] | None = None):
        self.url = url.rstrip("/")
        self.voices = voices
        self.headers = dict(headers or {})
        if username is not None:
            token = base64.b64encode(f"{_expand(username)}:{_expand(password or '')}".encode()).decode()
            self.headers["Authorization"] = f"Basic {token}"
        self.timeout = timeout
        self._get = get or (lambda u, h: _http_get(u, h, timeout))

    def instruments(self) -> dict[str, str]:
        return {v.name: v.instrument for v in self.voices}

    def query(self, promql: str) -> list[tuple[dict, float]]:
        url = f"{self.url}/api/v1/query?" + urllib.parse.urlencode({"query": promql})
        body = json.loads(self._get(url, self.headers))
        if body.get("status") != "success":
            raise RuntimeError(body.get("error", "query failed"))
        data = body["data"]
        if data["resultType"] == "scalar":
            return [({}, float(data["result"][1]))]
        return [(r.get("metric", {}), float(r["value"][1])) for r in data["result"]]

    def scalar(self, promql: str | None, default: float | None) -> float | None:
        if not promql:
            return default
        try:
            rows = self.query(promql)
        except Exception:
            return None
        if not rows:
            return default
        return float(rows[0][1])

    def read(self) -> dict[str, Signals]:
        out: dict[str, Signals] = {}
        for v in self.voices:
            up = self.scalar(v.up, 1.0)
            if up is None:  # Prometheus itself unreachable: say nothing rather than scream
                out[v.name] = Signals(up=1.0)
                continue
            out[v.name] = Signals(
                rps=self.scalar(v.rps, 0.0) or 0.0,
                latency_ms=self.scalar(v.latency_ms, 0.0) or 0.0,
                errors=self.scalar(v.errors, 0.0) or 0.0,
                up=up,
            ).clean()
        return out


# --------------------------------------------------------------------- discovery

# Metric names that common frameworks export, in the order we try them.
REQUEST_COUNTERS = [
    "http_server_requests_seconds_count",        # Spring Boot / Micrometer
    "http_requests_total",                       # most Prometheus client libraries
    "http_request_duration_seconds_count",       # Go, Python, Node histograms
    "http_server_request_duration_seconds_count",  # OpenTelemetry (current)
    "http_server_duration_milliseconds_count",   # OpenTelemetry (older)
]
ERROR_SERIES = [
    ("http_server_requests_seconds_count", "status"),
    ("http_requests_total", "code"),
    ("http_requests_total", "status"),
    ("http_request_duration_seconds_count", "code"),
    ("http_server_request_duration_seconds_count", "http_response_status_code"),
    ("http_server_duration_milliseconds_count", "http_status_code"),
]
LATENCY_PAIRS = [
    ("http_server_requests_seconds_sum", "http_server_requests_seconds_count", 1000.0),
    ("http_request_duration_seconds_sum", "http_request_duration_seconds_count", 1000.0),
    ("http_server_request_duration_seconds_sum", "http_server_request_duration_seconds_count", 1000.0),
    ("http_server_duration_milliseconds_sum", "http_server_duration_milliseconds_count", 1.0),
]
UP_GAUGES = ["pg_up", "mysql_up", "redis_up", "mongodb_up"]  # standard database exporters


def pick_instrument(name: str, index: int) -> str:
    lname = name.lower()
    if any(h in lname for h in DB_HINTS):
        return "pad"
    order = ("drums", "pluck", "bass", "bells", "pluck")
    return order[index % len(order)]


def _exists(source: "PrometheusSource", selector: str) -> bool:
    try:
        return bool(source.query(f"count({selector})"))
    except Exception:
        return False


def voice_for_job(source: "PrometheusSource", job: str, index: int, rate_window: str = "1m") -> PromVoice:
    sel = f'job="{job}"'
    v = PromVoice(name=job, instrument=pick_instrument(job, index), up=f"min(up{{{sel}}})")
    for gauge in UP_GAUGES:
        if _exists(source, f"{gauge}{{{sel}}}"):
            v.up = f"min({gauge}{{{sel}}})"
            break
    counter = next((c for c in REQUEST_COUNTERS if _exists(source, f"{c}{{{sel}}}")), None)
    if counter:
        total = f"sum(rate({counter}{{{sel}}}[{rate_window}]))"
        v.rps = total
        for series, label in ERROR_SERIES:
            if _exists(source, f'{series}{{{sel},{label}!=""}}'):
                all_ = f"sum(rate({series}{{{sel}}}[{rate_window}]))"
                v.errors = f'sum(rate({series}{{{sel},{label}=~"5.."}}[{rate_window}])) / {all_}'
                break
    for sum_s, count_s, scale in LATENCY_PAIRS:
        if _exists(source, f"{sum_s}{{{sel}}}"):
            v.latency_ms = (f"{scale} * sum(rate({sum_s}{{{sel}}}[{rate_window}]))"
                            f" / sum(rate({count_s}{{{sel}}}[{rate_window}]))")
            break
    return v


def discover_prometheus(source: "PrometheusSource", max_voices: int = 6, rate_window: str = "1m") -> list[PromVoice]:
    """Make one voice per Prometheus job, using whichever common metrics it exports."""
    jobs = sorted({m.get("job", "") for m, _ in source.query("count by (job) (up)") if m.get("job")})
    return [voice_for_job(source, job, i, rate_window) for i, job in enumerate(jobs[:max_voices])]


# ----------------------------------------------------------------------- config


def load_config(path: str) -> tuple[object, dict]:
    """Read an orchestra TOML file and return (source, settings)."""
    import tomllib

    with open(path, "rb") as fh:
        cfg = tomllib.load(fh)
    return source_from_config(cfg), cfg.get("music", {})


def source_from_config(cfg: dict):
    src = cfg.get("source", {})
    kind = src.get("type", "scrape")
    voices_cfg: Iterable[dict] = cfg.get("voice", [])
    if kind == "scrape":
        voices = [ScrapeVoice(**{k: v for k, v in vc.items()}) for vc in voices_cfg]
        return ScrapeSource(voices, window_s=float(src.get("window_s", 2.0)))
    if kind == "prometheus":
        ps = PrometheusSource(src["url"], [], headers=src.get("headers"), username=src.get("username"),
                              password=src.get("password"))
        voices = [PromVoice(**vc) for vc in voices_cfg]
        ps.voices = voices or discover_prometheus(ps)
        return ps
    raise ValueError(f"unknown source type: {kind}")
