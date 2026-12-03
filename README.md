# System Observability

**Component 77**, version 0.1.0, of the Global Financial Intelligence & Quantitative Trading Platform.

Persistent counters, gauges and nonnegative histograms; Prometheus exposition; bounded metric labels and per-metric cardinality; structured redacted logs; nested trace/span context with error recording; durable pending/firing/no-data/recovery alert state; and a retryable HTTP webhook outbox with stable idempotency keys.

## Run an isolated end-to-end example

Requires Python 3.12+ on POSIX and [uv](https://docs.astral.sh/uv/).

```sh
uv sync --locked
uv run python scripts/smoke.py
uv run system-observability --help
```

The smoke test uses the actual installed CLI and temporary synthetic data. It removes its data and terminates any test services; it never uses persistent credentials or production datasets.

## Interfaces and operation

- Python API: `Telemetry(path)`, `define`, `observe`, `log`, `span`, `query`, `rule`, `evaluate`, `deliver`, `prometheus`.
- CLI: `apply --file operations.json`, `metrics`, `query --kind logs|spans|outbox`, `evaluate`, `deliver --webhook URL`, `serve --port 8077`.
- Set `TELEMETRY_DATABASE` to select a private SQLite path; default `.local/telemetry.db`.
- The loopback-only server exposes `/metrics` and `/health`. Writes and alert evaluation are explicit SDK/CLI calls, not unauthenticated HTTP endpoints.
- Rules compare a counter/gauge value or histogram mean with a threshold, or detect staleness. A hold period persists pending state. Missing data produces `no_data`, not a silent healthy result. Evaluation emits state changes, not repeated firing notifications.
- Run `evaluate` and `deliver` periodically through your process supervisor if continuous alerting is needed. No scheduler or external monitoring service is installed by this project.
- Delivery follows no redirects; plain HTTP is limited to literal loopback, HTTPS uses standard certificate validation, and credential/query-bearing URLs are rejected. Receivers must deduplicate stable `Idempotency-Key` values: a crash after delivery but before commit can cause a retry.

## Verify

```sh
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run pytest -q --cov=platform_observability --cov-report=term-missing --cov-fail-under=90
uv run python scripts/smoke.py
uv run python scripts/benchmark.py
uv run pip-audit --skip-editable
uv build
```

[Specification and decisions](docs/SPECIFICATION.md), [validation evidence](docs/TEST_REPORT.md), and [security/operational boundaries](SECURITY.md) describe the acceptance scope. CI checks Linux/Python 3.12 and 3.13. Local verification is on macOS/Python 3.12. No production deployment is included.

## Owner and license

Owned and maintained by **Dhruv Pratap Singh**. [GitHub](https://github.com/iamdpsingh) · [LinkedIn](https://in.linkedin.com/in/dhruvpratapsingh30) · [Portfolio](https://iamdpsingh.vercel.app/).

[MIT License](LICENSE); third-party dependencies and datasets retain their own rights. This component repository is public; the central planning/context repository is private.
