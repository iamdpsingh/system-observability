"""Small synthetic local regression workload; not production capacity measurement."""

import json
import platform
import tempfile
import time
from pathlib import Path

from platform_observability.store import Telemetry


def main():
    with tempfile.TemporaryDirectory(prefix="foundation-benchmark-") as d:
        root = Path(d)
        t = Telemetry(root / "obs.db")
        t.define("events")
        start = time.perf_counter()
        for _ in range(500):
            t.observe("events")
        assert "events_total 500.0" in t.prometheus().decode()
        elapsed = (time.perf_counter() - start) * 1000
    result = {
        "component_id": 77,
        "records": 500,
        "workload": "500 durable counter updates and Prometheus export",
        "elapsed_ms": round(elapsed, 3),
        "budget_ms": 5000,
        "passed": elapsed < 5000,
        "environment": {
            "python": platform.python_version(),
            "system": platform.system(),
            "architecture": platform.machine(),
        },
    }
    print(json.dumps(result, indent=2))
    if not result["passed"]:
        raise SystemExit("Local regression budget exceeded")


if __name__ == "__main__":
    main()
