"""The deploy page preview passes no write to the daemon behind it."""

import threading
import urllib.error
import urllib.request
from collections.abc import Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import override

import pytest

from dev import deploy_ui_preview as preview


@contextmanager
def _running(server: ThreadingHTTPServer) -> Generator[str]:
    thread = threading.Thread(target=server.serve_forever, args=(0.01,))
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@contextmanager
def _preview() -> Generator[tuple[str, list[str]]]:
    """A preview's base URL, and each request that reached the daemon behind it."""
    reached: list[str] = []

    class Daemon(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            reached.append(f"POST {self.path}")
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()

        @override
        def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
            pass

    with (
        _running(ThreadingHTTPServer(("127.0.0.1", 0), Daemon)) as source,
        _running(preview.preview_server(source, 0, preview.PAGE)) as url,
    ):
        yield url, reached


def test_a_write_is_refused_and_never_reaches_the_daemon():
    headers = {"X-Deploy-UI": "1", "Content-Type": "application/json"}
    with _preview() as (url, reached):
        write = urllib.request.Request(url + "/api/cancel", b'{"pid": 1}', headers)
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(write, timeout=5)
        with refused.value as answer:
            assert (answer.code, answer.read().decode()) == (403, preview.REFUSED)
        assert not reached
