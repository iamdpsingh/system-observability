import argparse
import json
import os
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .common import canonical, read_json
from .store import Telemetry


def server(telemetry, port=8077):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path not in {"/metrics", "/health"}:
                self.send_error(404)
                return
            try:
                with telemetry.db.transaction() as db:
                    db.execute("SELECT 1")
                body = (
                    telemetry.prometheus()
                    if self.path == "/metrics"
                    else b'{"status":"ok","component_id":77}'
                )
                status = 200
            except (ValueError, OSError, sqlite3.Error):
                body = b'{"status":"unavailable"}'
                status = 503
            self.send_response(status)
            self.send_header(
                "Content-Type",
                "text/plain; version=0.0.4" if self.path == "/metrics" else "application/json",
            )
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("command", choices=["apply", "metrics", "query", "evaluate", "deliver", "serve"])
    p.add_argument("--file")
    p.add_argument("--kind", default="logs")
    p.add_argument("--webhook")
    p.add_argument("--port", type=int, default=8077)
    a = p.parse_args()
    try:
        t = Telemetry(os.environ.get("TELEMETRY_DATABASE", ".local/telemetry.db"))
        if a.command == "apply":
            items = read_json(a.file)
            if (
                not isinstance(items, list)
                or not 1 <= len(items) <= 1000
                or any(not isinstance(item, dict) for item in items)
            ):
                raise ValueError
            for item in items:
                method = item.pop("operation")
                if method not in {"define", "observe", "log", "rule"}:
                    raise ValueError
                getattr(t, method)(**item)
            result = {"applied": True}
        elif a.command == "metrics":
            print(t.prometheus().decode(), end="")
            return
        elif a.command == "query":
            result = t.query(a.kind)
        elif a.command == "evaluate":
            result = t.evaluate()
        elif a.command == "deliver":
            result = {"delivered": t.deliver(a.webhook)}
        else:
            server(t, a.port).serve_forever()
            return
        print(canonical(result))
    except (ValueError, TypeError, KeyError, OSError, sqlite3.Error):
        p.exit(2, json.dumps({"error": "Invalid input or telemetry storage unavailable"}) + "\n")
