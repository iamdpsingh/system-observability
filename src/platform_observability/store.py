"""Durable local metrics, redacted telemetry, traces, and alert state/outbox."""

import contextvars
import http.client
import ipaddress
import json
import math
import re
import secrets
import time
from contextlib import contextmanager
from urllib.parse import urlsplit

from prometheus_client import CollectorRegistry, generate_latest
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily, HistogramMetricFamily

from .common import ComponentError, Database, canonical

SCHEMA = """
CREATE TABLE definitions(name TEXT PRIMARY KEY,kind TEXT,labels TEXT,bounds TEXT);
CREATE TABLE series(name TEXT,labels TEXT,state TEXT,observed REAL,PRIMARY KEY(name,labels));
CREATE TABLE logs(id INTEGER PRIMARY KEY,observed REAL,service TEXT,level TEXT,message TEXT,fields TEXT,trace_id TEXT);
CREATE TABLE spans(span_id TEXT PRIMARY KEY,trace_id TEXT,parent_id TEXT,service TEXT,name TEXT,start REAL,duration REAL,status TEXT,attributes TEXT);
CREATE TABLE rules(name TEXT PRIMARY KEY,metric TEXT,labels TEXT,condition TEXT,threshold REAL,hold REAL,max_age REAL,state TEXT,since REAL);
CREATE TABLE outbox(id TEXT PRIMARY KEY,rule TEXT,state TEXT,created REAL,attempts INTEGER,next_attempt REAL,delivered INTEGER);
"""
CURRENT = contextvars.ContextVar("platform_span", default=None)
NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
SENSITIVE = {
    "password",
    "token",
    "accesstoken",
    "refreshtoken",
    "secret",
    "apikey",
    "authorization",
    "cookie",
}


def sensitive(key):
    value = re.sub(r"[^a-z]", "", str(key).lower())
    return (
        value in SENSITIVE
        or value in {"secretkey", "privatekey", "clientsecret", "sessionid", "setcookie"}
        or value.endswith(("password", "token", "secret", "apikey", "privatekey"))
    )


