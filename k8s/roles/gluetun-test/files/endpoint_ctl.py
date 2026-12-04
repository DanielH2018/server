"""The gluetun test endpoint's control server.

Serves the client config `endpoint.sh` writes, and lets the test driver kill and restore the
tunnel by taking the endpoint's wg0 down and up. Listens on every address, so a request over
the tunnel (to 10.99.0.1) proves the tunnel carries traffic.

    GET  /healthz     200 once the client config exists
    GET  /wg0.conf    the client's wg-quick config
    GET  /whoami      the caller's source address, as seen here
    POST /down        ip link set wg0 down
    POST /up          ip link set wg0 up

Run: python3 endpoint_ctl.py (port 8080; the config path is CONFIG).
"""

import argparse
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CONFIG = Path("/shared/wg0.conf")
PORT = 8080


class Handler(BaseHTTPRequestHandler):
    def _reply(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/healthz":
            self._reply(200 if CONFIG.exists() else 503, b"ok\n")
        elif self.path == "/wg0.conf" and CONFIG.exists():
            self._reply(200, CONFIG.read_bytes())
        elif self.path == "/whoami":
            self._reply(200, self.client_address[0].encode() + b"\n")
        else:
            self._reply(404, b"not found\n")

    def do_POST(self) -> None:
        state = {"/down": "down", "/up": "up"}.get(self.path)
        if state is None:
            self._reply(404, b"not found\n")
            return
        result = subprocess.run(
            ["ip", "link", "set", "wg0", state], capture_output=True, check=False
        )
        print(f"[endpoint-ctl] wg0 {state}: exit {result.returncode}", flush=True)
        self._reply(200 if result.returncode == 0 else 500, f"wg0 {state}\n".encode())

    def log_message(self, format: str, *args: object) -> None:
        if not self.path.startswith("/healthz"):
            super().log_message(format, *args)


if __name__ == "__main__":
    argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    ).parse_args()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
