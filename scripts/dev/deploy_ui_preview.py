"""Serve this checkout's deploy page with live data, so a page change can be seen before a merge.

    uv run python scripts/dev/deploy_ui_preview.py             # http://127.0.0.1:8792/
    uv run python scripts/dev/deploy_ui_preview.py --port 0    # any free port

The page is `hosts/components/deploy-ui/files/deploy_ui.html`, read on each request, so an edit
shows at the next reload. Each read the page makes goes to the running daemon, so a change to
the daemon's Python does not show here. Every write is refused and never leaves this process.

Run it on daniel-box or daniel-server, the hosts the daemon's firewall admits. Ctrl-C stops it.

Exit codes: 0 stopped with Ctrl-C, 1 the port is taken, 64 bad arguments.
"""

import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import override

from diagnostics.probe_lib.landing_blockers import deploy_ui_url
from lib.cli_help import ArgumentParser, error
from lib.repo_paths import REPO

PAGE = REPO / "hosts/components/deploy-ui/files/deploy_ui.html"
REFUSED = "this is a preview, so nothing was sent"
READ_TIMEOUT_S = 60
TEXT = "text/plain; charset=utf-8"


def read_live(url: str) -> tuple[int, str, bytes]:
    """The daemon's status, content type and body for `url`; a 502 when it does not answer."""
    try:
        with urllib.request.urlopen(url, timeout=READ_TIMEOUT_S) as resp:
            return resp.status, resp.headers.get("Content-Type", TEXT), resp.read()
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, exc.headers.get("Content-Type", TEXT), exc.read()
    except OSError as exc:
        return 502, TEXT, f"the deploy page's daemon did not answer: {exc}".encode()


def preview_server(source: str, port: int, page: Path = PAGE) -> ThreadingHTTPServer:
    """A server on 127.0.0.1 for `page`, reading from the daemon at `source`.

    Args:
        source: the daemon's base URL, with no trailing slash.
        port: the port to bind; 0 picks a free one.
        page: the page's HTML file, read on each request.

    Raises:
        OSError: the port cannot be bound.
    """

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, ctype: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            try:
                self.end_headers()
                self.wfile.write(body)
            except BrokenPipeError, ConnectionResetError:
                self.close_connection = True

        def do_GET(self) -> None:
            if self.path == "/":
                self._send(200, "text/html; charset=utf-8", page.read_bytes())
            elif self.path.startswith("/api/"):
                self._send(*read_live(source + self.path))
            else:
                self._send(404, TEXT, b"not found")

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self._send(403, TEXT, REFUSED.encode())

        @override
        def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
            """Log nothing, because the page polls every few seconds."""

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--port", type=int, default=8792, help="0 picks a free port")
    args = parser.parse_args(argv)
    try:
        server = preview_server(deploy_ui_url(), args.port)
    except OSError as exc:
        error(f"cannot listen on port {args.port}: {exc}")
        return 1
    with server:
        print(f"preview: http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
