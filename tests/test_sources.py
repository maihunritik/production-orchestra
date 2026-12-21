import json
import urllib.parse

from orchestra.sources import (PrometheusSource, PromVoice, ScrapeSource, ScrapeVoice, discover_prometheus,
                               parse_scrape, source_from_config)

PAGE = """
# HELP http_requests_total HTTP requests handled
# TYPE http_requests_total counter
http_requests_total{route="/checkout",code="200"} {ok}
http_requests_total{route="/checkout",code="502"} {bad}
http_requests_total{route="/healthz",code="200"} 1000
# HELP http_request_duration_seconds HTTP request duration
# TYPE http_request_duration_seconds histogram
http_request_duration_seconds_bucket{route="/checkout",le="+Inf"} {count}
http_request_duration_seconds_sum{route="/checkout"} {sum}
http_request_duration_seconds_count{route="/checkout"} {count}
"""


def page(ok, bad, total_seconds):
    return (PAGE.replace("{ok}", str(ok)).replace("{bad}", str(bad))
            .replace("{count}", str(ok + bad)).replace("{sum}", str(total_seconds)))


def test_parse_scrape_filters_labels_and_counts_errors():
    v = ScrapeVoice(name="gw", url="x", labels={"route": "/checkout"})
    p = parse_scrape(page(90, 10, 2.0), v)
    assert p["requests"] == 100
    assert p["errors"] == 10
    assert p["dur_count"] == 100 and p["dur_sum"] == 2.0


def test_scrape_source_turns_counters_into_rates():
    pages = [page(0, 0, 0.0), page(90, 10, 2.0)]
    clock = iter([0.0, 1.0])
    src = ScrapeSource([ScrapeVoice(name="gw", url="x", labels={"route": "/checkout"})], window_s=5,
                       fetch=lambda url, h: pages.pop(0), clock=lambda: next(clock))
    src.read()
    s = src.read()["gw"]
    assert round(s.rps) == 100
    assert round(s.errors, 2) == 0.10
    assert round(s.latency_ms) == 20
    assert s.up == 1


def test_scrape_source_marks_unreachable_endpoint_down():
    def boom(url, headers):
        raise ConnectionRefusedError()
    s = ScrapeSource([ScrapeVoice(name="db", url="x")], fetch=boom).read()["db"]
    assert s.up == 0


def test_scrape_source_survives_counter_reset():
    pages = [page(500, 0, 5.0), page(10, 0, 0.1)]
    clock = iter([0.0, 1.0, 2.0])
    src = ScrapeSource([ScrapeVoice(name="gw", url="x", labels={"route": "/checkout"})],
                       fetch=lambda u, h: pages.pop(0), clock=lambda: next(clock))
    src.read()
    s = src.read()["gw"]
    assert s.rps == 0 and s.errors == 0  # no negative rates after a restart


def test_gauges_for_databases():
    text = "# TYPE pg_up gauge\npg_up 0\n# TYPE pg_probe_latency_seconds gauge\npg_probe_latency_seconds 0.25\n"
    v = ScrapeVoice(name="pg", url="x", requests="", duration="", up_gauge="pg_up",
                    latency_gauge="pg_probe_latency_seconds")
    s = ScrapeSource([v], fetch=lambda u, h: text).read()["pg"]
    assert s.up == 0 and s.latency_ms == 250


class FakeProm:
    """Answers PromQL like a tiny Prometheus with two jobs."""

    def __init__(self):
        self.queries = []

    def __call__(self, url, headers):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["query"][0]
        self.queries.append((q, headers))
        if q == "count by (job) (up)":
            res = [{"metric": {"job": "checkout-api"}, "value": [0, "1"]},
                   {"metric": {"job": "postgres"}, "value": [0, "1"]}]
        elif q.startswith('count(http_server_requests_seconds_count{job="checkout-api"') or \
                q.startswith('count(http_server_requests_seconds_sum{job="checkout-api"') or \
                q.startswith('count(pg_up{job="postgres"'):
            res = [{"metric": {}, "value": [0, "4"]}]
        elif q.startswith("count("):
            res = []
        elif q.startswith("min(up") or q.startswith("min(pg_up"):
            res = [{"metric": {}, "value": [0, "1"]}]
        elif "5.." in q:
            res = [{"metric": {}, "value": [0, "0.02"]}]
        elif q.startswith("1000.0 *"):
            res = [{"metric": {}, "value": [0, "42"]}]
        else:
            res = [{"metric": {}, "value": [0, "120"]}]
        return json.dumps({"status": "success", "data": {"resultType": "vector", "result": res}}).encode()


def test_discover_builds_one_voice_per_job():
    fake = FakeProm()
    ps = PrometheusSource("http://prom:9090", [], get=fake)
    voices = discover_prometheus(ps)
    names = {v.name: v for v in voices}
    assert set(names) == {"checkout-api", "postgres"}
    assert names["postgres"].instrument == "pad"  # databases get the pad
    assert names["postgres"].up == 'min(pg_up{job="postgres"})'  # exporter's own up gauge
    assert "http_server_requests_seconds_count" in names["checkout-api"].rps  # Spring Boot metrics found
    assert 'status=~"5.."' in names["checkout-api"].errors
    ps.voices = voices
    s = ps.read()["checkout-api"]
    assert s.rps == 120 and s.latency_ms == 42 and s.errors == 0.02 and s.up == 1


def test_prometheus_source_sends_auth_headers():
    fake = FakeProm()
    ps = PrometheusSource("http://grafana/api/datasources/proxy/uid/abc", [PromVoice(name="x", up="up")],
                          headers={"Authorization": "Bearer ${PO_TEST_TOKEN}"}, get=fake)
    import os
    os.environ["PO_TEST_TOKEN"] = "t0k"
    ps.read()
    # the header is expanded at request time by the default getter; the fake sees the raw config
    assert fake.queries[0][1]["Authorization"].startswith("Bearer")


def test_config_file_shapes():
    src = source_from_config({"source": {"type": "scrape"},
                              "voice": [{"name": "a", "url": "http://a/metrics", "instrument": "drums"}]})
    assert src.instruments() == {"a": "drums"}
    ps = source_from_config({"source": {"type": "prometheus", "url": "http://p"},
                             "voice": [{"name": "b", "instrument": "bass", "rps": "sum(rate(x[1m]))"}]})
    assert ps.instruments() == {"b": "bass"}
