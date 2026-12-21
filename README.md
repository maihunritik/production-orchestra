# Production Orchestra

**Tired of staring at dashboards? Start listening to them.**

Production Orchestra gives every service in your system an instrument and plays it from live metrics:

| Signal | What you hear |
|---|---|
| Traffic (requests/s) | the tempo, and how busy each part plays |
| Latency | the pitch. A service running slower than its normal plays flat, so the band goes out of tune |
| Errors | notes go off-key, turn into glitches, and drop out |
| Down | that instrument stops and a low, dissonant drone takes its place |

When everything is healthy, every note comes from one pentatonic scale over a four-chord loop, so a healthy system always sounds pleasant. You can leave it running in the background and only notice when it stops sounding right.

https://github.com/maihunritik/production-orchestra/raw/main/docs/demo.mp4

| Healthy | Database killed |
|---|---|
| ![healthy](docs/healthy.png) | ![database down](docs/database-down.png) |

In the demo run, the database starts slowing at 16 s and the music goes flat within half a second. The error-rate alert on the "dashboard" only fires at 32 s, after the database is killed. (A good latency alert would have caught it too. The point is that you hear it without looking.)

## Plug it into your system

It reads Prometheus metrics, so it works with almost anything you already monitor.

**One command, no config.** Point it at Prometheus (or Thanos, Mimir, VictoriaMetrics). It makes one voice per job and finds the usual HTTP metrics by itself: Spring Boot/Micrometer, the standard Prometheus client libraries, and OpenTelemetry. Jobs that look like databases (postgres, mysql, redis, kafka, ...) get the strings pad.

```bash
pip install "production-orchestra[live] @ git+https://github.com/maihunritik/production-orchestra"
orchestra listen --prometheus http://localhost:9090
```

**Through Grafana.** Use the data source proxy URL behind your dashboard and a Viewer service-account token:

```bash
orchestra listen --prometheus https://grafana.example.com/api/datasources/proxy/uid/<uid> --token $GRAFANA_TOKEN
```

**With a config.** `orchestra discover --prometheus URL > my.toml` writes a starting config. Edit the PromQL, names and instruments (drums, bass, pluck, pad, bells), then:

```bash
orchestra listen --config my.toml
```

Each voice takes up to four queries: `rps`, `latency_ms`, `errors` (0 to 1) and `up` (0 or 1). See [`examples/`](examples) for Spring Boot, Kafka consumer lag and Grafana.

**No Prometheus at all?** Use `type = "scrape"` and list your services' `/metrics` URLs, as in [`examples/demo.toml`](examples/demo.toml).

Without the `live` extra (or a sound card), `listen` writes a WAV file instead.

## Run the demo

The demo is a tiny shop: a gateway calls an orders service and a payments service, both write to Postgres, and a probe exports whether Postgres is up and how long a real query takes.

```bash
pip install -r requirements.txt
demo/run_local.sh up              # Postgres on :5433, services on :8080-8082, probe on :9187
python -m demo.scenario --out run.jsonl     # healthy -> slow database -> kill it -> bring it back
python -m orchestra render run.jsonl --out demo.mp4
demo/run_local.sh down
```

Or with Docker (`docker compose up -d`), then `orchestra listen --config examples/demo.toml` and break things yourself:

```bash
export PO_DB_CONTAINER=po-postgres
python -m demo.chaos slow --seconds 10   # lock contention: queries queue, latency climbs, nothing fails yet
python -m demo.chaos kill                # the database dies
python -m demo.chaos start               # and comes back
```

`examples/week2-run.jsonl` is the exact recording behind the video, so `orchestra render examples/week2-run.jsonl` rebuilds it.

## How it works

```
sources.py   reads /metrics pages or PromQL  ->  Signals(rps, latency_ms, errors, up) per voice
engine.py    the Conductor: learns each voice's normal for 8 s, then turns signals into notes, one 16th step at a time
synth.py     numpy synthesizer (no samples): drums, bass, keys, pad, bells, drone, glitch, plus reverb
render_video.py   frames with Pillow, sound and video muxed by ffmpeg
```

Latency maps to pitch on a log scale: twice as slow as normal is about 90 cents flat, capped at about 3 semitones. Errors set the chance that each note goes off-key (a semitone or a tritone away) or drops out. The music is seeded, so the same recording always renders the same video.

## Development

```bash
pip install -e ".[dev]"
pytest
```

Python 3.11+, numpy, Pillow, prometheus-client. ffmpeg for video. MIT licensed.

Built as Week 2 of my *7 Weeks, 7 Builds* series.