def redacted(value, depth=0):
    if depth > 5:
        raise ComponentError("Telemetry nesting limit exceeded")
    if isinstance(value, dict):
        if len(value) > 20:
            raise ComponentError("Too many telemetry attributes")
        return {
            str(k): "[REDACTED]" if sensitive(k) else redacted(v, depth + 1)
            for k, v in value.items()
        }
    if isinstance(value, list):
        if len(value) > 20:
            raise ComponentError("Telemetry list limit exceeded")
        return [redacted(v, depth + 1) for v in value]
    if isinstance(value, str):
        value = re.sub(r"(?i)Bearer\s+[^\s,;]+", "Bearer [REDACTED]", value)
        return re.sub(
            r"(?i)(password|token|secret|api_key|authorization)\s*[=:]\s*[^\s,;]+",
            r"\1=[REDACTED]",
            value,
        )
    if value is None or isinstance(value, (bool, int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            raise ComponentError("Non-finite telemetry")
        return value
    raise ComponentError("Unsupported telemetry value")


def finite(value):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or abs(value) > 1.7976931348623157e308
        or not math.isfinite(value)
    ):
        raise ComponentError("Finite numeric value required")
    return float(value)


def name(value):
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise ComponentError("Invalid telemetry name")
    return value


class Telemetry:
    def __init__(self, path=".local/telemetry.db", *, clock=time.time, series_limit=100):
        self.db = Database(path, 77, SCHEMA)
        self.clock = clock
        if not 1 <= series_limit <= 1000:
            raise ComponentError("Invalid cardinality limit")
        self.series_limit = series_limit

    def define(self, metric, kind="counter", labels=(), bounds=(0.01, 0.1, 1.0, 10.0)):
        name(metric)
        if kind not in {"counter", "gauge", "histogram"} or metric.endswith(
            ("_total", "_bucket", "_sum", "_count")
        ):
            raise ComponentError("Invalid metric definition")
        labels = sorted(labels)
        if len(labels) > 8 or len(labels) != len(set(labels)):
            raise ComponentError("Invalid label schema")
        for label in labels:
            name(label)
            if sensitive(label) or label == "le":
                raise ComponentError("Sensitive or reserved label")
        bounds = [finite(v) for v in bounds] if kind == "histogram" else []
        if kind == "histogram" and (
            not bounds or bounds != sorted(set(bounds)) or bounds[0] < 0 or len(bounds) > 20
        ):
            raise ComponentError("Invalid histogram boundaries")
        values = (metric, kind, canonical(labels), canonical(bounds))
        with self.db.transaction() as db:
            existing = db.execute("SELECT * FROM definitions WHERE name=?", (metric,)).fetchone()
            if existing and tuple(existing) != values:
                raise ComponentError("Metric definition is immutable")
            db.execute("INSERT OR IGNORE INTO definitions VALUES (?,?,?,?)", values)

    def observe(self, metric, value=1, labels=None):
        value = finite(value)
        labels = labels or {}
        if not isinstance(labels, dict):
            raise ComponentError("Label mapping required")
        if any(not isinstance(v, str) or len(v) > 128 for v in labels.values()):
            raise ComponentError("Invalid label value")
        encoded = canonical(labels)
        with self.db.transaction() as db:
            definition = db.execute("SELECT * FROM definitions WHERE name=?", (metric,)).fetchone()
            if not definition or sorted(labels) != json.loads(definition["labels"]):
                raise ComponentError("Unknown metric or label schema")
            existing = db.execute(
                "SELECT state FROM series WHERE name=? AND labels=?", (metric, encoded)
            ).fetchone()
            if (
                not existing
                and db.execute("SELECT COUNT(*) FROM series WHERE name=?", (metric,)).fetchone()[0]
                >= self.series_limit
            ):
                raise ComponentError("Metric cardinality limit reached")
            state = (
                json.loads(existing[0])
                if existing
                else {
                    "value": 0,
                    "count": 0,
                    "sum": 0,
                    "buckets": [0] * len(json.loads(definition["bounds"])),
                }
            )
            if definition["kind"] == "gauge":
                state["value"] = value
            elif value < 0:
                raise ComponentError("Counters and duration histograms require nonnegative values")
            elif definition["kind"] == "counter":
                state["value"] = finite(state["value"] + value)
            else:
                state["count"] += 1
                state["sum"] = finite(state["sum"] + value)
                state["buckets"] = [
                    n + int(value <= upper)
                    for n, upper in zip(
                        state["buckets"], json.loads(definition["bounds"]), strict=True
                    )
                ]
            db.execute(
                "INSERT INTO series VALUES (?,?,?,?) ON CONFLICT(name,labels) DO UPDATE SET state=excluded.state,observed=excluded.observed",
                (metric, encoded, canonical(state), finite(self.clock())),
            )

    def prometheus(self):
        with self.db.transaction() as db:
            definitions = [dict(r) for r in db.execute("SELECT * FROM definitions ORDER BY name")]
            rows = [dict(r) for r in db.execute("SELECT * FROM series ORDER BY name,labels")]

        class Collector:
            def collect(self):
                for definition in definitions:
                    labels = json.loads(definition["labels"])
                    kind = definition["kind"]
                    factory = {
                        "counter": CounterMetricFamily,
                        "gauge": GaugeMetricFamily,
                        "histogram": HistogramMetricFamily,
                    }[kind]
                    metric = factory(
                        definition["name"], "Locally recorded platform metric", labels=labels
                    )
                    for row in rows:
                        if row["name"] != definition["name"]:
                            continue
                        state, values = json.loads(row["state"]), json.loads(row["labels"])
                        label_values = [values[k] for k in labels]
                        if kind == "histogram":
                            buckets = [
                                (str(b), n)
                                for b, n in zip(
                                    json.loads(definition["bounds"]), state["buckets"], strict=True
                                )
                            ] + [("+Inf", state["count"])]
                            metric.add_metric(label_values, buckets=buckets, sum_value=state["sum"])
                        else:
                            metric.add_metric(label_values, state["value"])
                    yield metric

        registry = CollectorRegistry()
        registry.register(Collector())
        return generate_latest(registry)

    def log(self, service, level, message, fields=None):
        name(service)
        if (
            level not in {"DEBUG", "INFO", "WARNING", "ERROR"}
            or not isinstance(message, str)
            or len(message) > 2048
        ):
            raise ComponentError("Invalid log")
        message, fields = redacted(message), redacted(fields or {})
        if len(canonical(fields)) > 16_384:
            raise ComponentError("Log attributes too large")
        current = CURRENT.get()
        with self.db.transaction() as db:
            db.execute(
                "INSERT INTO logs(observed,service,level,message,fields,trace_id) VALUES (?,?,?,?,?,?)",
                (
                    finite(self.clock()),
                    service,
                    level,
                    message,
                    canonical(fields),
                    current["trace_id"] if current else None,
                ),
            )

    @contextmanager
    def span(self, service, operation, attributes=None):
        name(service)
        name(operation)
        attributes = redacted(attributes or {})
        if len(canonical(attributes)) > 16_384:
            raise ComponentError("Span attributes too large")
        parent = CURRENT.get()
        ids = {
            "trace_id": parent["trace_id"] if parent else secrets.token_hex(16),
            "span_id": secrets.token_hex(8),
        }
        token = CURRENT.set(ids)
        start, monotonic, status = finite(self.clock()), time.monotonic(), "OK"
        try:
            yield ids
        except BaseException:
            status = "ERROR"
            raise
        finally:
            CURRENT.reset(token)
            with self.db.transaction() as db:
                db.execute(
                    "INSERT INTO spans VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        ids["span_id"],
                        ids["trace_id"],
                        parent["span_id"] if parent else None,
                        service,
                        operation,
                        start,
                        max(0, time.monotonic() - monotonic),
                        status,
                        canonical(attributes),
                    ),
                )

    def query(self, kind="logs", *, after=0, limit=100, trace_id=None):
        if kind not in {"logs", "spans", "outbox"} or not 1 <= limit <= 1000 or after < 0:
            raise ComponentError("Invalid telemetry query")
        with self.db.transaction() as db:
            if kind == "logs":
                return [
                    dict(r)
                    for r in db.execute(
                        "SELECT * FROM logs WHERE id>? AND (? IS NULL OR trace_id=?) ORDER BY id LIMIT ?",
                        (after, trace_id, trace_id, limit),
                    )
                ]
            if kind == "spans":
                return [
                    dict(r)
                    for r in db.execute(
                        "SELECT * FROM spans WHERE (? IS NULL OR trace_id=?) ORDER BY start,span_id LIMIT ?",
                        (trace_id, trace_id, limit),
                    )
                ]
            return [
                dict(r)
                for r in db.execute("SELECT * FROM outbox ORDER BY created,id LIMIT ?", (limit,))
            ]

    def rule(self, rule, metric, condition, threshold=0, hold=0, max_age=300, labels=None):
        name(rule)
        if condition not in {"above", "below", "stale"} or finite(hold) < 0 or finite(max_age) <= 0:
            raise ComponentError("Invalid alert rule")
        with self.db.transaction() as db:
            definition = db.execute(
                "SELECT labels FROM definitions WHERE name=?", (metric,)
            ).fetchone()
            if not definition or sorted(labels or {}) != json.loads(definition[0]):
                raise ComponentError("Unknown metric/label schema")
            if db.execute("SELECT 1 FROM rules WHERE name=?", (rule,)).fetchone():
                raise ComponentError("Alert rule already exists")
            db.execute(
                "INSERT INTO rules VALUES (?,?,?,?,?,?,?,'inactive',NULL)",
                (
                    rule,
                    metric,
                    canonical(labels or {}),
                    condition,
                    finite(threshold),
                    hold,
                    max_age,
                ),
            )

    def evaluate(self):
        now = finite(self.clock())
        result = []
        with self.db.transaction() as db:
            for rule in db.execute("SELECT * FROM rules ORDER BY name").fetchall():
                row = db.execute(
                    "SELECT * FROM series WHERE name=? AND labels=?",
                    (rule["metric"], rule["labels"]),
                ).fetchone()
                missing = (
                    not row or now - row["observed"] > rule["max_age"] or now < row["observed"]
                )
                if rule["condition"] == "stale":
                    triggered = missing
                elif missing:
                    triggered = None
                else:
                    state = json.loads(row["state"])
                    value = state["sum"] / state["count"] if state["count"] else state["value"]
                    triggered = (
                        value > rule["threshold"]
                        if rule["condition"] == "above"
                        else value < rule["threshold"]
                    )
                since = rule["since"] if rule["state"] in {"pending", "firing"} else now
                state = (
                    "no_data"
                    if triggered is None
                    else "inactive"
                    if not triggered
                    else "firing"
                    if max(0, now - since) >= rule["hold"]
                    else "pending"
                )
                db.execute(
                    "UPDATE rules SET state=?,since=? WHERE name=?",
                    (state, since if triggered else None, rule["name"]),
                )
                if state != rule["state"] and state in {"firing", "inactive", "no_data"}:
                    db.execute(
                        "INSERT INTO outbox VALUES (?,?,?,?,0,?,0)",
                        (secrets.token_hex(16), rule["name"], state, now, now),
                    )
                result.append({"rule": rule["name"], "state": state})
        return result

    def deliver(self, url):
        parsed = urlsplit(url)
        if (
            parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or parsed.scheme not in {"http", "https"}
            or not parsed.hostname
        ):
            raise ComponentError("Invalid webhook URL")
        if parsed.scheme == "http":
            try:
                if not ipaddress.ip_address(parsed.hostname).is_loopback:
                    raise ValueError
            except ValueError as exc:
                raise ComponentError("Plain HTTP is limited to loopback") from exc
        delivered = 0
        with self.db.transaction() as db:
            for row in db.execute(
                "SELECT * FROM outbox WHERE delivered=0 AND next_attempt<=? ORDER BY created LIMIT 100",
                (finite(self.clock()),),
            ).fetchall():
                connection = (
                    http.client.HTTPSConnection
                    if parsed.scheme == "https"
                    else http.client.HTTPConnection
                )(parsed.hostname, parsed.port, timeout=2)
                try:
                    payload = canonical({k: row[k] for k in ["id", "rule", "state", "created"]})
                    connection.request(
                        "POST",
                        parsed.path or "/",
                        body=payload.encode(),
                        headers={"Content-Type": "application/json", "Idempotency-Key": row["id"]},
                    )
                    response = connection.getresponse()
                    ok = 200 <= response.status < 300
                    response.read(4096)
                except (OSError, http.client.HTTPException):
                    ok = False
                finally:
                    connection.close()
                db.execute(
                    "UPDATE outbox SET attempts=attempts+1,delivered=?,next_attempt=? WHERE id=?",
                    (int(ok), self.clock() + min(60, 2 ** min(row["attempts"], 6)), row["id"]),
                )
                delivered += int(ok)
        return delivered
