# Security and recovery boundaries

Version 0.1 is a local trusted-host component. Public source publication does not authorize public service deployment or publishing real financial data.

SQLite serializes telemetry writes; delivery is synchronous with a two-second request timeout and up to 100 due messages per call. This is a small local collector, not a distributed metrics backend, OTLP implementation, or OpenTelemetry protocol compatibility claim. Redaction masks recognized keys/credential patterns; arbitrary text and label values cannot be universally secret-detected. Never supply credentials as metric labels or free text. High-cardinality labels are operator responsibility even with the cap.

Keep local runtime paths private (0700 directories and 0600 database/key/object files where created). The host administrator, source/configuration operator and local filesystem are trusted. Digests are consistency checks, not access control or cryptographic provenance. Source data and outputs can be plaintext; do not submit production credentials, private datasets or sensitive content to the examples. Validation failures intentionally omit raw submitted values.

Use a consistent SQLite backup or stop writers before copying runtime state. Preserve immutable source/Parquet objects together with their catalog where applicable; restoring only the catalog may reference missing data. Validate known synthetic queries and integrity checks before resuming. Retry exact fact IDs/inputs rather than overwriting state after an ambiguous completion. No automatic destructive repair or retention cleanup is performed.

Real tests use temporary synthetic data and loopback HTTP only. Remote URLs are operator-controlled capabilities, not inputs accepted from a public user interface. There is no unauthenticated remote write API. No production security certification, disaster recovery guarantee or regulatory compliance is asserted.

SDK storage failures propagate to callers; applications must choose their failure-handling policy when instrumenting critical operations. Alert delivery is synchronous; use a separate supervised delivery process and account for its database contention in any future deployment.
