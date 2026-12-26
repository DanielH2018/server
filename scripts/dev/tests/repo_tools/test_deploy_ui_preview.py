"""The deploy page preview: this checkout's page, the daemon's reads, and no write."""

import threading
import urllib.error
import urllib.request
from collections.abc import Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import override

from dev import deploy_ui_preview as preview


@contextmanager
def _running(server: ThreadingHTTPServer) -> Generator[str]:
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@contextmanager
def _preview(page: Path = preview.PAGE) -> Generator[tuple[str, list[str]]]:
    """A preview's base URL, and each request that reached the daemon behind it."""
    reached: list[str] = []

    class Daemon(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            reached.append(f"GET {self.path}")
            body = b'{"error": "no such log"}'
            self.send_response(503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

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
        _running(preview.preview_server(source, 0, page)) as url,
    ):
        yield url, reached


def _ask(url: str, data: bytes | None = None) -> tuple[int, str, str]:
    request = urllib.request.Request(
        url, data, {"X-Deploy-UI": "1", "Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as resp:
            return resp.status, resp.headers["Content-Type"], resp.read().decode()
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, exc.headers["Content-Type"], exc.read().decode()


def test_the_page_is_this_checkouts_file_read_on_each_request(tmp_path):
    page = tmp_path / "page.html"
    with _preview(page) as (url, reached):
        for text in ("first", "edited"):
            page.write_text(text)
            assert _ask(url + "/") == (200, "text/html; charset=utf-8", text)
        assert not reached


def test_a_read_carries_the_daemons_own_answer_and_query():
    with _preview() as (url, reached):
        answer = _ask(url + "/api/log?name=a.log&size=3")
        assert answer == (503, "application/json", '{"error": "no such log"}')
        assert reached == ["GET /api/log?name=a.log&size=3"]


def test_a_write_is_refused_and_never_reaches_the_daemon():
    with _preview() as (url, reached):
        status, _, text = _ask(url + "/api/cancel", b'{"pid": 1}')
        assert (status, text) == (403, preview.REFUSED)
        assert not reached
