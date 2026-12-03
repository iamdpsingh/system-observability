"""Exercise the installed CLI against isolated synthetic data, leaving no service/data behind."""

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path


def main():
    executable = shutil.which("system-observability")
    assert executable
    with tempfile.TemporaryDirectory(prefix="foundation-smoke-") as directory:
        root = Path(directory)
        env = {
            **os.environ,
            "TELEMETRY_DATABASE": str(root / "telemetry.db"),
            "INGESTION_ROOT": str(root / "ingestion"),
            "LAKEHOUSE_ROOT": str(root / "lake"),
            "POINT_IN_TIME_DATABASE": str(root / "pit.db"),
        }

        def run(*args, expected=0):
            result = subprocess.run(  # noqa: S603 — trusted installed project CLI; no shell
                [executable, *args], env=env, text=True, capture_output=True, timeout=15
            )
            assert result.returncode == expected, result.stderr
            return result.stdout

        def write(name, value):
            path = root / name
            path.write_text(json.dumps(value))
            return str(path)

        operations = [
            {"operation": "define", "metric": "requests"},
            {"operation": "observe", "metric": "requests", "value": 2},
            {"operation": "define", "metric": "errors", "kind": "gauge"},
            {"operation": "observe", "metric": "errors", "value": 1},
            {
                "operation": "rule",
                "rule": "failed_job",
                "metric": "errors",
                "condition": "above",
                "threshold": 0,
            },
        ]
        run("apply", "--file", write("operations.json", operations))
        assert "requests_total 2.0" in run("metrics")
        assert json.loads(run("evaluate"))[0]["state"] == "firing"
        assert json.loads(run("query", "--kind", "outbox"))[0]["state"] == "firing"
    print("PASS: real metric persistence, Prometheus output, failure alert and durable outbox")


if __name__ == "__main__":
    main()
