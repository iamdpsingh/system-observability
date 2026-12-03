import json
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import ProxyHandler, build_opener

import pytest
from prometheus_client.parser import text_string_to_metric_families

from platform_observability.cli import main, server
from platform_observability.common import ComponentError
from platform_observability.store import Telemetry, redacted


@pytest.fixture
def env(tmp_path):
    clock = [100.0]
    t = Telemetry(tmp_path / "obs.db", clock=lambda: clock[0], series_limit=2)
    return t, clock


def test_metrics_histogram_restart_and_prometheus_parser(env):
    t, _ = env
    t.define("requests", labels=["service"])
    t.observe("requests", 2, {"service": "ingestion"})
    t.define("lag", "gauge")
    t.observe("lag", -2)
    t.define("duration", "histogram", bounds=[1, 2])
    t.observe("duration", 0.5)
    t.observe("duration", 1.5)
    t.observe("duration", 3)
    families = list(text_string_to_metric_families(t.prometheus().decode()))
    samples = {s.name + str(s.labels): s.value for f in families for s in f.samples}
    assert samples["requests_total{'service': 'ingestion'}"] == 2
    assert samples["lag{}"] == -2
    assert samples["duration_count{}"] == 3 and samples["duration_sum{}"] == 5
    assert samples["duration_bucket{'le': '1.0'}"] == 1
    assert samples["duration_bucket{'le': '+Inf'}"] == 3
    assert Telemetry(t.db.path).prometheus() == t.prometheus()
    t.define("requests", labels=["service"])
    with pytest.raises(ComponentError):
        t.define("requests", "gauge", labels=["service"])


@pytest.mark.parametrize(
    "call",
    [
        lambda t: t.define("BadName"),
        lambda t: t.define("x", "unknown"),
        lambda t: t.define("x", labels=["token"]),
        lambda t: t.define("x", labels=["le"]),
        lambda t: t.define("x", labels=["a", "a"]),
        lambda t: t.define("x", "histogram", bounds=[2, 1]),
        lambda t: t.observe("missing"),
        lambda t: t.observe("counter", -1),
        lambda t: t.observe("counter", float("nan")),
        lambda t: t.observe("counter", True),
        lambda t: t.observe("counter", 1, {"unexpected": "x"}),
    ],
)
def test_bad_metric_inputs_do_not_mutate(env, call):
    t, _ = env
    t.define("counter")
    with pytest.raises(ComponentError):
        call(t)
    assert "counter_total 0" not in t.prometheus().decode()


def test_cardinality_and_concurrent_increment(env):
    t, _ = env
    t.define("requests", labels=["service"])
    for service in ["a", "b"]:
        t.observe("requests", labels={"service": service})
    with pytest.raises(ComponentError):
        t.observe("requests", labels={"service": "c"})
    t.define("concurrent")
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: t.observe("concurrent"), range(20)))
    assert "concurrent_total 20.0" in t.prometheus().decode()


def test_redaction_trace_links_and_error_spans(env):
    t, _ = env
    with t.span("pipeline", "parent", {"access_token": "never-persist-token"}) as parent:
        t.log(
            "pipeline",
            "INFO",
            "token=never-persist-text",
            {"nested": {"password": "never-persist-password"}},
        )
        with pytest.raises(RuntimeError), t.span("pipeline", "child"):
            raise RuntimeError("synthetic")
    spans = t.query("spans", trace_id=parent["trace_id"])
    assert len(spans) == 2 and {s["status"] for s in spans} == {"OK", "ERROR"}
    assert next(s for s in spans if s["name"] == "child")["parent_id"] == parent["span_id"]
    assert t.query()[0]["trace_id"] == parent["trace_id"]
    t.log("pipeline", "INFO", "Bearer never-persist-bearer")
    assert t.query()[-1]["trace_id"] is None
    for marker in [
        "never-persist-token",
        "never-persist-text",
        "never-persist-password",
        "never-persist-bearer",
    ]:
        assert marker.encode() not in t.db.path.read_bytes()
    with pytest.raises(ComponentError):
        redacted({"a": {"b": {"c": {"d": {"e": {"f": 1}}}}}})
    with pytest.raises(ComponentError):
        redacted(float("inf"))
    with pytest.raises(ComponentError):
        t.log("pipeline", "INVALID", "bad")
    with pytest.raises(ComponentError):
        t.query("invalid")


