"""The fixtures the Job script tests share: the soak's fixture promotion and a localhost server."""

import http.server
import threading

import pytest
from _soak_world import World


@pytest.fixture
def world(monkeypatch) -> World:
    monkeypatch.setenv("HOSTNAME", "soak-abc-x1")
    return World()


@pytest.fixture
def serve():
    """Starts servers that answer every GET alike, and shuts each one down after the test."""
    servers = []

    def start(status: int = 200, body: bytes = b"ok", port: int = 0) -> str:
        class Answer(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Answer)
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}/"

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()
