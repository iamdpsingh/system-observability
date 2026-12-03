# Component 77 specification and decisions

## Acceptance scope

Persistent counters, gauges and nonnegative histograms; Prometheus exposition; bounded metric labels and per-metric cardinality; structured redacted logs; nested trace/span context with error recording; durable pending/firing/no-data/recovery alert state; and a retryable HTTP webhook outbox with stable idempotency keys.

Acceptance requires the functionality above to run independently, deterministic correctness/failure/restart tests to pass, at least 90% statement coverage, real installed-CLI smoke, lint/format checks, third-party advisory scan, package build and measured local performance. The predeclared small-workload budget is 5000 ms for the 500-record operation in scripts/benchmark.py; this is a regression budget, not a production SLO.

- Python API: `Telemetry(path)`, `define`, `observe`, `log`, `span`, `query`, `rule`, `evaluate`, `deliver`, `prometheus`.
- CLI: `apply --file operations.json`, `metrics`, `query --kind logs|spans|outbox`, `evaluate`, `deliver --webhook URL`, `serve --port 8077`.
- Set `TELEMETRY_DATABASE` to select a private SQLite path; default `.local/telemetry.db`.
- The loopback-only server exposes `/metrics` and `/health`. Writes and alert evaluation are explicit SDK/CLI calls, not unauthenticated HTTP endpoints.
- Rules compare a counter/gauge value or histogram mean with a threshold, or detect staleness. A hold period persists pending state. Missing data produces `no_data`, not a silent healthy result. Evaluation emits state changes, not repeated firing notifications.
- Run `evaluate` and `deliver` periodically through your process supervisor if continuous alerting is needed. No scheduler or external monitoring service is installed by this project.
- Delivery follows no redirects; plain HTTP is limited to literal loopback, HTTPS uses standard certificate validation, and credential/query-bearing URLs are rejected. Receivers must deduplicate stable `Idempotency-Key` values: a crash after delivery but before commit can cause a retry.


## Architecture and tradeoffs

SQLite serializes telemetry writes; delivery is synchronous with a two-second request timeout and up to 100 due messages per call. This is a small local collector, not a distributed metrics backend, OTLP implementation, or OpenTelemetry protocol compatibility claim. Redaction masks recognized keys/credential patterns; arbitrary text and label values cannot be universally secret-detected. Never supply credentials as metric labels or free text. High-cardinality labels are operator responsibility even with the cap.

The module boundaries and generated command help are the current contract. Defaults are local, bounded and independently runnable; no external paid service or real financial account is required. Component-level choices do not select a universal technology stack for the other components.

## Evidence and primary references

[OpenTelemetry signals](https://opentelemetry.io/docs/concepts/signals/) informs the separation of logs, metrics and traces. [Prometheus Python client](https://prometheus.github.io/client_python/) provides the actual metric-family serialization and parser used in verification.

Testing includes independent expected values/invariants, malformed data, boundary conditions, restart/retry behavior, actual filesystem/SQLite behavior where used, and meaningful failure injection. No results or performance claims are inferred from code alone.
