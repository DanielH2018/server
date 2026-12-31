"""The local JSON server the Lidarr actuators' cycle tests run against."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest


@pytest.fixture
def serve_app():
    """Serves an app's `answer(method, path, query, body, headers)` and returns its base URL."""
    servers = []

    def start(app) -> str:
        class Handler(BaseHTTPRequestHandler):
            def _reply(self):
                url = urlsplit(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                status, payload = app.answer(
                    self.command,
                    url.path,
                    parse_qs(url.query),
                    self.rfile.read(length),
                    self.headers,
                )
                data = b"" if payload is None else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_DELETE = _reply

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_port}"

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()