def test_pending_firing_no_data_recovery_and_restart(env):
    t, clock = env
    t.define("queue", "gauge")
    t.observe("queue", 10)
    t.rule("backlog", "queue", "above", threshold=5, hold=10, max_age=100)
    assert t.evaluate()[0]["state"] == "pending"
    clock[0] = 109
    assert t.evaluate()[0]["state"] == "pending"
    clock[0] = 110
    assert t.evaluate()[0]["state"] == "firing"
    assert Telemetry(t.db.path, clock=lambda: clock[0]).evaluate()[0]["state"] == "firing"
    assert len(t.query("outbox")) == 1
    t.observe("queue", 0)
    assert t.evaluate()[0]["state"] == "inactive"
    clock[0] = 211
    assert t.evaluate()[0]["state"] == "no_data"
    t.rule("missing", "queue", "stale", max_age=1)
    assert {r["rule"]: r["state"] for r in t.evaluate()}["missing"] == "firing"
    with pytest.raises(ComponentError):
        t.rule("missing", "queue", "stale")
    with pytest.raises(ComponentError):
        t.rule("invalid", "queue", "bad")


def test_real_webhook_retry_idempotency_and_loopback_metrics(env):
    t, clock = env
    t.define("errors")
    t.observe("errors")
    t.rule("error_alert", "errors", "above", 0)
    t.evaluate()
    received = []
    code = [503]

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(
                (
                    self.headers["Idempotency-Key"],
                    json.loads(self.rfile.read(int(self.headers["Content-Length"]))),
                )
            )
            self.send_response(code[0])
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    metric_server = server(t, 0)
    metric_thread = threading.Thread(target=metric_server.serve_forever, daemon=True)
    metric_thread.start()
    try:
        url = f"http://127.0.0.1:{http.server_port}/alerts"
        assert t.deliver(url) == 0 and t.deliver(url) == 0
        code[0] = 200
        clock[0] += 1
        assert t.deliver(url) == 1 and t.deliver(url) == 0
        assert len(received) == 2 and received[0][0] == received[1][0]
        assert received[1][1]["state"] == "firing"
        opener = build_opener(ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{metric_server.server_port}/metrics") as response:  # noqa: S310
            assert b"errors_total 1.0" in response.read()
        with opener.open(f"http://127.0.0.1:{metric_server.server_port}/health") as response:  # noqa: S310
            assert json.load(response)["status"] == "ok"
    finally:
        for s, th in [(http, thread), (metric_server, metric_thread)]:
            s.shutdown()
            s.server_close()
            th.join()
    for url in [
        "http://example.com/",
        "http://user:password@127.0.0.1/",
        "file:///tmp/x",
        "https://example.com/?token=x",
    ]:
        with pytest.raises(ComponentError):
            t.deliver(url)


def test_cli_commands_redact_errors(env, tmp_path, monkeypatch, capsys):
    t, _ = env
    monkeypatch.setenv("TELEMETRY_DATABASE", str(t.db.path))
    p = tmp_path / "input.json"
    p.write_text(
        json.dumps(
            [
                {"operation": "define", "metric": "events"},
                {"operation": "observe", "metric": "events"},
            ]
        )
    )
    for args in [["apply", "--file", str(p)], ["metrics"], ["query"], ["evaluate"]]:
        monkeypatch.setattr("sys.argv", ["system-observability", *args])
        main()
        assert capsys.readouterr().out
    p.write_text('[{"operation":"unknown","password":"never-print"}]')
    monkeypatch.setattr("sys.argv", ["system-observability", "apply", "--file", str(p)])
    with pytest.raises(SystemExit):
        main()
    assert "never-print" not in capsys.readouterr().err


def test_prefixed_credential_fields_are_redacted(env):
    t, _ = env
    t.log(
        "pipeline",
        "INFO",
        "synthetic",
        {"db_password": "never-store-db", "secret_key": "never-store-key"},
    )
    fields = json.loads(t.query()[0]["fields"])
    assert fields == {"db_password": "[REDACTED]", "secret_key": "[REDACTED]"}
    with pytest.raises(ComponentError):
        t.define("unsafe", labels=["db_password"])


def test_overflowing_integer_is_rejected_without_native_overflow(env):
    t, _ = env
    t.define("bounded")
    with pytest.raises(ComponentError):
        t.observe("bounded", 10**400)
